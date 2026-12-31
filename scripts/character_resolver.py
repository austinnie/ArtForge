#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一人物解析层: 一人一目录 assets/characters/<name>/。

    --character heroine      默认女主(统一目录优先,旧 assets/portrait fallback)
    --character linxiaoman   assets/characters/linxiaoman/profile.json
    --character sato_misaki  数字员工模板(status=template,同样可切换)
    --character none         不锁人物,0 张参考图,文生图通用人物/场景

统一目录: profile.json + references/ + input/(可选) + dataset/(可选)。
旧 assets/character_templates、assets/portrait* 仅作 fallback 兼容。

单人默认只传 1 张参考图;双人各 1 张。一次传多张同一人物参考图时,
Agnes 容易把它们理解成多人,生成克隆人物。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date as _date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHARACTERS_DIR = ROOT / "assets" / "characters"
HEROINE_CONFIG = ROOT / "assets" / "portrait" / "portrait.json"
MALE_DIR = ROOT / "assets" / "portrait_male"

SOLO_CONSTRAINT = (
    "exactly one person, solo portrait, only one person in the frame, "
    "no clones, no twins, no duplicate person, no second person, "
    "no group photo, no collage, no split screen. "
    "画面中只能有一个人，单人肖像，禁止克隆、双胞胎、重复人物、合影和拼图。"
)
DUO_CONSTRAINT = (
    "exactly two people, two distinct people, no clones, no twins, "
    "no duplicate person, no third person, no group photo, no collage, "
    "no split screen. 画面中恰好只有两个人，各一人，禁止克隆、"
    "双胞胎、重复人物、第三人和拼图。"
)
NONE_CONSTRAINT = (
    "exactly one generic adult person, solo portrait, no specific identity, "
    "no clones, no twins, no duplicate person, no second person, "
    "no group photo, no collage, no split screen. "
    "画面中只能有一位通用成年人物，不锁定任何具体人物身份，禁止克隆和重复人物。"
)

