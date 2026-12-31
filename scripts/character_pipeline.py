#!/usr/bin/env python3
"""通用人物专属画像流水线:授权照片 -> 人物包 -> (可选 LoRA 训练) -> 专属画像。

现有女主的机制是「参考图锁脸」(assets/characters/heroine/profile.json +
scripts/portrait_reference.py)+ kohya 格式 LoRA 数据集
(assets/characters/heroine/dataset/10_heroine),并没有已训练的 LoRA 权重。
(旧 assets/portrait* 已移回收站,代码仅保留 fallback。)
本脚本把这套抽成通用流水线,换一个人物即可用:

  # 1) 准备人物包(只处理本人或书面授权人物)
  #    照片放 assets/characters/alice/input/ 后可省略 --input
  python scripts/character_pipeline.py prepare --name alice \
      --trigger aliceperson --i-have-authorization
  #    或显式指定外部目录(兼容旧用法)
  python scripts/character_pipeline.py prepare \
      --input D:\\photos\\alice --name alice --i-have-authorization

  # 2) 检查人物包
  python scripts/character_pipeline.py check --name alice

  # 3) 生成专属画像(无 LoRA 时走参考图锁脸)
  python scripts/character_pipeline.py generate --name alice \
      --scene "海边长椅,黄昏" --outfit "浅色针织衫配长裙" --pose "侧身转头看镜头"

  # 4) 训练(本地无独显:生成 Colab notebook + kohya 配置,云端训练)
  python scripts/character_pipeline.py train-config --name alice

统一结构(一人一目录):
  assets/characters/<name>/
    profile.json              唯一配置(模板定义+正式配置,status: template|ready)
    references/               锁脸参考图
    input/                    原始照片集(可选,prepare 默认读这里)
    dataset/<repeat>_<name>/  kohya 数据集(prepare 生成,可选)
    training/                 kohya 配置 + Colab notebook + 数据集 zip(可选)
    lora/                     训练好的权重(可选)
  character.json 仅为旧脚本兼容副本,与 profile.json 同步写入。

自动标注:prepare 默认逐图识别视角/姿态/场景/服装/表情/构图,
补全 input/captions.json 缺失条目(已有条目不覆盖),并用于
dataset caption 与参考图选择。优先 Agnes 视觉模型
(agnes-2.5-flash,api_engines.agnes.image_to_text);无 key/失败时
回退文件名+画面比例兜底并明确打印来源,不假装识别。
可用 --no-auto-caption 关闭,环境变量 CHARACTER_CAPTION_PROVIDER
可选 agnes|filename|none。
"""
import argparse
import hashlib
import os
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHARACTERS_DIR = ROOT / "assets" / "characters"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MIN_SIDE = 512          # 短边低于此值判为低清,不进数据集
DATASET_MAX_SIDE = 1024
MAX_IMAGES = 30          # --max-images 默认值;0/负数=不限
MIN_IMAGES = 10
DEFAULT_REPEAT = 10
# 人物包普通敏感词(submit35 读开关;submit37 按 origin):
# 真人人物硬黑名单恒拒、effective 时替换后残留拒绝;
# 虚构人物 ALLOW_ART_NUDE=true 时艺术类表达豁免;未生效放行并日志说明
BLOCKED_TERMS = ["nude", "naked", "lingerie", "underwear", "bikini",
                 "裸", "内衣", "比基尼", "泳装", "性感", "透视"]


# ---------------------------------------------------------------- 工具
def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", name.strip()).strip("_").lower()
    if not s:
        raise SystemExit("人物名需含英文字母/数字(用作目录名),如 alice")
    return s


def ahash(img, size=8) -> int:
    """平均哈希,用于近重复检测。"""
    g = img.convert("L").resize((size, size))
    px = list(g.getdata())
    avg = sum(px) / len(px)
    bits = 0
    for p in px:
        bits = (bits << 1) | (1 if p > avg else 0)
    return bits


def sharpness(img) -> float:
    """灰度拉普拉斯方差近似,越高越清晰。"""
    g = img.convert("L").resize((256, 256))
    w, h = g.size
    px = g.load()
    vals = []
    for y in range(1, h - 1, 2):
        for x in range(1, w - 1, 2):
            vals.append(px[x - 1, y] + px[x + 1, y] + px[x, y - 1]
                        + px[x, y + 1] - 4 * px[x, y])
    if not vals:
        return 0.0
    mean = sum(vals) / len(vals)
    return sum((v - mean) ** 2 for v in vals) / len(vals)


def framing_caption(w: int, h: int) -> str:
    """只根据画面比例描述构图,不编造身份/服装/场景。"""
    ratio = w / h
    if ratio < 0.75:
        return "vertical portrait photo"
    if ratio > 1.33:
        return "horizontal photo, person in scene"
    return "portrait photo"


def load_sidecar_captions(input_dir: Path) -> dict:
    """captions.json: {"文件名": "视角/姿态/场景/服装/表情/构图描述"}。

    用户手写条目优先;prepare 自动标注只补缺失条目,不覆盖已有。
    值若为 dict(结构化标注),拼成中文描述串。"""
    p = input_dir / "captions.json"
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"警告:captions.json 解析失败({e}),按无标注处理,不覆盖原文件")
        return {}
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                v = "，".join(str(v[f]) for f in
                               ("view", "pose", "scene", "outfit",
                                "expression", "framing") if v.get(f))
            if str(v).strip():
                out[str(k)] = str(v).strip()
    return out


# ---------------------------------------------------------------- 自动标注
CAPTION_FIELDS = ("view", "pose", "scene", "outfit", "expression", "framing")
CAPTION_PROMPT = (
    "你是人物照片标注员。只看图客观描述,不要猜测身份、姓名、年龄。"
    "严格只输出一个 JSON 对象,不要解释、不要 markdown 代码块,字段:"
    '{"view":"视角:正面/侧面/45度侧脸/背面回眸/背面 之一",'
    '"pose":"姿态:如站立/坐姿/行走/骑行/倚靠/手持物品",'
    '"scene":"场景:如咖啡馆/办公室/海边/街道/室内",'
    '"outfit":"服装:颜色+款式,如浅色针织衫配长裙",'
    '"expression":"表情:如微笑看镜头/平静/大笑",'
    '"framing":"构图:特写/半身/全身 之一"}。'
    "看不清的字段填空字符串。全部用简体中文,每字段不超过12字。"
)

