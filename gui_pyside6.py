#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ArtForge PySide6 原生 GUI: 人物锁脸出图(与 PWA 女主流程同步)。

同步范围(对照 pwa/api.py /api/heroine + pwa/static/index.html):
    人物/mode     scripts/character_resolver.py 人物包 + daily/painting/
                  pose/portrait(manga 续写仍走 scripts/heroine_manga.py)
    场景扩池去重  无指定场景时走 heroine_daily 扩池 LIFE(含旅行/文化/
                  节日/自然)+ presets 混合,类别/来源/seed 可选;
                  painting 走 heroine_painting 流派池;历史写入
                  <mode 上级目录>/.scene_history.json,同批与近期去重
    单人 1 图     每张只传 1 张参考图(人物脸/模板/原图三选一),none 传
                  0 张;prompt 首尾加 exactly-one-person 单人约束
    自定义指定    指定场景走 PWA 后端 LLM 实时场景规划(懒加载复用
                  pwa.api._plan_custom_picks_smart,失败由其回退预设
                  姿态池并打日志);指定场景/服装最高优先级首尾重复,
                  strength 上限:有场景 0.45、只指定服装 0.5;自定义时
                  禁用模板图,只传 1 张脸部裁剪参考图
    原图原地引用  选原图后不复制不移动,只传该图 1 张;生成图回原图
                  父目录。原图在历史污染目录 output/input|images 时
                  生成图改落 output/generic/<mode>/<日期>,原图不动
    输出目录      无原图: output/characters/<name>/<mode>/<YYYYMMDD>/,
                  none: output/generic/<mode>/<YYYYMMDD>/
    参考强度      滑杆 0.10-0.90(步进 0.05,越低越像参考图),与数值框同步

pose 模式与 PWA 一致:靠模板姿态图锁定(mode=pose 且不用模板/模板池
为空时明确报错);姿态参考图+脸双图锁定仍用 scripts/heroine_pose.py。

用法(项目根目录):
    pip install -r requirements-gui.txt   # 含 PySide6 与 PWA 后端依赖
    python gui_pyside6.py
