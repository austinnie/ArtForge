#!/usr/bin/env python3
"""通用人物专属画像流水线:授权照片 -> 人物包 -> (可选 LoRA 训练) -> 专属画像。

现有女主的机制是「参考图锁脸」(assets/portrait/portrait.json +
scripts/portrait_reference.py)+ kohya 格式 LoRA 数据集
(assets/portrait/dataset/10_heroine),并没有已训练的 LoRA 权重。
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

  # 3) 生成专属画像(无 LoRA 时走参考图锁脸;--dry-run 只打印不生图)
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
"""
import argparse
import hashlib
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
MAX_IMAGES = 30
MIN_IMAGES = 10
DEFAULT_REPEAT = 10
# 不做性化/人体艺术流水线:场景/服装出现这些词直接拒绝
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
    """可选 captions.json: {"文件名": "服装/场景/姿势描述"},由用户提供。"""
    p = input_dir / "captions.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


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
        candidates.append({"path": path, "w": w, "h": h,
                           "sharpness": round(sharpness(img), 1)})

    # 质量排序:清晰度优先,截取上限
    candidates.sort(key=lambda c: c["sharpness"], reverse=True)
    kept, overflow = candidates[:MAX_IMAGES], candidates[MAX_IMAGES:]
    for c in overflow:
        report["rejected"].append(
            {"file": c["path"].name, "reason": f"超过 {MAX_IMAGES} 张上限,质量排序靠后"})
    if len(kept) < MIN_IMAGES:
        print(f"警告:可用照片只有 {len(kept)} 张(建议 {MIN_IMAGES}-{MAX_IMAGES} 张,"
              "多角度/多服装/多场景)。仍继续建包,锁脸效果可能不稳。")

    refs_dir = out / "references"
    dataset_dir = out / "dataset" / f"{args.repeat}_{name}"
    for d in (refs_dir, dataset_dir, out / "training", out / "lora"):
        d.mkdir(parents=True, exist_ok=True)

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
                               "sharpness": c["sharpness"], "caption": caption})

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
          f"- 参考图 {len(ref_names)} 张,dataset `{character['dataset']}`", "", "## 拒绝"]
    md += [f"- {r['file']}: {r['reason']}" for r in report["rejected"]] or ["- 无"]
    (out / "quality_report.md").write_text("\n".join(md), encoding="utf-8")

    print(f"人物包完成: {out}")
    print(f"  保留 {len(kept)} 张,参考图 {len(ref_names)} 张,拒绝 {len(report['rejected'])} 张")
    print(f"  status={new_status}" + (
        f"(照片少于 {MIN_IMAGES} 张,保持 template,扩图后重新 prepare 转 ready)"
        if new_status == "template" else ""))
    print(f"  下一步: python scripts/character_pipeline.py check --name {name}")
    print(f"  生成:   python scripts/character_pipeline.py generate --name {name} "
          f"--scene \"咖啡馆\" --dry-run")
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
    for text in (scene, outfit, pose):
        for term in BLOCKED_TERMS:
            if term.lower() in text.lower():
                raise SystemExit(f"拒绝性化/人体艺术生成: 命中「{term}」")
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
    from datetime import date as _date
    out_dir = (ROOT / "output" / "characters" / slugify(args.name)
               / "portrait" / f"{_date.today():%Y%m%d}")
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
    p.add_argument("--repeat", type=int, default=DEFAULT_REPEAT, help="kohya 每图重复次数")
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