_FILENAME_HINTS = [
    (("front", "正面"), "正面"), (("side", "profile", "侧"), "侧面"),
    (("back", "背面", "回眸"), "背面回眸"), (("office", "办公室"), "办公室"),
    (("cafe", "coffee", "咖啡"), "咖啡馆"), (("beach", "sea", "海边"), "海边"),
    (("bench", "长椅"), "长椅"), (("bike", "cycling", "骑"), "骑行"),
    (("sit", "sitting", "坐"), "坐姿"), (("stand", "standing", "站"), "站立"),
    (("walk", "walking", "走"), "行走"), (("full", "全身"), "全身"),
    (("half", "半身"), "半身"), (("close", "特写"), "特写"),
]


def filename_caption(path: Path, w: int, h: int) -> str:
    """兜底标注:只用文件名关键词+画面比例,不假装看图识别。"""
    stem = path.stem.lower()
    hits = []
    for keys, label in _FILENAME_HINTS:
        if any(k in stem for k in keys) and label not in hits:
            hits.append(label)
    ratio = w / h if h else 1
    hits.append("竖幅肖像" if ratio < 0.75 else
                "横幅场景照" if ratio > 1.33 else "肖像照")
    return "，".join(hits)


def _parse_caption_reply(text: str) -> str:
    """解析视觉模型回复:优先 JSON 字段拼接,失败则清洗纯文本。"""
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            parts = [str(obj[f]).strip() for f in CAPTION_FIELDS
                     if str(obj.get(f) or "").strip()]
            if parts:
                return "，".join(parts)[:120]
        except Exception:
            pass
    clean = re.sub(r"[`#*\n\r]+", " ", text).strip(" ，,。")
    return clean[:120]


class AgnesCaptionProvider:
    """Agnes 视觉标注:agnes-2.5-flash image_to_text(多模态)。

    key/base_url/model 全部走 config.settings(.env),不打印 key。"""
    name = "agnes"

    def __init__(self):
        sys.path.insert(0, str(ROOT))
        from config.settings import settings
        if not settings.agnes_api_key:
            raise RuntimeError("未配置 AGNES_API_KEY")
        from api_engines.agnes import AgnesEngine
        self.engine = AgnesEngine(
            api_key=settings.agnes_api_key,
            base_url=settings.agnes_base_url,
            vision_model=settings.agnes_vision_model)
        self.model = settings.agnes_vision_model

    def caption(self, path: Path) -> str:
        from PIL import Image
        img = Image.open(path).convert("RGB")
        img.thumbnail((1024, 1024))  # 缩小上传,识别视角/姿态足够
        reply = self.engine.image_to_text(img, prompt=CAPTION_PROMPT)
        result = _parse_caption_reply(reply)
        if not result:
            raise RuntimeError("视觉模型返回为空")
        return result


def make_caption_provider():
    """可插拔 provider:环境变量 CHARACTER_CAPTION_PROVIDER。

    agnes(默认)|filename(只兜底)|none(关闭)。返回 (provider|None, 说明)。"""
    kind = os.environ.get("CHARACTER_CAPTION_PROVIDER", "agnes").strip().lower()
    if kind in ("none", "off", "filename"):
        return None, kind
    try:
        provider = AgnesCaptionProvider()
        return provider, f"agnes/{provider.model}"
    except Exception as e:
        print(f"警告:Agnes 视觉标注不可用({e}),回退文件名兜底标注")
        return None, "filename(agnes不可用)"