"""
from __future__ import annotations

import random
import re
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT / "scripts"
for _p in (ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# 与 PWA HEROINE_MODES 一致;manga 需续写状态,不在此 GUI 内。
MODES: tuple[tuple[str, str], ...] = (
    ("daily", "日常 daily"),
    ("painting", "绘画 painting"),
    ("pose", "姿态 pose（模板锁定）"),
    ("portrait", "肖像 portrait"),
)
MODE_NAMES = tuple(name for name, _ in MODES)

# 各 mode 默认 strength(与 heroine_daily=0.6 / painting,pose=0.55 对齐)。
_MODE_STRENGTH = {"daily": 0.6, "painting": 0.55, "pose": 0.55,
                  "portrait": 0.6}
# 参考强度滑杆范围(与 PWA ref_strength 滑杆一致)。
STRENGTH_MIN, STRENGTH_MAX, STRENGTH_STEP = 0.10, 0.90, 0.05
COUNT_MIN, COUNT_MAX = 1, 12  # 与 PWA /api/heroine count 上限一致

# 生活类别:运行时优先从 heroine_daily.LIFE 动态读取(含扩池新类别),
# 导入失败时用此兜底列表(与扩池后 LIFE 键一致)。
FALLBACK_CATEGORIES = ("办公室", "运动", "瑜伽", "骑行", "日常", "居家",
                       "出行", "海边", "旅行", "文化", "节日", "自然")
SOURCES = (("mix", "混合（生活+预设）"), ("life", "生活场景"),
           ("preset", "Presets 预设"))
TEMPLATES = (("auto", "自动随机"), ("泳衣", "泳衣"), ("芭蕾", "芭蕾"),
             ("写真", "写真"), ("全身", "全身"), ("", "不用模板"))
# 服装组 -> 指定服装文本(与 PWA index.html hOutfitGroup 映射一致);
# 用户填了指定服装时以其为准,服装组只在服装为空时生效。
OUTFIT_GROUPS = {
    "": "",
    "睡衣": "真丝吊带睡裙,居家卧室氛围",
    "泳衣": "黑色连体泳衣,海边泳池场景,全身构图",
    "居家": "针织家居服,温馨客厅",
    "礼服": "黑色晚礼服,优雅晚宴场景",
}
VIEWS = ("", "正面看向镜头", "侧面站立", "背面站立", "背面回眸",
         "近距离半身特写", "全身构图", "撩头发", "伸懒腰迎风",
         "转圈裙摆飞扬", "单手叉腰自信站姿", "坐姿托腮", "倚靠栏杆远望",
         "跳跃腾空", "瑜伽侧平板", "下腰伸展", "抱膝坐地", "躺卧看书",
         "撑伞雨中行走", "弹钢琴侧影", "跳舞旋转")

# 单人约束:与 PWA _run_heroine 自定义/模板分支首尾重复的文案一致。
SOLO = ("exactly one person in the frame, solo portrait, "
        "no second person, no clone, no twin, "
        "no duplicate person. 画面中只能有一个人。")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_POLLUTED_OUTPUT_DIRS = ("input", "images")  # 历史污染:只读引用,不回写


# ---------------------------------------------------------------------------
# 纯逻辑层(不依赖 Qt,可在无 PySide6 环境单测;resolver/规划器可注入桩)
# ---------------------------------------------------------------------------

class ResolverImportError(RuntimeError):
    """character_resolver 导入失败: 启动时明确提示,不静默降级。"""


def load_resolver():
    """导入 scripts/character_resolver.py,失败抛 ResolverImportError。"""
    try:
        import character_resolver
    except Exception as exc:  # ImportError / SyntaxError / 依赖缺失等
        raise ResolverImportError(
            f"无法导入人物解析层 scripts\\character_resolver.py:\n"
            f"  {type(exc).__name__}: {exc}\n"
            f"请确认在项目根目录运行,且该文件存在:\n  {SCRIPTS_DIR / 'character_resolver.py'}"
        ) from exc
    for attr in ("available_characters", "resolve_character", "output_dir",
                 "build_solo_prompt", "select_refs"):
        if not callable(getattr(character_resolver, attr, None)):
            raise ResolverImportError(
                f"scripts\\character_resolver.py 缺少函数 {attr}(),"
                "请确认该文件为最新版。")
    return character_resolver


@dataclass(frozen=True)
class CharacterChoice:
    """人物下拉一项:name 为人物包名(none=不锁人物)。"""
    name: str
    label: str
    status: str
    error: str = ""

    @property
    def display(self) -> str:
        if self.error:
            return f"{self.name} — 解析失败 [{self.status}]"
        if self.name == "none":
            return f"none — {self.label}（不锁人物）[{self.status}]"
        return f"{self.name} — {self.label} [{self.status}]"


def character_choices(resolver, root: Path = ROOT) -> list[CharacterChoice]:
    """人物列表: 数据源 resolver.available_characters(),含 status/label。

    单个人物解析失败不拖垮整个列表,该项标出错误、生成时再明确报错。
    """
    choices: list[CharacterChoice] = []
    try:
        names = resolver.available_characters(root)
    except TypeError:
        names = resolver.available_characters()
    for name in names:
        try:
            try:
                profile = resolver.resolve_character(name, root=root)
            except TypeError:
                profile = resolver.resolve_character(name)
            choices.append(CharacterChoice(
                name=name,
                label=getattr(profile, "label", "") or name,
                status=getattr(profile, "status", "") or "?",
            ))
        except Exception as exc:
            choices.append(CharacterChoice(
                name=name, label=name, status="?",
                error=f"{type(exc).__name__}: {exc}"))
    return choices


def _resolve_profile(resolver, character: str, root: Path):
    try:
        return resolver.resolve_character(character, root=root)
    except TypeError:
        return resolver.resolve_character(character)


def _resolver_output_dir(resolver, profile, mode: str, root: Path) -> Path:
    try:
        return Path(resolver.output_dir(profile, mode, root=root))
    except TypeError:
        return Path(resolver.output_dir(profile, mode))


# ---- 原图原地引用 / 输出目录(与 PWA _resolve_source_output 同规则) ----

def _safe_segment(value, default: str) -> str:
    seg = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip()).strip("_")
    return seg if seg and seg not in (".", "..") else default


def _generic_output_dir(mode: str, root: Path = ROOT) -> Path:
    day = datetime.now().strftime("%Y%m%d")
    return root / "output" / "generic" / _safe_segment(mode, "daily") / day


def is_polluted_output_dir(directory: Path, root: Path = ROOT) -> bool:
    """父目录是 output/input、output/images 或其子目录(历史污染)。"""
    try:
        d = Path(directory).resolve()
    except Exception:
        return False
    for name in _POLLUTED_OUTPUT_DIRS:
        polluted = (root / "output" / name).resolve()
        if d == polluted or polluted in d.parents:
            return True
    return False


def resolve_source_path(source_path: str, root: Path = ROOT) -> Path | None:
    """解析原图路径:空返回 None;绝对路径原样,相对路径按项目根解析。

    显式给出但不存在/不是图片时直接报错,不静默回退到人物参考图。
    原图就地引用:不复制、不移动、不改名。
    """
    text = str(source_path or "").strip().strip('"')
    if not text:
        return None
    p = Path(text).expanduser()
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    if p.suffix.lower() not in _IMAGE_EXTS:
        raise ValueError(f"原图不是支持的图片格式 {sorted(_IMAGE_EXTS)}: {p}")
    if not p.is_file():
        raise ValueError(f"原图不存在或不是文件: {p}")
    return p


def resolve_output(resolver, character: str, mode: str,
                   source_path: str = "",
                   root: Path = ROOT) -> tuple[Path | None, Path, str]:
    """统一解析 (原图|None, 输出目录, origin),规则与 PWA 一致:

    - 有原图: 输出=原图父目录;父目录是 output/input|images 历史污染
      目录时改落 output/generic/<mode>/<日期>,原图不动。
    - 无原图: 人物 output/characters/<name>/<mode>/<日期>;
      none output/generic/<mode>/<日期>(均由 resolver.output_dir 给出)。
    """
    if mode not in MODE_NAMES:
        raise ValueError(f"未知 mode: {mode!r},可用: {', '.join(MODE_NAMES)}")
    source = resolve_source_path(source_path, root=root)
    if source is not None:
        if is_polluted_output_dir(source.parent, root=root):
            return source, _generic_output_dir(mode, root), "source_polluted_generic"
        return source, source.parent, "source"
    profile = _resolve_profile(resolver, character, root)
    return None, _resolver_output_dir(resolver, profile, mode, root), "character"


def preview_output_dir(resolver, character: str, mode: str,
                       source_path: str = "", root: Path = ROOT) -> Path:
    """输出目录预览(不创建): 随人物/mode/原图更新。"""
    return resolve_output(resolver, character, mode, source_path, root)[1]


def clamp_strength(strength: float) -> float:
    """参考强度钳制到滑杆范围 0.10-0.90(与 PWA ref_strength 一致)。"""
    return max(STRENGTH_MIN, min(STRENGTH_MAX, float(strength)))


def custom_strength(requested: float, has_scene: bool) -> float:
    """自定义时压低 strength 上限,避免参考图姿态/背景锁死画面。

    与 PWA _custom_strength 一致:指定场景上限 0.45,只指定服装 0.5。
    """
    cap = 0.45 if has_scene else 0.5
    return min(float(requested), cap)


def face_crop_ref(ref_path, out_dir, log=lambda _msg: None) -> str:
    """裁剪参考图上部中央脸部区域(与 PWA _face_crop_ref 同算法)。

    横向中央 62%、纵向顶部 52%,去掉椅子/背景牵引;裁剪图写
    <out_dir>/.face_refs/,原图不动。失败明确打日志并回退原图。
    """
    src = Path(ref_path)
    try:
        from PIL import Image
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            cw, ch = int(w * 0.62), int(h * 0.52)
            x0 = max(0, (w - cw) // 2)
            crop = im.crop((x0, 0, x0 + cw, ch))
            dst_dir = Path(out_dir) / ".face_refs"
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / f"{src.stem}_custom_face.jpg"
            crop.save(dst, quality=92)
            return str(dst)
    except Exception as exc:
        log(f"脸部裁剪失败,回退原参考图 {src}: {type(exc).__name__}: {exc}")
        return str(src)


# ---- PWA 后端复用: LLM 实时场景规划(懒加载,不复制规划逻辑) ----

def load_custom_planner():
    """懒加载 PWA 后端自定义场景规划器 _plan_custom_picks_smart。

    该函数内部先 LLM 实时生成组合、语义去重,失败/超时/不足时回退
    预设姿态池并打日志(见 pwa/api.py)。导入 pwa.api 会加载 .env
    (AGNES_API_KEY)并建 FastAPI app,但不启动服务器。
    导入失败时明确报错并给出安装命令,不静默退回旧的单场景重复生成。
    """
    try:
        from pwa.api import _plan_custom_picks_smart
    except Exception as exc:
        raise RuntimeError(
            "无法复用 PWA 后端 LLM 场景规划(pwa.api."
            f"_plan_custom_picks_smart): {type(exc).__name__}: {exc}\n"
            "请在项目根目录安装依赖后重试:\n"
            "    pip install -r requirements-gui.txt") from exc
    return _plan_custom_picks_smart


def _load_module(name: str):
    """导入 scripts 下模块(heroine_daily 等),失败明确报错。"""
    import importlib
    try:
        return importlib.import_module(name)
    except Exception as exc:
        raise RuntimeError(
            f"无法导入 scripts\\{name}.py: {type(exc).__name__}: {exc}"
        ) from exc


def life_categories(daily_module=None) -> list[str]:
    """生活类别列表:优先 heroine_daily.LIFE 动态键(含扩池),失败兜底。"""
    try:
        mod = daily_module or _load_module("heroine_daily")
        cats = list(getattr(mod, "LIFE", {}) or {})
        return cats or list(FALLBACK_CATEGORIES)
    except Exception:
        return list(FALLBACK_CATEGORIES)


def _template_pool(root: Path, mode: str, template: str,
                   rng: random.Random, history: list) -> list[Path]:
    """模板姿态图队列:无放回抽取,近期用过的排最后(与 PWA 一致)。"""
    base = root / "assets" / "templates" / "style"
    pool = sorted(base.rglob("*.png")) if base.exists() else []
    if template != "auto":
        pool = [f for f in pool if template in str(f)] or pool
    if mode == "pose" and template == "auto":
        pose_base = root / "assets" / "poses"
        if pose_base.exists():
            pool += sorted(p for p in pose_base.glob("*")
                           if p.suffix.lower() in _IMAGE_EXTS)
    shuffled = pool[:]
    rng.shuffle(shuffled)
    return ([x for x in shuffled if f"pose|{x.name}" not in history]
            + [x for x in shuffled if f"pose|{x.name}" in history])


def plan_picks(*, mode: str, count: int, rng: random.Random, history: list,
               custom_scene: str, custom_outfit: str, category: str = "",
               source: str = "mix", root: Path = ROOT,
               log=lambda _msg: None, planner=None,
               daily_module=None, painting_module=None,
               ) -> tuple[list, list, str]:
    """规划本批 (picks, new_history_keys, scene_source 说明)。

    picks=[(类别, 场景, 服装)];逻辑与 PWA _run_heroine 规划段一致:
    指定场景 -> LLM/预设姿态池规划;painting -> 流派池;
    其余 -> 扩池 LIFE + presets 混合,避近期组合/最近3类别/同批类别重复。
    只指定服装时场景仍走池子、服装统一覆盖为指定服装。
    """
    new_keys: list[str] = []
    expanded = ""
    if custom_scene:
        plan = planner or load_custom_planner()
        log("自定义场景:大模型实时生成场景组合…(失败回退预设姿态池)")
        picks, custom_keys, expanded = plan(
            custom_scene, custom_outfit, count, rng, history)
        log(f"自定义场景规划来源: {expanded}")
        new_keys += list(custom_keys)
        return list(picks), new_keys, expanded
    if mode == "painting":
        hp = painting_module or _load_module("heroine_painting")
        avoid = {k.split("|")[1] for k in history
                 if k.startswith("painting|") and "|" in k}
        picks, seen = [], set()
        while len(picks) < count:
            item = hp.pick_painting(rng, avoid_schools=avoid | seen)
            if item[0] not in seen:
                seen.add(item[0])
                picks.append(item)
                new_keys.append(f"painting|{item[0]}")
    else:
        hd = daily_module or _load_module("heroine_daily")
        if category and category not in hd.LIFE:
            raise ValueError(
                f"未知 category: {category!r},可用: {', '.join(hd.LIFE)}")
        presets = hd.load_presets() if source != "life" else []
        try:
            from scene_history import recent_categories
            avoid_cats = (recent_categories(history, 3)
                          if not category else set())
        except Exception:
            avoid_cats = set()
        picks, seen, used_cats = [], set(), set()
        tries = 0
        while len(picks) < count and tries < count * 80:
            tries += 1
            if presets and (source == "preset" or rng.random() < 0.35):
                item = hd.pick_preset(rng, presets)
                key = f"preset|{item[0]}|{item[1][:40]}"
                cat = item[0]
            else:
                cat, scene, outfit, key = hd.pick_with_key(
                    rng, category,
                    avoid_keys=set(history) | set(new_keys),
                    avoid_cats=((avoid_cats | used_cats)
                                if not category else set()))
                item = (cat, scene, outfit)
            if item in seen or key in history:
                continue
            if (not category and cat in used_cats
                    and len(used_cats) < len(hd.LIFE)):
                continue
            seen.add(item)
            used_cats.add(cat)
            picks.append(item)
            new_keys.append(key)
        if len(picks) < count:
            log(f"警告:场景池去重后只规划到 {len(picks)}/{count} 组,"
                "本批按实际组数生成。")
    if custom_outfit and not custom_scene:
        picks = [(cat, scene, custom_outfit) for cat, scene, _ in picks]
    return picks, new_keys, expanded


def _build_prompt_and_refs(resolver, profile, *, scene: str, outfit: str,
                           is_custom: bool, custom_scene: str,
                           source_img: Path | None, tpl: Path | None,
                           out_dir: Path, log) -> tuple[str, list[str]]:
    """组装单人 prompt 与参考图列表(恒为 0 或 1 张,单人 1 图约束)。

    优先级:原图 > 模板 > 人物脸参考;none 且无原图/模板时 0 张文生图。
    """
    outfit_text = outfit or "与场景搭配的服装"
    if is_custom:
        # 指定场景/服装最高优先级:prompt 首尾重复,只传 1 张脸参考图
        if any(w in outfit_text for w in ("性感", "紧身")):
            outfit_text += ",合体修身、优雅得体、美而不色情"
        priority = (f"最高优先级指定内容,必须原样呈现:"
                    f"场景是「{scene}」,服装是「{outfit_text}」。"
                    f"参考图只用于锁定她的脸,不要复制参考图的"
                    f"姿态、椅子、服装和背景。"
                    f"不要改成其他场景或服装,不要泳池泳装。")
        prompt = (SOLO + priority
                  + resolver.build_solo_prompt(
                      profile, scene=scene, outfit=outfit_text)
                  + priority + SOLO)
        if source_img is not None:
            return prompt, [face_crop_ref(source_img, out_dir, log)]
        if getattr(profile, "is_none", False):
            return prompt, []
        refs = resolver.select_refs(profile, scene=scene,
                                    outfit=outfit, count=1)
        return prompt, [face_crop_ref(refs[0], out_dir, log)]
    if source_img is not None:
        # 原图原地引用:只传原图 1 张,不再叠加人物/模板参考图(防克隆)
        if getattr(profile, "is_none", False):
            body = resolver.build_solo_prompt(
                profile, scene=scene, outfit=outfit_text)
        else:
            body = ("参考图中的同一位人物,保持其脸型五官,换成新场景服装。"
                    + resolver.build_solo_prompt(
                        profile, scene=scene, outfit=outfit_text))
        return SOLO + body + SOLO, [str(source_img)]
    if tpl is not None:
        # 单人只传 1 张图:模板图里已有人,再加脸参考会被拼成两个人。
        # heroine 模板本身就是女主,只传模板;其他人物只传 1 张脸参考,
        # 模板仅取姿态文字描述;none 不传图。
        if getattr(profile, "name", "") == "heroine":
            prompt = (SOLO + "参考图中的同一位女性,保持她的脸型五官"
                      "与姿态构图,换成新场景服装。"
                      + resolver.build_solo_prompt(
                          profile, scene=scene, outfit=outfit_text)
                      + SOLO)
            return prompt, [str(tpl)]
        if getattr(profile, "is_none", False):
            prompt = SOLO + resolver.build_solo_prompt(
                profile, scene=f"{tpl.stem}姿态,{scene}",
                outfit=outfit_text) + SOLO
            return prompt, []
        refs = resolver.select_refs(profile, scene=scene,
                                    outfit=outfit_text, count=1)
        prompt = SOLO + resolver.build_solo_prompt(
            profile, scene=f"{tpl.stem}姿态,{scene}",
            outfit=outfit_text) + SOLO
        return prompt, [str(x) for x in refs]
    prompt = SOLO + resolver.build_solo_prompt(
        profile, scene=scene, outfit=outfit_text) + SOLO
    if getattr(profile, "is_none", False):
        return prompt, []
    refs = resolver.select_refs(profile, scene=scene,
                                outfit=outfit_text, count=1)
    return prompt, [str(x) for x in refs]


def run_generation(resolver, *, character: str, mode: str, scene: str = "",
                   outfit: str = "", count: int = 4, strength: float = 0.6,
                   category: str = "", source: str = "mix",
                   template: str = "auto", seed: int = 0,
                   source_path: str = "", view: str = "",
                   outfit_group: str = "",
                   root: Path = ROOT, log=lambda _msg: None,
                   generator_factory=None, planner=None,
                   daily_module=None, painting_module=None,
                   history_io=None) -> list[str]:
    """同步生成 count 张,返回成功图片路径列表;有失败则抛 RuntimeError。

    与 PWA /api/heroine 同流程:规划(扩池/LLM/绘画)-> 历史去重落盘 ->
    逐张单人 1 图生成。generator_factory(out_dir) 需提供
    generate(prompt)/generate_from_image(prompt, [1图], strength=)。
    单张失败不中断其余张,最后汇总报错(已成功路径在日志中可见)。
    """
    if not (COUNT_MIN <= count <= COUNT_MAX):
        raise ValueError(f"数量须在 {COUNT_MIN}-{COUNT_MAX} 张,当前: {count}")
    if mode not in MODE_NAMES:
        raise ValueError(f"未知 mode: {mode!r},可用: {', '.join(MODE_NAMES)}")
    if source not in dict(SOURCES):
        raise ValueError(f"未知来源 source: {source!r},可用: mix/life/preset")
    profile = _resolve_profile(resolver, character, root)
    character = getattr(profile, "name", character)
    source_img, out_dir, origin = resolve_output(
        resolver, character, mode, source_path, root=root)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 指定场景 = 场景 + 视角(PWA 同拼法);指定服装优先于服装组
    custom_scene = ",".join(
        x for x in ((scene or "").strip(), (view or "").strip()) if x)
    custom_outfit = (outfit or "").strip()
    if not custom_outfit and outfit_group:
        if outfit_group not in OUTFIT_GROUPS:
            raise ValueError(f"未知服装组: {outfit_group!r},"
                             f"可用: {', '.join(k for k in OUTFIT_GROUPS if k)}")
        custom_outfit = OUTFIT_GROUPS[outfit_group]
    is_custom = bool(custom_scene or custom_outfit)
    eff_strength = clamp_strength(strength)
    if eff_strength != float(strength):
        log(f"strength {strength} 超出滑杆范围,钳制为 {eff_strength}")
    if is_custom:
        capped = custom_strength(eff_strength, bool(custom_scene))
        if capped != eff_strength:
            log(f"自定义指定:strength {eff_strength} -> {capped}"
                f"(上限 {'0.45' if custom_scene else '0.5'},防参考图锁死画面)")
        eff_strength = capped

    seed = int(seed or 0) or (time.time_ns() % 2_000_000_000)
    rng = random.Random(seed)
    log(f"人物={character} mode={mode} 数量={count} seed={seed} "
        f"strength={eff_strength}")
    log(f"输出目录: {out_dir}({origin})")
    if source_img is not None:
        log(f"原图原地引用(不复制不移动,只传 1 张): {source_img}")
        if origin == "source_polluted_generic":
            log("原图在历史污染目录 output/input|images,生成图改落 "
                "output/generic,原图不动。")
    if getattr(profile, "is_none", False) and source_img is None:
        log("none: 不锁人物,0 张参考图,文生图通用人物。")
    if getattr(profile, "status", "") == "template":
        log("提示: 该人物为模板(status=template),参考图较少,锁脸效果有限。")
    if custom_scene:
        log(f"指定场景: {custom_scene}")
    if custom_outfit:
        log(f"指定服装: {custom_outfit}")

    # 历史去重:与 PWA 同位置 <mode 上级>/.scene_history.json;
    # 有原图时输出在原目录,历史仍记人物/mode 目录,避免污染原目录。
    hist_base = _resolver_output_dir(resolver, profile, mode, root)
    history_path = hist_base.parent / ".scene_history.json"
    if history_io is None:
        sh = _load_module("scene_history")
        history_io = (sh.load_history, sh.save_history)
    load_history, save_history = history_io
    history = list(load_history(history_path))

    picks, new_keys, _expanded = plan_picks(
        mode=mode, count=count, rng=rng, history=history,
        custom_scene=custom_scene, custom_outfit=custom_outfit,
        category=category, source=source, root=root, log=log,
        planner=planner, daily_module=daily_module,
        painting_module=painting_module)
    if not picks:
        raise RuntimeError("场景规划结果为空,无法生成(检查场景池/历史去重)。")

    # 模板:自定义或有原图时禁用(模板场景/服装会覆盖指定内容/原图);
    # 仅 daily/pose 非自定义时启用,与 PWA 一致。
    tpl_queue: list[Path] = []
    if template and mode in ("daily", "pose") and not is_custom \
            and source_img is None:
        tpl_queue = _template_pool(root, mode, template, rng, history)
        if tpl_queue:
            new_keys += [f"pose|{tpl_queue[i % len(tpl_queue)].name}"
                         for i in range(len(picks))]
    elif template and (is_custom or source_img is not None):
        log("自定义指定/原图模式:禁用模板图,只传 1 张参考图。")
    if mode == "pose" and source_img is None and not tpl_queue:
        raise RuntimeError(
            "mode=pose 需要模板姿态图:assets/templates/style 为空、"
            "模板选了「不用模板」,或自定义指定禁用了模板。"
            "请选自动随机模板,或改用 daily/portrait。")
    if new_keys:
        # 重复 key 移到末尾刷新新近度(与 PWA 一致)
        fresh = set(new_keys)
        save_history(history_path,
                     [k for k in history if k not in fresh] + new_keys)

    if generator_factory is None:
        def generator_factory(out):  # noqa: F811 - 默认工厂
            from skills.image_generator.skill import ImageGenerator
            return ImageGenerator({"output_dir": str(out)})
    gen = generator_factory(out_dir)
    for method in ("generate", "generate_from_image"):
        if not callable(getattr(gen, method, None)):
            raise RuntimeError(
                f"生成器缺少 {method}(),无法按单人 1 图流程生成。")

    saved: list[str] = []
    errors: list[str] = []
    for i, (cat, pick_scene, pick_outfit) in enumerate(picks, 1):
        tpl = tpl_queue[(i - 1) % len(tpl_queue)] if tpl_queue else None
        log(f"[{i}/{len(picks)}] 生成中… [{cat}] 场景: {pick_scene} "
            f"服装: {pick_outfit or '与场景搭配的服装'}"
            + (f" 模板: {tpl.name}" if tpl else ""))
        try:
            prompt, images_in = _build_prompt_and_refs(
                resolver, profile, scene=pick_scene, outfit=pick_outfit,
                is_custom=is_custom, custom_scene=custom_scene,
                source_img=source_img, tpl=tpl, out_dir=out_dir, log=log)
            assert len(images_in) <= 1, f"单人约束被破坏:参考图 {len(images_in)} 张"
            if images_in:
                result = gen.generate_from_image(
                    prompt, images_in, strength=eff_strength)
            else:
                result = gen.generate(prompt)
        except Exception as exc:
            errors.append(f"第 {i} 张异常: {type(exc).__name__}: {exc}")
            log(f"[{i}/{len(picks)}] 失败: {errors[-1]}")
            continue
        if not isinstance(result, dict) or result.get("status") != "success":
            detail = (result.get("error") if isinstance(result, dict)
                      else repr(result)) or "未知错误"
            errors.append(f"第 {i} 张失败: {detail}")
            log(f"[{i}/{len(picks)}] 失败: {detail}")
            continue
        path = (result.get("result") or {}).get("image_path") or ""
        if not path:
            errors.append(f"第 {i} 张返回成功但无 image_path: {result!r}")
            log(f"[{i}/{len(picks)}] 失败: {errors[-1]}")
            continue
        saved.append(str(path))
        log(f"[{i}/{len(picks)}] 已保存: {path}")
    if errors:
        raise RuntimeError(
            f"{len(errors)}/{len(picks)} 张生成失败"
            f"(成功 {len(saved)} 张):\n" + "\n".join(errors))
    return saved


# ---------------------------------------------------------------------------
# Qt 层: PySide6 未装时不定义 GUI 类,main() 明确提示 pip install 并退出
# ---------------------------------------------------------------------------

try:
    from PySide6.QtCore import Qt, QThread, QUrl, Signal
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
        QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
        QPlainTextEdit, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
    )
    QT_IMPORT_ERROR: Exception | None = None
except Exception as _exc:  # ModuleNotFoundError 或 Qt 运行库缺失
    QT_IMPORT_ERROR = _exc


if QT_IMPORT_ERROR is None:

    class GenerateWorker(QThread):
        """后台生成线程: 不卡界面;日志/结果经信号回主线程。"""
        log_message = Signal(str)
        succeeded = Signal(list)
        failed = Signal(str)

        def __init__(self, resolver, params: dict, parent=None):
            super().__init__(parent)
            self._resolver = resolver
            self._params = params

        def run(self) -> None:
            try:
                saved = run_generation(
                    self._resolver, log=self.log_message.emit,
                    **self._params)
            except Exception as exc:
                self.log_message.emit(traceback.format_exc())
                self.failed.emit(str(exc))
            else:
                self.succeeded.emit(saved)

    class MainWindow(QMainWindow):
        def __init__(self, resolver):
            super().__init__()
            self._resolver = resolver
            self._worker: GenerateWorker | None = None
            self.setWindowTitle("ArtForge 人物锁脸出图")
            self.resize(820, 760)
            self._build_ui()
            self._reload_characters()
            self._on_mode_changed()  # 同步 strength 默认值与输出预览

        # ---- 界面 ----
        def _build_ui(self) -> None:
            central = QWidget(self)
            layout = QVBoxLayout(central)
            form = QFormLayout()

            char_row = QHBoxLayout()
            self.character_combo = QComboBox()
            self.character_combo.currentIndexChanged.connect(
                self._update_preview)
            self.refresh_button = QPushButton("刷新人物")
            self.refresh_button.clicked.connect(self._reload_characters)
            char_row.addWidget(self.character_combo, 1)
            char_row.addWidget(self.refresh_button)
            form.addRow("人物:", char_row)

            self.mode_combo = QComboBox()
            for name, label in MODES:
                self.mode_combo.addItem(label, name)
            self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
            form.addRow("模式 mode:", self.mode_combo)

            cat_row = QHBoxLayout()
            self.category_combo = QComboBox()
            self.category_combo.addItem("随机", "")
            for cat in life_categories():
                self.category_combo.addItem(cat, cat)
            self.source_combo = QComboBox()
            for value, label in SOURCES:
                self.source_combo.addItem(label, value)
            self.template_combo = QComboBox()
            for value, label in TEMPLATES:
                self.template_combo.addItem(label, value)
            cat_row.addWidget(QLabel("类别:"))
            cat_row.addWidget(self.category_combo, 1)
            cat_row.addWidget(QLabel("来源:"))
            cat_row.addWidget(self.source_combo, 1)
            cat_row.addWidget(QLabel("模板:"))
            cat_row.addWidget(self.template_combo, 1)
            form.addRow("场景池:", cat_row)

            self.scene_edit = QLineEdit()
            self.scene_edit.setPlaceholderText(
                "留空走扩池随机+历史去重;填写则指定场景(LLM 实时规划),如: 室内瑜伽")
            form.addRow("指定场景:", self.scene_edit)

            outfit_row = QHBoxLayout()
            self.outfit_edit = QLineEdit()
            self.outfit_edit.setPlaceholderText(
                "留空按场景搭配;填写则指定服装(最高优先级),如: 酒红针织连衣裙")
            self.outfit_group_combo = QComboBox()
            for value in OUTFIT_GROUPS:
                self.outfit_group_combo.addItem(
                    value or "服装组:随机", value)
            self.view_combo = QComboBox()
            for view in VIEWS:
                self.view_combo.addItem(view or "视角:随机", view)
            outfit_row.addWidget(self.outfit_edit, 2)
            outfit_row.addWidget(self.outfit_group_combo, 1)
            outfit_row.addWidget(self.view_combo, 1)
            form.addRow("指定服装:", outfit_row)

            src_row = QHBoxLayout()
            self.source_edit = QLineEdit()
            self.source_edit.setPlaceholderText(
                "可选:原图绝对路径,原地引用只传 1 张,生成图回原图目录")
            self.source_edit.textChanged.connect(self._update_preview)
            self.browse_button = QPushButton("浏览原图…")
            self.browse_button.clicked.connect(self._browse_source)
            self.clear_source_button = QPushButton("清除")
            self.clear_source_button.clicked.connect(
                lambda: self.source_edit.clear())
            src_row.addWidget(self.source_edit, 1)
            src_row.addWidget(self.browse_button)
            src_row.addWidget(self.clear_source_button)
            form.addRow("原图:", src_row)

            num_row = QHBoxLayout()
            self.count_spin = QSpinBox()
            self.count_spin.setRange(COUNT_MIN, COUNT_MAX)
            self.count_spin.setValue(4)
            self.count_spin.setSuffix(" 张")
            self.seed_spin = QSpinBox()
            self.seed_spin.setRange(0, 2_000_000_000)
            self.seed_spin.setValue(0)
            self.seed_spin.setToolTip("0=每次随机(避开近期历史);指定数值可复现")
            num_row.addWidget(QLabel("数量:"))
            num_row.addWidget(self.count_spin)
            num_row.addWidget(QLabel("seed(0随机):"))
            num_row.addWidget(self.seed_spin)
            num_row.addStretch(1)
            form.addRow("", num_row)

            # 参考强度滑杆 0.10-0.90 步进 0.05,与数值框双向同步
            str_row = QHBoxLayout()
            self.strength_slider = QSlider(Qt.Orientation.Horizontal)
            self.strength_slider.setRange(
                int(STRENGTH_MIN * 100), int(STRENGTH_MAX * 100))
            self.strength_slider.setSingleStep(int(STRENGTH_STEP * 100))
            self.strength_slider.setPageStep(int(STRENGTH_STEP * 100))
            self.strength_slider.setTickInterval(10)
            self.strength_slider.setTickPosition(
                QSlider.TickPosition.TicksBelow)
            self.strength_spin = QDoubleSpinBox()
            self.strength_spin.setRange(STRENGTH_MIN, STRENGTH_MAX)
            self.strength_spin.setSingleStep(STRENGTH_STEP)
            self.strength_spin.setDecimals(2)
            self.strength_spin.setValue(0.6)
            self.strength_slider.setValue(60)
            self.strength_slider.valueChanged.connect(
                self._on_strength_slider)
            self.strength_spin.valueChanged.connect(
                lambda v: self.strength_slider.setValue(round(v * 100)))
            str_row.addWidget(QLabel("参考强度(越低越像):"))
            str_row.addWidget(self.strength_slider, 1)
            str_row.addWidget(self.strength_spin)
            form.addRow("", str_row)
            layout.addLayout(form)

            hint = QLabel(
                "规则:每张只传 1 张参考图(单人);指定场景走 LLM 实时规划"
                "(失败回退预设姿态池),strength 上限 0.45/只指定服装 0.5;"
                "有原图生成回原图目录(output/input|images 除外,改落 generic)。")
            hint.setWordWrap(True)
            layout.addWidget(hint)

            out_row = QHBoxLayout()
            self.output_label = QLabel("输出目录: —")
            self.output_label.setWordWrap(True)
            self.output_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            self.open_dir_button = QPushButton("打开输出目录")
            self.open_dir_button.clicked.connect(self._open_output_dir)
            out_row.addWidget(self.output_label, 1)
            out_row.addWidget(self.open_dir_button)
            layout.addLayout(out_row)

            self.generate_button = QPushButton("生成")
            self.generate_button.setMinimumHeight(40)
            self.generate_button.clicked.connect(self._start_generation)
            layout.addWidget(self.generate_button)

            layout.addWidget(QLabel("日志:"))
            self.log_view = QPlainTextEdit()
            self.log_view.setReadOnly(True)
            layout.addWidget(self.log_view, 1)
            self.setCentralWidget(central)
            self.statusBar().showMessage("就绪")

        # ---- 数据与预览 ----
        def _reload_characters(self) -> None:
            current = self._current_character()
            try:
                choices = character_choices(self._resolver)
            except Exception as exc:
                self._show_error("读取人物列表失败", exc)
                return
            self.character_combo.blockSignals(True)
            self.character_combo.clear()
            for choice in choices:
                self.character_combo.addItem(choice.display, choice.name)
                idx = self.character_combo.count() - 1
                tip = choice.error or f"status={choice.status}"
                self.character_combo.setItemData(
                    idx, tip, Qt.ItemDataRole.ToolTipRole)
            target = current or "heroine"
            pos = self.character_combo.findData(target)
            self.character_combo.setCurrentIndex(pos if pos >= 0 else 0)
            self.character_combo.blockSignals(False)
            self._log("人物列表已加载: "
                      + ", ".join(c.name for c in choices))
            self._update_preview()

        def _current_character(self) -> str:
            data = self.character_combo.currentData()
            return str(data) if data else ""

        def _current_mode(self) -> str:
            return str(self.mode_combo.currentData() or "daily")

        def _on_strength_slider(self, value: int) -> None:
            # 滑杆吸附到 0.05 步进(与 PWA range step=0.05 一致)
            snapped = round(value / 5) * 5
            if snapped != value:
                self.strength_slider.setValue(snapped)
                return
            self.strength_spin.setValue(snapped / 100.0)

        def _on_mode_changed(self) -> None:
            self.strength_spin.setValue(
                _MODE_STRENGTH.get(self._current_mode(), 0.6))
            self._update_preview()

        def _update_preview(self) -> None:
            character, mode = self._current_character(), self._current_mode()
            if not character:
                self.output_label.setText("输出目录: —(无可用人物)")
                return
            try:
                _src, out, origin = resolve_output(
                    self._resolver, character, mode,
                    self.source_edit.text())
            except Exception as exc:
                self.output_label.setText(
                    f"输出目录: 解析失败 — {type(exc).__name__}: {exc}")
                return
            note = {"source": "(原图目录)", "character": "",
                    "source_polluted_generic":
                    "(原图在 input/images,改落 generic)"}[origin]
            self.output_label.setText(f"输出目录: {out} {note}")

        # ---- 动作 ----
        def _browse_source(self) -> None:
            path, _ = QFileDialog.getOpenFileName(
                self, "选择原图(原地引用,不复制)",
                str(ROOT / "output") if (ROOT / "output").is_dir() else str(ROOT),
                "图片 (*.png *.jpg *.jpeg *.webp *.gif *.bmp)")
            if path:
                self.source_edit.setText(path)

        def _open_output_dir(self) -> None:
            try:
                out = preview_output_dir(
                    self._resolver, self._current_character(),
                    self._current_mode(), self.source_edit.text())
                out.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                self._show_error("打开输出目录失败", exc)
                return
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(out))):
                self._show_error(
                    "打开输出目录失败",
                    RuntimeError(f"系统未能打开目录:\n{out}"))
                return
            self._log(f"已打开输出目录: {out}")

        def _busy_widgets(self):
            return (self.generate_button, self.refresh_button,
                    self.browse_button, self.clear_source_button,
                    self.character_combo, self.mode_combo,
                    self.category_combo, self.source_combo,
                    self.template_combo, self.scene_edit, self.outfit_edit,
                    self.outfit_group_combo, self.view_combo,
                    self.source_edit, self.count_spin, self.seed_spin,
                    self.strength_spin, self.strength_slider)

        def _set_busy(self, busy: bool) -> None:
            for widget in self._busy_widgets():
                widget.setEnabled(not busy)
            self.generate_button.setText("生成中…" if busy else "生成")
            self.statusBar().showMessage("生成中…" if busy else "就绪")

        def _start_generation(self) -> None:
            if self._worker is not None and self._worker.isRunning():
                return
            character = self._current_character()
            if not character:
                self._show_error("无法生成",
                                 RuntimeError("人物列表为空,请检查 "
                                              "assets\\characters。"))
                return
            params = dict(
                character=character,
                mode=self._current_mode(),
                scene=self.scene_edit.text(),
                outfit=self.outfit_edit.text(),
                count=self.count_spin.value(),
                strength=self.strength_spin.value(),
                category=str(self.category_combo.currentData() or ""),
                source=str(self.source_combo.currentData() or "mix"),
                template=str(self.template_combo.currentData()
                             if self.template_combo.currentData() is not None
                             else "auto"),
                seed=self.seed_spin.value(),
                source_path=self.source_edit.text(),
                view=str(self.view_combo.currentData() or ""),
                outfit_group=str(
                    self.outfit_group_combo.currentData() or ""),
            )
            self._set_busy(True)
            self._log("开始生成…")
            worker = GenerateWorker(self._resolver, params, parent=self)
            worker.log_message.connect(self._log)
            worker.succeeded.connect(self._on_succeeded)
            worker.failed.connect(self._on_failed)
            worker.finished.connect(lambda: self._set_busy(False))
            self._worker = worker
            worker.start()

        def _on_succeeded(self, saved: list) -> None:
            self._log(f"生成完成,共 {len(saved)} 张。")
            self.statusBar().showMessage(f"生成完成:{len(saved)} 张")
            self._update_preview()

        def _on_failed(self, message: str) -> None:
            self._log(f"生成失败: {message}")
            self.statusBar().showMessage("生成失败,详见日志")
            QMessageBox.critical(self, "生成失败", message)

        # ---- 工具 ----
        def _log(self, message: str) -> None:
            stamp = datetime.now().strftime("%H:%M:%S")
            self.log_view.appendPlainText(f"[{stamp}] {message}")

        def _show_error(self, title: str, exc: Exception) -> None:
            message = f"{type(exc).__name__}: {exc}"
            self._log(f"{title}: {message}")
            QMessageBox.critical(self, title, message)

        def closeEvent(self, event) -> None:
            if self._worker is not None and self._worker.isRunning():
                QMessageBox.warning(
                    self, "正在生成",
                    "生成尚未完成,请等本批结束后再关闭窗口。")
                event.ignore()
                return
            event.accept()

else:
    GenerateWorker = None  # type: ignore[assignment]
    MainWindow = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 启动: 依赖缺失明确提示并退出,不静默失败
# ---------------------------------------------------------------------------

def _fatal(message: str) -> int:
    """打印致命错误并退出;pythonw 无控制台时再弹 Windows 消息框。"""
    print(message, file=sys.stderr)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
                None, message, "ArtForge GUI 启动失败", 0x10)
        except Exception:
            pass  # 控制台已打印,弹窗失败不掩盖原错误
    return 2


def main(argv: list[str] | None = None) -> int:
    if QT_IMPORT_ERROR is not None:
        return _fatal(
            "未安装 PySide6,无法启动原生 GUI。\n"
            f"导入错误: {type(QT_IMPORT_ERROR).__name__}: {QT_IMPORT_ERROR}\n\n"
            "请在项目根目录执行安装后重试:\n"
            "    pip install -r requirements-gui.txt\n"
            "    python gui_pyside6.py")
    try:
        resolver = load_resolver()
    except ResolverImportError as exc:
        return _fatal(str(exc))
    app = QApplication(argv if argv is not None else sys.argv)
    window = MainWindow(resolver)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