_ALIASES = {"female": "heroine", "hero": "male", "man": "male"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
# heroine 旧资产: angle -> 最匹配的单张参考图键名
_HEROINE_ANGLE_REF = {
    "bench": "angle_bench_turn", "side": "angle_bench_turn",
    "turn": "angle_bench_turn", "office": "angle_office",
    "kimono": "face_kimono", "yoga": "face_yoga",
}
# 通用选图关键词: pose/scene/outfit 文本命中 caption/文件名时加分
_MATCH_WORDS = [
    "正面", "侧身", "转头", "回头", "侧脸", "全身", "半身", "坐姿", "站立",
    "咖啡馆", "图书馆", "海边", "办公室", "落地窗", "长椅", "书架",
    "针织", "风衣", "衬衫", "长裙", "连衣裙", "和服", "汉服", "瑜伽",
    "front", "side", "turn", "office", "bench", "kimono", "yoga",
]


@dataclass
class CharacterProfile:
    name: str
    display_name: str = ""
    trigger: str = ""
    identity: str = ""
    body: str = ""
    negative: str = ""
    default_outfit: str = "日常合体服装"
    default_scene: str = "自然光日常场景"
    default_view: str = "单人照片，近距离陪伴视角，转头看向镜头"
    glasses: str = "as_reference"  # never / always / as_reference
    references: list[Path] = field(default_factory=list)
    reference_labels: dict[str, str] = field(default_factory=dict)
    source: str = ""
    status: str = "ready"  # template / ready / none
    is_none: bool = False
    gender_zh: str = ""  # 女性 / 男性 / ""(不预设)
    origin: str = "real"  # submit37: real=真人来源 / fictional=虚构;未知默认 real

    @property
    def real_person(self) -> bool:
        return self.origin != "fictional"

    @property
    def chain_label(self) -> str:
        return (f"{self.name}={self.origin}/"
                f"{'真人链路' if self.real_person else '虚构链路'}")

    @property
    def label(self) -> str:
        return self.display_name or self.name


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _first(cfg: dict, *keys: str, default: str = "") -> str:
    for key in keys:
        value = cfg.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _config_path(pkg: Path) -> Path | None:
    """统一目录配置: profile.json 优先,character.json 兼容。"""
    for name in ("profile.json", "character.json"):
        if (pkg / name).exists():
            return pkg / name
    return None


def _origin_of(cfg: dict) -> str:
    """profile.json origin 标记;无标记/非法值默认 real(fail-closed)。"""
    for field in ("origin", "source_type", "source"):
        val = str(cfg.get(field) or "").strip().lower()
        if val in ("real", "fictional"):
            return val
    return "real"


def _status_of(cfg: dict, pkg: Path) -> str:
    raw = str(cfg.get("status") or "").strip().lower()
    if raw in ("template", "template_only"):
        return "template"
    if raw == "ready":
        return "ready"
    # 无 status: 有 dataset 视为 ready,否则 template
    return "ready" if (pkg / "dataset").is_dir() else "template"


def available_characters(root: Path = ROOT) -> list[str]:
    """可用人物: heroine + male + assets/characters 下人物 + none。

    旧 assets/character_templates 未迁移时也列出(fallback)。"""
    names: list[str] = []
    chars = root / "assets" / "characters"
    found: list[str] = []
    if chars.is_dir():
        for child in sorted(chars.iterdir()):
            if child.is_dir() and _config_path(child):
                found.append(child.name)
    templates = root / "assets" / "character_templates"
    if templates.is_dir():
        for child in sorted(templates.iterdir()):
            if child.is_dir() and (child / "profile.json").exists() \
                    and child.name not in found:
                found.append(child.name)
    for preferred in ("heroine", "male"):
        if preferred in found or (root / "assets" /
                ("portrait" if preferred == "heroine" else "portrait_male")).is_dir():
            names.append(preferred)
    names += [n for n in found if n not in names]
    names.append("none")
    return names


def format_character_list(root: Path = ROOT) -> str:
    lines = ["可用人物 (--character):"]
    for name in available_characters(root):
        if name == "none":
            lines.append(f"  {name:<16} [none] 不锁人物, 0 张参考图")
            continue
        try:
            profile = resolve_character(name, root=root)
            desc = profile.label
            if profile.status == "template":
                desc += " (模板,参考图少,扩到15-20张后 prepare 转 ready)"
            lines.append(f"  {name:<16} [{profile.status}/{profile.origin}] {desc}")
        except Exception as e:
            lines.append(f"  {name:<16} [?] {e}")
    return "\n".join(lines)


# 输出目录统一规则(所有人物含 heroine,不再有历史特例):
#   人物包: output/characters/<name>/<mode>/<YYYYMMDD>/
#   none:   output/generic/<mode>/<YYYYMMDD>/
#   mode: daily / painting / pose / portrait / manga
# 历史输出(output/heroine*、output/manga/<日期>)不移动,只作历史查找。
OUTPUT_MODES = ("daily", "painting", "pose", "portrait", "manga")


def output_dir(profile: "CharacterProfile", mode: str,
               day: str | None = None, root: Path = ROOT) -> Path:
    """按统一规则返回某人物某 mode 的输出目录(不创建)。"""
    if mode not in OUTPUT_MODES:
        raise ValueError(f"未知输出 mode: {mode!r},可用: {', '.join(OUTPUT_MODES)}")
    day = day or f"{_date.today():%Y%m%d}"
    if profile.is_none:
        return root / "output" / "generic" / mode / day
    return root / "output" / "characters" / profile.name / mode / day


def _manga_base(profile: "CharacterProfile", root: Path) -> Path:
    if profile.is_none:
        return root / "output" / "generic" / "manga"
    return root / "output" / "characters" / profile.name / "manga"


def manga_state_file(profile: "CharacterProfile", root: Path = ROOT) -> Path:
    """漫画续写状态(新位置,写入只写这里):每人物各自独立,避免串话。

    heroine: output/characters/heroine/manga/story_state.json
    读取时新位置优先,旧 output/manga/story_state.json 兼容一次
    (见 manga_state_candidates)。"""
    return _manga_base(profile, root) / "story_state.json"


def manga_state_candidates(profile: "CharacterProfile",
                           root: Path = ROOT) -> list[Path]:
    """读取候选:新位置优先;heroine 旧位置兼容一次(仅读取,不回写)。"""
    candidates = [manga_state_file(profile, root=root)]
    if profile.name == "heroine":
        legacy = root / "output" / "manga" / "story_state.json"
        if legacy not in candidates:
            candidates.append(legacy)
    return candidates


def manga_log_file(profile: "CharacterProfile", root: Path = ROOT) -> Path:
    """漫画运行日志(新生成写新目录):<manga目录>/daily.log。"""
    return _manga_base(profile, root) / "daily.log"


def _unknown(name: str, root: Path) -> ValueError:
    return ValueError(
        f"未知人物: {name!r}。可用人物: {', '.join(available_characters(root))}")


def _heroine_profile(root: Path) -> CharacterProfile:
    cfg_path = root / "assets" / "portrait" / "portrait.json"
    cfg = _read_json(cfg_path)
    refs_cfg = cfg.get("references") or {}
    labels: dict[str, str] = {}
    refs: list[Path] = []
    if isinstance(refs_cfg, dict):
        for key, rel in refs_cfg.items():
            path = root / rel
            refs.append(path)
            labels[str(path)] = key
    elif isinstance(refs_cfg, list):
        refs = [root / rel for rel in refs_cfg]
    return CharacterProfile(
        name="heroine", display_name="女主", trigger="heroine",
        identity=_first(cfg, "identity_zh", "identity"),
        body=_first(cfg, "body_zh", "body"),
        negative=_first(cfg, "negative_zh", "negative"),
        default_outfit=_first(cfg, "default_outfit_zh", "default_outfit",
                              default="日常合体服装"),
        default_scene=_first(cfg, "default_scene_zh", "default_scene",
                             default="自然光日常场景"),
        default_view=_first(cfg, "default_view_zh", "default_view",
                            default="单人照片，近距离陪伴视角，转头看向镜头"),
        glasses=_first(cfg, "glasses", default="never"),
        references=refs, reference_labels=labels,
        source=str(cfg_path), gender_zh="女性", origin="real",
    )


def _male_profile(root: Path) -> CharacterProfile:
    male_dir = root / "assets" / "portrait_male"
    preferred = ["view_back.png", "view_front.png", "view_side.png"]
    refs = [male_dir / name for name in preferred if (male_dir / name).exists()]
    if not refs and male_dir.is_dir():
        refs = sorted(p for p in male_dir.iterdir()
                      if p.suffix.lower() in _IMAGE_EXTS)
    labels = {str(p): p.stem for p in refs}
    return CharacterProfile(
        name="male", display_name="男主", trigger="male",
        identity="严格保留参考图中同一个男人的真实样貌，不要美化、不要改变脸型",
        body="身材匀称，姿态自然",
        negative="不要改变脸型、不要美化过度",
        default_outfit="休闲衬衫配长裤",
        glasses="always", references=refs, reference_labels=labels,
        source=str(male_dir), gender_zh="男性", origin="real",
    )


def _package_profile(name: str, root: Path,
                     pkg: Path | None = None) -> CharacterProfile:
    pkg = pkg or (root / "assets" / "characters" / name)
    cfg_path = _config_path(pkg)
    if cfg_path is None:
        raise _unknown(name, root)
    cfg = _read_json(cfg_path)
    # 模板 profile 与正式 character 字段合并读取
    refs: list[Path] = []
    labels: dict[str, str] = {}
    refs_cfg = cfg.get("references") or []
    if isinstance(refs_cfg, dict):
        items = [(str(k), str(v)) for k, v in refs_cfg.items()]
    elif isinstance(refs_cfg, list):
        items = [("", str(v)) for v in refs_cfg]
    else:
        items = []
    if not items and cfg.get("reference"):
        items = [("", str(cfg["reference"]))]
    for label, rel in items:
        path = Path(rel)
        if not path.is_absolute():
            candidates = [pkg / path, pkg / "references" / path.name,
                          root / path]
            path = next((c for c in candidates if c.exists()), candidates[0])
        refs.append(path)
        labels[str(path)] = label or path.stem
    if not refs:
        ref_dir = pkg / "references"
        if ref_dir.is_dir():
            refs = sorted(p for p in ref_dir.iterdir()
                          if p.suffix.lower() in _IMAGE_EXTS)
    report = pkg / "quality_report.json"
    if report.exists():
        try:
            for item in _read_json(report).get("kept") or []:
                stem = item.get("as") or ""
                caption = item.get("caption") or ""
                for path in refs:
                    if path.stem == stem and caption:
                        labels[str(path)] = caption
        except Exception:
            pass
    # 模板 scenes 与 references 同序,用作选图标签
    scenes = cfg.get("scenes") or []
    if isinstance(scenes, list):
        for path, scene in zip(refs, scenes):
            if isinstance(scene, str) and scene.strip():
                labels[str(path)] = f"{labels.get(str(path), path.stem)} {scene}"
    for path in refs:
        labels.setdefault(str(path), path.stem)
    display = _first(cfg, "display_name", "display_name_zh")
    if not display:
        # 模板 profile: name 是中文名,id 是目录名
        display = cfg.get("name") if cfg.get("id") else name
    appearance = _first(cfg, "appearance")
    identity = _first(cfg, "identity_zh", "identity")
    if not identity:
        identity = ("严格保留参考图中同一个人的真实样貌，不要美化、不要改变脸型"
                    + (f"；{appearance}" if appearance else ""))
    gender = _first(cfg, "gender_zh", "gender")
    if not gender and ("女性" in appearance or name in
                       ("heroine", "linxiaoman")):
        gender = "女性"
    if not gender and name == "male":
        gender = "男性"
    return CharacterProfile(
        name=name,
        display_name=display or name,
        trigger=_first(cfg, "trigger", default=name),
        identity=identity,
        body=_first(cfg, "body_zh", "body", "personality"),
        negative=_first(cfg, "negative_zh", "negative",
                        default="不要改变脸型、不要美化过度"),
        default_outfit=_first(cfg, "default_outfit_zh", "default_outfit",
                              "outfit", default="日常合体服装"),
        default_scene=_first(cfg, "default_scene_zh", "default_scene",
                             "scene", default="自然光日常场景"),
        default_view=_first(cfg, "default_view_zh", "default_view",
                            default="单人照片，近距离陪伴视角，转头看向镜头"),
        glasses=_first(cfg, "glasses", default="as_reference"),
        references=refs, reference_labels=labels,
        source=str(cfg_path), status=_status_of(cfg, pkg),
        gender_zh=gender, origin=_origin_of(cfg),
    )


def resolve_character(name: str | None = "heroine",
                      root: Path = ROOT) -> CharacterProfile:
    """解析人物名。None/空 = 默认 heroine;'none' = 不锁人物。

    统一目录 assets/characters/<name>/profile.json 优先;
    heroine/male/模板旧目录作 fallback。"""
    key = (name or "heroine").strip()
    key = _ALIASES.get(key.lower(), key)
    if key.lower() == "none":
        return CharacterProfile(
            name="none", display_name="通用人物", is_none=True,
            status="none",
            default_outfit="日常合体服装", default_scene="自然光日常场景",
            source="none", origin="fictional")
    pkg = root / "assets" / "characters" / key
    if _config_path(pkg):
        return _package_profile(key, root, pkg)
    if key == "heroine":
        return _heroine_profile(root)
    if key == "male":
        return _male_profile(root)
    legacy = root / "assets" / "character_templates" / key
    if (legacy / "profile.json").exists():
        return _package_profile(key, root, legacy)
    raise _unknown(name or "", root)


def resolve_character2(value: str | None,
                       root: Path = ROOT) -> CharacterProfile | None:
    """漫画第二人物: none -> None; 人物名 -> 人物包; 图片路径 -> 该图锁脸。

    兼容旧计划任务: --character2 assets/portrait_male/view_back.png
    """
    raw = (value or "").strip()
    if not raw or raw.lower() == "none":
        return None
    path = Path(raw)
    candidate = path if path.is_absolute() else root / path
    if path.suffix.lower() in _IMAGE_EXTS or "/" in raw or "\\" in raw:
        if not candidate.exists():
            # 旧目录已移回收站时,旧计划任务传的旧路径映射到统一人物包,
            # 不依赖 assets/portrait* 存在。
            normalized = raw.replace("\\", "/")
            if "portrait_male" in normalized:
                return resolve_character("male", root=root)
            if "assets/portrait/" in normalized:
                return resolve_character("heroine", root=root)
            raise ValueError(f"第二人物参考图不存在: {candidate}")
        is_male = "portrait_male" in raw.replace("\\", "/")
        return CharacterProfile(
            name="male" if is_male else candidate.stem,
            display_name="男主" if is_male else "第二人物",
            trigger="male" if is_male else candidate.stem,
            identity=("严格保留第二张参考图中同一个男人的真实样貌，不要美化、不要改变脸型"
                      if is_male else
                      "严格保留第二张参考图中同一个人的真实样貌，不要美化、不要改变脸型"),
            body="身材匀称，姿态自然" if is_male else "",
            negative="不要改变脸型、不要美化过度",
            default_outfit="休闲衬衫配长裤" if is_male else "日常合体服装",
            glasses="always" if is_male else "as_reference",
            references=[candidate],
            reference_labels={str(candidate): candidate.stem},
            source=str(candidate), gender_zh="男性" if is_male else "",
            origin="real")  # 图片路径=真人照片输入
    return resolve_character(raw, root=root)


def select_refs(profile: CharacterProfile, angle: str = "", scene: str = "",
                outfit: str = "", pose: str = "",
                count: int = 1) -> list[Path]:
    """选参考图: 默认 1 张最匹配;count=2 显式指定,最多 2;none 返回 []。"""
    if profile.is_none:
        return []
    if count not in (1, 2):
        raise ValueError("参考图 count 只能是 1 或 2")
    existing = [p for p in profile.references if p.exists()]
    if not existing:
        raise ValueError(
            f"人物 {profile.name} 没有可用参考图(配置: {profile.source})")
    query = " ".join([angle or "", scene or "", outfit or "", pose or ""])
    query_low = query.lower()

    def score(path: Path) -> int:
        label = profile.reference_labels.get(str(path), path.stem)
        text = f"{label} {path.stem}".lower()
        value = 0
        # heroine 旧角度映射优先
        if profile.name == "heroine":
            wanted = _HEROINE_ANGLE_REF.get((angle or "").strip().lower())
            if wanted and label == wanted:
                value += 100
            if label == "face_standard":
                value += 10
        for word in _MATCH_WORDS:
            if word in query_low and word in text:
                value += 5
        return value

    ranked = sorted(existing, key=score, reverse=True)
    return ranked[:count]


def _glasses_text(profile: CharacterProfile) -> str:
    if profile.glasses == "never":
        return "不戴眼镜"
    if profile.glasses == "always":
        return "戴细框眼镜" if profile.name == "male" else "戴眼镜"
    return "眼镜与参考图一致"


def build_solo_prompt(profile: CharacterProfile, scene: str = "",
                      outfit: str = "", view: str = "",
                      extra: str = "") -> str:
    """单人 prompt。none 时不写任何具体人物身份。"""
    scene = scene or profile.default_scene
    outfit = outfit or profile.default_outfit
    if profile.is_none:
        return (f"一位通用成年人物，{NONE_CONSTRAINT}"
                f"穿{outfit}，{scene}。{extra}真实照片质感。").replace("。。", "。")
    view = view or profile.default_view
    parts = [view, SOLO_CONSTRAINT, profile.identity, profile.body,
             _glasses_text(profile), f"穿{outfit}", scene, extra,
             "真实照片质感", profile.negative]
    return "。".join(p.strip("。 ") for p in parts if p and p.strip()) + "。"


def _duo_negative(text: str) -> str:
    return (text.replace("、第二个人", "").replace("不要第二个人、", "")
            .replace("不要第二个人", "").strip("、 "))


def build_duo_prompt(first: CharacterProfile | None,
                     second: CharacterProfile | None,
                     scene: str = "", outfit: str = "",
                     outfit2: str = "", extra: str = "",
                     style: str = "") -> str:
    """双人/单人漫画 prompt,人数约束随人物组合切换。

    两人都有: exactly two;只有一人: exactly one;都 none: 通用双人。
    """
    people = [p for p in (first, second) if p is not None and not p.is_none]
    scene = scene or "日常场景"
    if len(people) == 2:
        a, b = people
        outfit = outfit or a.default_outfit
        outfit2 = outfit2 or b.default_outfit
        parts = [
            f"{a.label}与{b.label}同框", DUO_CONSTRAINT,
            f"第一位是{a.label}:{a.identity}，{_glasses_text(a)}，穿{outfit}",
            f"第二位是{b.label}:{b.identity}，{_glasses_text(b)}，穿{outfit2}",
            scene, extra, style, _duo_negative(a.negative),
            _duo_negative(b.negative),
        ]
    elif len(people) == 1:
        only = people[0]
        outfit = outfit or only.default_outfit
        parts = [
            f"{only.label}单人出场", SOLO_CONSTRAINT, only.identity,
            only.body, _glasses_text(only), f"穿{outfit}", scene, extra,
            style, only.negative,
        ]
    else:
        parts = [
            "两位通用成年人物同框", DUO_CONSTRAINT,
            "不锁定任何具体人物身份",
            f"穿{outfit or '日常合体服装'}与{outfit2 or '日常休闲服装'}",
            scene, extra, style,
        ]
    return "。".join(p.strip("。 ") for p in parts if p and p.strip()) + "。"


def add_character_args(parser, default: str = "heroine") -> None:
    """给入口脚本统一加 --character / --list-characters。"""
    parser.add_argument(
        "--character", default=default,
        help="人物: heroine(默认) / assets/characters 下人物名(含模板) / none")
    parser.add_argument(
        "--list-characters", action="store_true", help="列出可用人物后退出")