def auto_caption_missing(input_dir: Path, kept: list, sidecar: dict,
                         enabled: bool) -> dict:
    """为 kept 中缺标注的图逐图自动标注,写回 input/captions.json。

    已有条目不覆盖;单图失败跳过并警告(用文件名兜底),不中断建包。
    返回 {文件名: 来源} 供质量报告记录。"""
    sources = {c["path"].name: "existing" for c in kept
               if sidecar.get(c["path"].name)}
    missing = [c for c in kept if not sidecar.get(c["path"].name)]
    if not missing:
        return sources
    if not enabled:
        print(f"自动标注已关闭:{len(missing)} 张图无 caption"
              "(dataset 只写构图比例描述)")
        return sources
    provider, label = make_caption_provider()
    print(f"自动标注 {len(missing)} 张图(provider={label})...")
    for c in missing:
        name = c["path"].name
        if provider is None:
            sidecar[name] = filename_caption(c["path"], c["w"], c["h"])
            sources[name] = "filename"
            print(f"  {name}: {sidecar[name]}(文件名兜底,非视觉识别)")
            continue
        try:
            sidecar[name] = provider.caption(c["path"])
            sources[name] = label
            print(f"  {name}: {sidecar[name]}")
        except Exception as e:
            sidecar[name] = filename_caption(c["path"], c["w"], c["h"])
            sources[name] = "filename"
            print(f"  警告:{name} 视觉识别失败({e}),"
                  f"用文件名兜底: {sidecar[name]}")
    try:
        (input_dir / "captions.json").write_text(
            json.dumps(sidecar, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8")
        print(f"captions.json 已更新: {input_dir / 'captions.json'}"
              f"({len(sidecar)} 条,已有条目未覆盖)")
    except Exception as e:
        print(f"警告:captions.json 写回失败({e}),标注仍用于本次 dataset")
    return sources


def image_files(directory: Path) -> list:
    """目录顶层的图片文件(不存在的目录返回空)。"""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir()
                  if p.is_file() and p.suffix.lower() in IMAGE_EXTS)


def seed_input_from_references(out: Path) -> list:
    """默认 input 缺失/为空时,用 references/ 播种 input/。

    模板人物只有 references/reference.webp+scene2.webp、没有 input,
    直接 prepare 会报输入目录不存在。这里自动创建 input/ 并复制
    references 图片作为初始 input(不覆盖已有文件),之后扩图往
    input/ 加即可。返回复制后的 input 图片列表。
    """
    input_dir = out / "input"
    refs = image_files(out / "references")
    if not refs:
        return []
    input_dir.mkdir(parents=True, exist_ok=True)
    copied = []
    for src in refs:
        dest = input_dir / src.name
        if dest.exists():
            if hashlib.md5(dest.read_bytes()).hexdigest() == \
                    hashlib.md5(src.read_bytes()).hexdigest():
                copied.append(dest)
                continue
            stem, suffix, n = src.stem, src.suffix, 2
            while dest.exists():
                dest = input_dir / f"{stem}_ref{n}{suffix}"
                n += 1
        shutil.copy2(src, dest)
        copied.append(dest)
    print(f"默认 input 不存在/为空,已用 references/ 的 {len(refs)} 张图"
          f"播种初始 input: {input_dir}")
    print("  之后扩图直接往 input/ 加照片,再重新 prepare 即可。")
    return copied


# ---------------------------------------------------------------- prepare
def cmd_prepare(args) -> int:
    if not args.i_have_authorization:
        print("拒绝:只处理本人或书面授权人物。确认授权后加 --i-have-authorization")
        return 2
    from PIL import Image

    name = slugify(args.name)
    trigger = slugify(args.trigger or name)
    out = CHARACTERS_DIR / name
    # --input 省略时用统一目录 assets/characters/<name>/input;
    # 默认 input 不存在/为空时回退 references/ 播种(模板人物常见)。
    # 显式 --input 写错则直接报错,不静默回退。
    input_dir = Path(args.input) if args.input else out / "input"
    if args.input and not input_dir.is_dir():
        print(f"输入目录不存在: {input_dir}")
        print(f"把照片放到 {out / 'input'} 后重试,或用 --input 指定外部目录")
        return 2
    if not args.input and not image_files(input_dir):
        if not seed_input_from_references(out):
            print(f"输入目录不存在/为空: {input_dir}")
            print(f"references 也没有可用图片: {out / 'references'}")
            print(f"把照片放到 {out / 'input'}(推荐)或 {out / 'references'} 后重试,"
                  "或用 --input 指定外部目录")
            return 2
    existing_profile = {}
    for cfg_name in ("profile.json", "character.json"):
        cfg_file = out / cfg_name
        if cfg_file.exists():
            try:
                existing_profile = json.loads(cfg_file.read_text(encoding="utf-8"))
            except Exception:
                existing_profile = {}
            break
    is_template = str(existing_profile.get("status") or "").lower() in (
        "template", "template_only")
    if existing_profile and not is_template and not args.force:
        print(f"人物包已存在: {out}(覆盖加 --force,原包不自动删除)")
        return 2

    sidecar = load_sidecar_captions(input_dir)
    report = {"name": name, "trigger": trigger, "input": str(input_dir),
              "kept": [], "rejected": []}
    seen_md5, seen_ahash, candidates = set(), [], []

    for path in sorted(input_dir.iterdir()):
        if path.suffix.lower() not in IMAGE_EXTS or not path.is_file():
            continue
        try:
            img = Image.open(path)
            img.verify()
            img = Image.open(path).convert("RGB")
        except Exception as e:
            report["rejected"].append({"file": path.name, "reason": f"无法读取: {e}"})
            continue
        w, h = img.size
        if min(w, h) < MIN_SIDE:
            report["rejected"].append(
                {"file": path.name, "reason": f"短边 {min(w, h)} < {MIN_SIDE},太糊/太小"})
            continue
        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        if md5 in seen_md5:
            report["rejected"].append({"file": path.name, "reason": "完全重复"})
            continue
        ah = ahash(img)
        if any(bin(ah ^ old).count("1") <= 4 for old in seen_ahash):
            report["rejected"].append({"file": path.name, "reason": "近重复(同一画面)"})
            continue
        seen_md5.add(md5)
        seen_ahash.append(ah)
        candidates.append({"path": path, "w": w, "h": h, "md5": md5,
                           "sharpness": round(sharpness(img), 1)})

    # references 保护:已有 profile references 对应的 input 图优先保留,
    # 脸部标准图不被姿态图按清晰度挤掉。匹配双路:md5 相同,
    # 或去编号前缀的 stem 相同(references/face_standard.png
    # 对 input/01_face_standard.png)。
    def _norm_stem(stem: str) -> str:
        return re.sub(r"^\d+[_-]", "", stem).lower()

    priority_rank = {}
    existing_refs = existing_profile.get("references") or []
    if isinstance(existing_refs, str):
        existing_refs = [existing_refs]
    for rank, rel in enumerate(existing_refs):
        rel = str(rel).replace("\\", "/")
        ref_file = out / rel
        ref_md5 = (hashlib.md5(ref_file.read_bytes()).hexdigest()
                   if ref_file.is_file() else "")
        ref_stem = _norm_stem(Path(rel).stem)
        for c in candidates:
            if c["path"].name in priority_rank:
                continue
            if (ref_md5 and c.get("md5") == ref_md5) or \
                    _norm_stem(c["path"].stem) == ref_stem:
                priority_rank[c["path"].name] = rank
                break
    for c in candidates:
        c["priority_rank"] = priority_rank.get(c["path"].name)

    # 质量排序:已有 references 优先(按 profile 顺序),其余清晰度优先;
    # --max-images 默认 30,0/负数不限,质量筛选(模糊/太小/重复)照旧。
    max_images = getattr(args, "max_images", MAX_IMAGES)
    candidates.sort(key=lambda c: (
        c["priority_rank"] is None,
        c["priority_rank"] if c["priority_rank"] is not None else 0,
        -c["sharpness"], c["path"].name))
    if max_images and max_images > 0:
        kept, overflow = candidates[:max_images], candidates[max_images:]
    else:
        kept, overflow = candidates, []
    for c in overflow:
        report["rejected"].append(
            {"file": c["path"].name,
             "reason": f"超过 {max_images} 张上限(--max-images),质量排序靠后"})
    report["max_images"] = max_images if max_images and max_images > 0 else 0
    report["references_protected"] = [
        c["path"].name for c in kept if c["priority_rank"] is not None]
    if len(kept) < MIN_IMAGES:
        print(f"警告:可用照片只有 {len(kept)} 张(建议 {MIN_IMAGES} 张以上,"
              "多角度/多服装/多场景)。仍继续建包,锁脸效果可能不稳。")

    caption_sources = auto_caption_missing(
        input_dir, kept, sidecar, getattr(args, "auto_caption", True))
    report["caption_sources"] = caption_sources

    # references 评分制选图(不只按清晰度):
    # 已有 profile references 最高优先;其次脸部占比/半身近景、清晰度、
    # 角度多样性(正面/45度/侧脸/回眸贪心补齐)、服装场景不重复;
    # 纯灰背景姿态图、背面无脸不进 references(仍进 dataset)。
    # 无 caption 时用文件名推断,推断不到按清晰度。
    _ANGLE_WORDS = {
        "正面": ("正面", "正脸", "face", "看镜头"),
        "45度": ("45", "四分之三", "3/4", "侧转", "斜侧"),
        "侧脸": ("侧脸", "侧面", "90°", "90度", "profile"),
        "回眸": ("回眸", "回头", "回望", "转头"),
    }
    _SCENE_WORDS = ("和服", "浴衣", "泳衣", "泳装", "针织", "连衣裙", "长裙",
                    "旗袍", "汉服", "办公室", "咖啡馆", "海边", "图书馆",
                    "画室", "窗边", "走廊", "卧室", "泳池", "瑜伽", "舞蹈",
                    "街道", "公园", "山", "雪", "樱花", "夜景", "黄昏")
    _FACE_WORDS = ("face", "正面", "半身", "特写", "近景", "大脸", "托腮",
                   "头像", "肖像", "portrait")
    _POSE_PREFIX = ("瑜伽_", "舞蹈_", "运动_", "动态_", "生活_", "职场_",
                    "季节_", "姿态", "pose")
    sharp_sorted = sorted(c["sharpness"] for c in kept)

    def _ref_score(c):
        text = (c["path"].name + " " + sidecar.get(c["path"].name, "")).lower()
        reasons, score = [], 0.0
        if c.get("priority_rank") is not None:
            score += 1000 - 100 * c["priority_rank"]  # 间距100保证profile顺序
            reasons.append("已有profile references优先保留")
        face_hits = [w for w in _FACE_WORDS if w in text]
        if face_hits:
            score += min(30, 12 * len(face_hits))
            reasons.append(f"脸部/半身近景({','.join(face_hits[:3])})")
        if sharp_sorted:
            pct = sharp_sorted.index(c["sharpness"]) / max(1, len(sharp_sorted) - 1)
            score += round(20 * pct, 1)
            reasons.append(f"清晰度百分位{int(pct * 100)}")
        angles = [a for a, ws in _ANGLE_WORDS.items()
                  if any(w in text for w in ws)]
        c["_angles"] = angles
        c["_scenes"] = [w for w in _SCENE_WORDS if w in text]
        if "全身" in text:
            score -= 15
            reasons.append("全身构图降权")
        if c["path"].name.startswith(_POSE_PREFIX):
            score -= 10
            reasons.append("姿态库图降权")
        excluded = ""
        if any(w in text for w in ("纯灰", "灰背景", "灰色背景", "纯色背景")):
            excluded = "纯灰/纯色背景姿态图不进references"
        elif any(w in text for w in ("背面", "背影", "后背")) and not any(
                w in text for w in ("回眸", "回头", "回望")):
            excluded = "背面无脸不进references"
        c["_ref_excluded"] = excluded
        if excluded:
            reasons.append(excluded)
        return round(score, 1), reasons

    for c in kept:
        c["_ref_score"], c["_ref_reasons"] = _ref_score(c)

    n_refs = max(0, args.references)
    selected, covered_angles, used_scenes = [], set(), set()
    pool = list(kept)
    while pool and len(selected) < n_refs:
        def _adjusted(c):
            adj = c["_ref_score"]
            new_angles = [a for a in c["_angles"] if a not in covered_angles]
            adj += 25 * len(new_angles)
            adj -= 8 * len([w for w in c["_scenes"] if w in used_scenes])
            return adj
        eligible = [c for c in pool
                    if not c["_ref_excluded"]
                    or c.get("priority_rank") is not None]
        if not eligible:
            eligible = pool  # 合格图不足时兜底,理由里写明
            for c in eligible:
                if not any("兜底入选" in r for r in c["_ref_reasons"]):
                    c["_ref_reasons"].append("合格图不足兜底入选")
        pick = max(eligible, key=_adjusted)
        pick["_ref_final"] = round(_adjusted(pick), 1)
        new_angles = [a for a in pick["_angles"] if a not in covered_angles]
        if new_angles:
            pick["_ref_reasons"].append(f"补角度:{','.join(new_angles)}")
        covered_angles.update(pick["_angles"])
        used_scenes.update(pick["_scenes"])
        selected.append(pick)
        pool.remove(pick)
    report["references_selection"] = [
        {"file": c["path"].name, "score": c.get("_ref_final", c["_ref_score"]),
         "reasons": c["_ref_reasons"]} for c in selected]
    # 入选 references 排到 kept 最前(写 references 取前 N),其余按清晰度
    rest = sorted(pool, key=lambda c: (-c["sharpness"], c["path"].name))
    kept = selected + rest

    refs_dir = out / "references"
    dataset_dir = out / "dataset" / f"{args.repeat}_{name}"
    for d in (refs_dir, dataset_dir, out / "training", out / "lora"):
        d.mkdir(parents=True, exist_ok=True)

    # 清理上次 prepare 的生成物,避免残留混入训练/参考池:
    # dataset/<repeat>_<name> 是 prepare 生成目录,清其中图片+caption
    # (含旧版具名残留如 face_standard.jpg);其它扩展名/子目录不动。
    # references 只清生成命名 <name>_NN.png,具名模板图(face_*.png 等)
    # 保留(模板播种 input 仍可能用到),profile 不再引用即不生效。
    # input 永不动。
    cleaned = []
    for f in sorted(dataset_dir.iterdir()):
        if f.is_file() and f.suffix.lower() in IMAGE_EXTS | {".txt"}:
            f.unlink()
            cleaned.append(f"dataset/{dataset_dir.name}/{f.name}")
    ref_pat = re.compile(rf"^{re.escape(name)}_\d+\.png$", re.IGNORECASE)
    for f in sorted(refs_dir.iterdir()):
        if f.is_file() and ref_pat.match(f.name):
            f.unlink()
            cleaned.append(f"references/{f.name}")
    report["cleaned_stale"] = cleaned
    if cleaned:
        print(f"  清理上次生成残留 {len(cleaned)} 个文件")

    ref_names = []
    for i, c in enumerate(kept, 1):
        stem = f"{name}_{i:02d}"
        img = Image.open(c["path"]).convert("RGB")
        # 参考图:原图副本(前 N 张质量最好者作锁脸参考)
        if i <= args.references:
            ref = refs_dir / f"{stem}.png"
            img.save(ref)
            ref_names.append(f"references/{ref.name}")
        # 数据集:统一尺寸 jpg + caption
        ds = img.copy()
        ds.thumbnail((DATASET_MAX_SIDE, DATASET_MAX_SIDE))
        ds.save(dataset_dir / f"{stem}.jpg", quality=92)
        extra = sidecar.get(c["path"].name, "").strip()
        caption = f"{trigger}, {framing_caption(c['w'], c['h'])}"
        if extra:
            caption += f", {extra}"
        (dataset_dir / f"{stem}.txt").write_text(caption, encoding="utf-8")
        report["kept"].append({"file": c["path"].name, "as": stem,
                               "size": [c["w"], c["h"]],
                               "sharpness": c["sharpness"], "caption": caption,
                               "caption_source": caption_sources.get(c["path"].name, ""),
                               "reference_protected": c.get("priority_rank") is not None})

    # 合并已有模板 profile(名字/职业/外貌等)。照片足够才转 ready;
    # 少于 MIN_IMAGES(如模板只有 2 张)保持 template 并警告,
    # 不误报稳定,list/check 显示与此一致。
    new_status = "ready" if len(kept) >= MIN_IMAGES else "template"
    character = dict(existing_profile)
    character.update({
        "id": name,
        "name": existing_profile.get("name") or name,
        "display_name": (existing_profile.get("display_name")
                         or existing_profile.get("name") or name),
        "trigger": trigger,
        "status": new_status,
        "origin": (getattr(args, "origin", "")
                   or existing_profile.get("origin") or "real"),
        "authorized": True,
        "glasses": args.glasses or existing_profile.get("glasses") or "as_reference",
        "identity_zh": args.identity or existing_profile.get("identity_zh")
            or "严格保留参考图中同一个人的真实样貌,不要美化、不要改变脸型",
        "default_outfit_zh": args.outfit or existing_profile.get("outfit")
            or existing_profile.get("default_outfit_zh") or "日常合体服装",
        "default_scene_zh": args.scene or existing_profile.get("scene")
            or existing_profile.get("default_scene_zh") or "自然光日常场景",
        "default_view_zh": existing_profile.get("default_view_zh")
            or "单人照片,近距离陪伴视角,像拍摄者就在身边,转头看向镜头;不要出现第二个人",
        "negative_zh": existing_profile.get("negative_zh")
            or existing_profile.get("negative")
            or "不要第二个人、不要改变脸型、不要美化过度",
        "references": ref_names,
        "dataset": f"dataset/{args.repeat}_{name}",
        "lora_path": existing_profile.get("lora_path") or "",
        "lora_weight": existing_profile.get("lora_weight") or 0.8,
    })
    character.pop("reference", None)
    if new_status != "template":
        # 转 ready 后清掉旧的 template 说明,避免 note/status 不一致
        character.pop("note", None)
    if new_status == "template":
        character["note"] = (f"只有 {len(kept)} 张可用照片,status 保持 template;"
                             f"扩到 {MIN_IMAGES}-20 张后重新 prepare 转 ready")
    payload = json.dumps(character, ensure_ascii=False, indent=2)
    (out / "profile.json").write_text(payload, encoding="utf-8")
    # 旧脚本兼容副本
    (out / "character.json").write_text(payload, encoding="utf-8")
    (out / "quality_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# {name} 人物包质量报告", "",
          f"- trigger: `{trigger}`  保留 {len(kept)} 张 / 拒绝 {len(report['rejected'])} 张",
          f"- 参考图 {len(ref_names)} 张,dataset `{character['dataset']}`",
          f"- 摄入上限 --max-images: "
          f"{report['max_images'] if report['max_images'] else '不限'}"
          f"(保留 {len(kept)} / 拒绝 {len(report['rejected'])})",
          f"- 已有 references 优先保留: "
          f"{', '.join(report['references_protected']) or '无'}",
          "", "## references 入选(评分制)"]
    md += [f"- {r['file']}: {r['score']} 分({';'.join(r['reasons'])})"
           for r in report.get("references_selection", [])] or ["- 无"]
    md += ["", "## 拒绝"]
    md += [f"- {r['file']}: {r['reason']}" for r in report["rejected"]] or ["- 无"]
    (out / "quality_report.md").write_text("\n".join(md), encoding="utf-8")

    print(f"人物包完成: {out}")
    print(f"  保留 {len(kept)} 张,参考图 {len(ref_names)} 张,拒绝 {len(report['rejected'])} 张")
    print(f"  status={new_status}" + (
        f"(照片少于 {MIN_IMAGES} 张,保持 template,扩图后重新 prepare 转 ready)"
        if new_status == "template" else ""))
    print(f"  下一步: python scripts/character_pipeline.py check --name {name}")
    print(f"  生成:   python scripts/character_pipeline.py generate --name {name} "
          f"--scene \"咖啡馆\"")
    return 0


# ---------------------------------------------------------------- check
def load_character(name: str) -> tuple[Path, dict]:
    out = CHARACTERS_DIR / slugify(name)
    cfg_path = next((out / n for n in ("profile.json", "character.json")
                     if (out / n).exists()), None)
    if cfg_path is None:
        # 旧模板目录 fallback
        legacy = ROOT / "assets" / "character_templates" / slugify(name)
        if (legacy / "profile.json").exists():
            out, cfg_path = legacy, legacy / "profile.json"
        else:
            raise SystemExit(f"人物包不存在: {out / 'profile.json'}(先跑 prepare)")
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    # 模板 profile 字段归一化,check/generate/train 共用
    cfg.setdefault("name", slugify(name))
    cfg.setdefault("trigger", slugify(name))
    cfg.setdefault("glasses", "as_reference")
    refs = cfg.get("references") or ([cfg["reference"]] if cfg.get("reference") else [])
    if isinstance(refs, dict):
        refs = list(refs.values())
    # 模板 references 是裸文件名,统一补 references/ 前缀(文件已迁移时)
    norm_refs = []
    for rel in refs:
        rel = str(rel)
        if "/" not in rel and "\\" not in rel and (out / "references" / rel).exists():
            rel = f"references/{rel}"
        norm_refs.append(rel)
    cfg["references"] = norm_refs
    cfg.setdefault("dataset", f"dataset/{DEFAULT_REPEAT}_{slugify(name)}")
    cfg.setdefault("lora_path", "")
    cfg.setdefault("identity_zh", "严格保留参考图中同一个人的真实样貌,不要美化、不要改变脸型")
    cfg.setdefault("default_outfit_zh", cfg.get("outfit") or "日常合体服装")
    cfg.setdefault("default_scene_zh", cfg.get("scene") or "自然光日常场景")
    cfg.setdefault("default_view_zh",
                   "单人照片,近距离陪伴视角,像拍摄者就在身边,转头看向镜头;不要出现第二个人")
    cfg.setdefault("negative_zh", cfg.get("negative")
                   or "不要第二个人、不要改变脸型、不要美化过度")
    raw_status = str(cfg.get("status") or "").lower()
    cfg["status"] = "template" if raw_status in ("template", "template_only") else (
        "ready" if raw_status == "ready" or (out / "dataset").is_dir() else "template")
    return out, cfg


def cmd_check(args) -> int:
    out, cfg = load_character(args.name)
    ok = True
    for rel in cfg["references"]:
        exists = (out / rel).exists()
        print(("OK " if exists else "缺失"), rel)
        ok = ok and exists
    ds = out / cfg["dataset"]
    imgs = sorted(ds.glob("*.jpg")) if ds.exists() else []
    caps = [p for p in imgs if p.with_suffix(".txt").exists()]
    print(f"dataset: {len(imgs)} 图 / {len(caps)} caption ({cfg['dataset']})")
    # dataset 与上次 prepare report 的 kept 一致性:残留/缺失都报错
    report_file = out / "quality_report.json"
    if report_file.exists():
        try:
            kept_items = json.loads(
                report_file.read_text(encoding="utf-8")).get("kept", [])
        except Exception:
            kept_items = []
        expected = {item.get("as") for item in kept_items if item.get("as")}
        actual = {p.stem for p in imgs}
        if expected and actual != expected:
            print(f"不一致:dataset {len(actual)} 图 != report kept "
                  f"{len(expected)} 张;多余 {sorted(actual - expected)} "
                  f"缺失 {sorted(expected - actual)}")
            print("重跑 prepare 清理残留后再生效")
            ok = False
    print(f"status={cfg['status']} trigger={cfg['trigger']} glasses={cfg['glasses']} "
          f"lora={cfg['lora_path'] or '无(参考图锁脸)'}")
    if cfg["status"] == "template":
        print("模板人物: dataset 可选,扩到15-20张后 prepare 转 ready")
        ok = ok and len(cfg["references"]) >= 1
    else:
        ok = ok and len(imgs) >= 1 and len(imgs) == len(caps)
    print("检查通过" if ok else "检查未通过")
    return 0 if ok else 1


# ---------------------------------------------------------------- generate
def build_prompt(cfg: dict, scene: str, outfit: str, pose: str) -> str:
    sys.path.insert(0, str(ROOT))
    from core.safety import (SafetyBlockedError, character_origin,
                             characters_chain_label, format_safety_status,
                             gate_prompt, get_safety_settings)
    settings = get_safety_settings()
    status = format_safety_status(settings)
    _origin = character_origin(cfg.get("id") or cfg.get("name"))
    _real = _origin != "fictional"
    _art_exempt = (not _real) and bool(settings.get("allow_art_nude"))
    print(f"[safety] {status} · "
          f"{characters_chain_label(cfg.get('id') or cfg.get('name'))}")

    def _gate(text, label):
        if settings["effective"] and not _art_exempt:
            hit = [term for term in BLOCKED_TERMS
                   if term.lower() in (text or "").lower()]
            if hit:
                raise SystemExit(
                    f"拒绝性化/人体艺术生成: {label} 命中「{hit[0]}」（{status}）")
        try:
            gated, info = gate_prompt(text or "", real_person=_real)
        except SafetyBlockedError as e:
            raise SystemExit(f"拒绝生成(安全拦截 {label}): {e}（{status}）")
        if info["hit_count"]:
            print(f"[safety] {label} 替换命中 {info['hit_count']} 处: {info['hits']}")
        remaining = [term for term in BLOCKED_TERMS
                     if term.lower() in gated.lower()]
        if remaining and settings["effective"] and not _art_exempt:
            raise SystemExit(
                f"拒绝性化/人体艺术生成: {label} 命中「{remaining[0]}」（{status}）")
        if remaining:
            print(f"[safety] 过滤未生效,{label} 普通敏感词 {remaining} "
                  f"按当前开关放行（{status}）;供应商自身审核仍在")
        return gated

    scene = _gate(scene, "scene")
    outfit = _gate(outfit, "outfit")
    pose = _gate(pose, "pose")
    # cfg 默认文案同样过门(negative_zh 是负面词,不查普通词表)
    cfg = dict(cfg)
    for key in ("default_view_zh", "identity_zh",
                "default_outfit_zh", "default_scene_zh"):
        if cfg.get(key):
            cfg[key] = _gate(cfg[key], key)
    glasses = {"always": "戴细框眼镜", "never": "无眼镜",
               "as_reference": "眼镜与参考图一致"}.get(cfg["glasses"], "无眼镜")
    # 多张参考图曾被 Agnes 理解成多人克隆:prompt 必须双语强约束单人
    single = ("exactly one person, solo portrait, only one woman in the frame, "
              "no clones, no twins, no duplicate person, no second person, "
              "no group photo, no collage, no split screen. "
              "画面中只能有一位女性,单人肖像,禁止克隆、双胞胎、重复人物、合影和拼图")
    parts = [single, cfg["default_view_zh"], cfg["identity_zh"], glasses,
             f"穿{outfit or cfg['default_outfit_zh']}",
             scene or cfg["default_scene_zh"]]
    if pose:
        parts.append(pose)
    parts.append("真实照片质感")
    parts.append(cfg["negative_zh"])
    return "。".join(p.strip("。") for p in parts if p) + "。"


# pose 关键词 -> caption 中应命中的词(用于选最匹配的单张参考图)
POSE_KEYWORDS = [
    (("正面", "front"), ("正面", "看镜头")),
    (("侧身", "转头", "回头", "side", "turn"), ("侧身", "转头", "回头", "侧脸")),
    (("侧脸", "45度", "45 度", "profile"), ("侧脸", "45度", "侧身")),
    (("全身", "full"), ("全身",)),
    (("半身", "half"), ("半身",)),
    (("坐", "长椅", "bench"), ("坐", "长椅")),
]


def reference_captions(out: Path, cfg: dict) -> dict:
    """stem -> caption。优先 quality_report,其次 dataset 同名 txt。

    注意 references 按清晰度排序命名,_01 不一定是正面图,
    选图必须看 caption,不能按编号猜。"""
    caps = {}
    report = out / "quality_report.json"
    if report.exists():
        try:
            for item in json.loads(report.read_text(encoding="utf-8")).get("kept", []):
                if item.get("as") and item.get("caption"):
                    caps[item["as"]] = item["caption"]
        except Exception:
            pass
    ds = out / cfg.get("dataset", "")
    if ds.is_dir():
        for txt in ds.glob("*.txt"):
            caps.setdefault(txt.stem, txt.read_text(encoding="utf-8", errors="ignore"))
    return caps


def select_references(out: Path, cfg: dict, pose: str, scene: str,
                      outfit: str, count: int) -> list:
    """generate 只传 1 张(最多 2 张)最匹配参考图。

    实测:一次传 4 张 references,Agnes 会生成 3 个克隆人物并排,
    违反单人要求。人物包里仍保存全部参考图,这里只做选图。"""
    count = max(1, min(2, count))
    refs = [out / rel for rel in cfg["references"]]
    if len(refs) <= count:
        return refs
    caps = reference_captions(out, cfg)
    query = f"{pose} {scene} {outfit}".lower()

    def score(idx_ref) -> tuple:
        idx, ref = idx_ref
        cap = caps.get(ref.stem, "").lower()
        s = 0
        for triggers, hits in POSE_KEYWORDS:
            if any(t in query for t in triggers):
                s += 5 * sum(1 for h in hits if h in cap)
        # 场景/服装词直接命中 caption 也加分
        for text in (scene, outfit):
            for token in re.split(r"[,，、\s]+", text or ""):
                if len(token) >= 2 and token.lower() in cap:
                    s += 2
        return (s, -idx)  # 同分保持原顺序

    ranked = sorted(enumerate(refs), key=score, reverse=True)
    return [ref for _, ref in ranked[:count]]


def cmd_generate(args) -> int:
    out, cfg = load_character(args.name)
    prompt = build_prompt(cfg, args.scene, args.outfit, args.pose)
    refs = select_references(out, cfg, args.pose, args.scene, args.outfit,
                             getattr(args, "refs", 1))
    print("prompt:", prompt)
    print("references:", [str(p) for p in refs])
    print("strength:", args.strength,
          "| lora:", cfg["lora_path"] or "无,参考图锁脸")
    # 输出目录统一走 resolver(与 daily/painting/pose/manga 同一规则)
    sys.path.insert(0, str(ROOT / "scripts"))
    from character_resolver import output_dir, resolve_character
    out_dir = output_dir(resolve_character(slugify(args.name)),
                         "portrait", root=ROOT)
    print("输出目录:", out_dir)
    if args.dry_run:
        print("[dry-run] 未生图")
        return 0
    sys.path.insert(0, str(ROOT))
    from skills.image_generator.skill import ImageGenerator
    out_dir.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(out_dir)})
    result = gen.generate_from_image(prompt, refs, strength=args.strength)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "success" else 1


# ---------------------------------------------------------------- train
KOHYA_CONFIG = """# kohya sd-scripts LoRA 配置({name} / trigger={trigger})
# 本地无独显不要在本机跑;用 training/train_colab.ipynb 在 Colab T4 上训练。
[model]
base_model = "stabilityai/stable-diffusion-xl-base-1.0"  # 或换本地一致的写实底模
[dataset]
train_data_dir = "dataset"
resolution = 1024
batch_size = 1
[network]
network_module = "networks.lora"
network_dim = 32
network_alpha = 16
[training]
learning_rate = 1e-4
text_encoder_lr = 5e-5
max_train_epochs = 10
save_every_n_epochs = 2
mixed_precision = "fp16"
output_name = "{name}_lora"
"""


def colab_notebook(name: str, trigger: str) -> dict:
    cells = [
        ("markdown", f"# {name} LoRA 训练(trigger={trigger})\n"
                     "运行时选 T4 GPU。把 training/dataset.zip 上传到本 notebook 后逐格运行。"),
        ("code", "!nvidia-smi\n!git clone https://github.com/kohya-ss/sd-scripts\n"
                 "%cd sd-scripts\n!pip install -q -r requirements.txt"),
        ("code", "from google.colab import files\nfiles.upload()  # 选 dataset.zip\n"
                 "!unzip -o dataset.zip -d dataset"),
        ("code", "!accelerate launch sdxl_train_network.py "
                 "--pretrained_model_name_or_path=stabilityai/stable-diffusion-xl-base-1.0 "
                 "--train_data_dir=dataset --resolution=1024,1024 --train_batch_size=1 "
                 "--max_train_epochs=10 --save_every_n_epochs=2 "
                 "--network_module=networks.lora --network_dim=32 --network_alpha=16 "
                 "--learning_rate=1e-4 --text_encoder_lr=5e-5 "
                 f"--output_dir=out --output_name={name}_lora "
                 "--mixed_precision=fp16 --cache_latents --gradient_checkpointing"),
        ("code", "from google.colab import files\n"
                 f"files.download('out/{name}_lora.safetensors')  # 下载后放回人物包 lora/"),
    ]
    return {"cells": [{"cell_type": t, "metadata": {},
                       "source": s.splitlines(keepends=True),
                       **({"outputs": [], "execution_count": None} if t == "code" else {})}
                      for t, s in cells],
            "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3"}},
            "nbformat": 4, "nbformat_minor": 5}


def cmd_train_config(args) -> int:
    out, cfg = load_character(args.name)
    train_dir = out / "training"
    train_dir.mkdir(exist_ok=True)
    (train_dir / "kohya_config.toml").write_text(
        KOHYA_CONFIG.format(name=cfg["name"], trigger=cfg["trigger"]), encoding="utf-8")
    (train_dir / "train_colab.ipynb").write_text(
        json.dumps(colab_notebook(cfg["name"], cfg["trigger"]),
                   ensure_ascii=False, indent=1), encoding="utf-8")
    ds = out / cfg["dataset"]
    zip_path = train_dir / "dataset.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(ds.iterdir()):
            z.write(p, f"{ds.name}/{p.name}")
    print(f"训练包完成: {train_dir}")
    print("  kohya_config.toml / train_colab.ipynb / dataset.zip")
    print("  Colab 选 T4 -> 上传 notebook 与 dataset.zip -> 逐格运行 -> "
          f"下载 {cfg['name']}_lora.safetensors 放回 {out / 'lora'}")
    print("  再把 profile.json 的 lora_path 填为 lora/"
          f"{cfg['name']}_lora.safetensors(本地 SD 推理时加载;云端 Agnes 锁脸不依赖它)")
    return 0


def cmd_list(_args) -> int:
    sys.path.insert(0, str(ROOT / "scripts"))
    from character_resolver import format_character_list
    print(format_character_list(ROOT))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="通用人物专属画像流水线")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="授权照片 -> 人物包")
    p.add_argument("--input", default="", help="照片目录;省略=assets/characters/<name>/input")
    p.add_argument("--name", required=True, help="人物名(英文,作目录名)")
    p.add_argument("--trigger", default="", help="LoRA trigger word,默认同 name")
    p.add_argument("--identity", default="", help="脸部特征描述(写入 character.json)")
    p.add_argument("--outfit", default="", help="默认服装")
    p.add_argument("--scene", default="", help="默认场景")
    p.add_argument("--glasses", choices=["always", "never", "as_reference"],
                   default=None, help="省略=保留已有 profile 设置")
    p.add_argument("--references", type=int, default=4, help="锁脸参考图张数")
    p.add_argument("--max-images", type=int, default=MAX_IMAGES,
                   help="prepare 摄入上限,默认 30;0 或负数=不限(质量筛选照旧)")
    p.add_argument("--origin", choices=["real", "fictional"], default="",
                   help="人物来源:real=真人照片/fictional=虚构;省略保留已有标记,新人物默认 real")
    p.add_argument("--repeat", type=int, default=DEFAULT_REPEAT, help="kohya 每图重复次数")
    p.add_argument("--auto-caption", action=argparse.BooleanOptionalAction,
                   default=True,
                   help="自动识别视角/姿态/场景/服装/表情/构图补全 captions.json"
                        "(默认开,--no-auto-caption 关闭;已有条目不覆盖)")
    p.add_argument("--force", action="store_true")
    p.add_argument("--i-have-authorization", action="store_true",
                   help="确认本人或已获书面授权")
    p.set_defaults(fn=cmd_prepare)

    p = sub.add_parser("check", help="检查人物包")
    p.add_argument("--name", required=True)
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("generate", help="生成专属画像")
    p.add_argument("--name", required=True)
    p.add_argument("--scene", default="")
    p.add_argument("--outfit", default="")
    p.add_argument("--pose", default="")
    p.add_argument("--strength", type=float, default=0.55)
    p.add_argument("--refs", type=int, choices=[1, 2], default=1,
                   help="传给生图模型的参考图张数,默认1,最多2;多张易生成克隆人物")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_generate)

    p = sub.add_parser("train-config", help="生成 LoRA 训练配置/Colab notebook")
    p.add_argument("--name", required=True)
    p.set_defaults(fn=cmd_train_config)

    p = sub.add_parser("list", help="列出人物包")
    p.set_defaults(fn=cmd_list)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
