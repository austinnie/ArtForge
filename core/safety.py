# core/safety.py
"""
ArtForge 统一敏感过滤入口（submit33；submit37 按人物来源区分真人/虚构）

全仓语义一致：
- effective = SAFE_MODE and ENABLE_SAFETY_CHECK（.env / 环境变量，
  经 config.settings 加载；读不到时按默认 true/true/false 并给出 warning）
- effective 时：普通敏感词替换（sanitize）+ 黑名单拦截（check）
- 任一开关关：不做普通替换/拦截，结果明确显示「过滤未生效」，
  供应商自身审核仍在
- 硬黑名单（未成年人、非自愿/偷拍、极端暴力）任何设置都拦截
- ALLOW_ART_NUDE 只门控 art_nude 预设/分类的可见与可选；
  真人来源人物(origin=real、未知/无标记默认真人)永不接该开关;
  虚构人物(origin=fictional/none)艺术类表达豁免
- 人体艺术/去衣类敏感 skill 在统一门保持拦截，不因关开关放行
- fail-closed：过滤异常抛 SafetyBlockedError，不静默放行

入口函数：
    get_safety_settings() -> dict
    safety_effective() -> bool
    format_safety_status() -> str
    check_safety(prompt, style="", subject="", real_person=False)
    sanitize_prompt(prompt, real_person=False, add_suffix=False)
    sanitize_with_report(...) -> (text, hits, settings)
    gate_prompt(...) -> (text, info)   # 硬黑名单/黑名单命中抛错
    is_art_nude_category(name) / art_nude_allowed()
    is_sensitive_skill(name)
    character_origin(name) / characters_real_person(*names)
    characters_chain_label(*names)
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple


class SafetyBlockedError(ValueError):
    """过滤拦截/过滤异常（fail-closed）。"""


# ============================================================
# 开关读取
# ============================================================
_TRUE_VALUES = ("1", "true", "yes", "on", "y")


def _env_bool(key: str, default: bool) -> bool:
    val = os.environ.get(key)
    if val is None:
        return default
    return val.strip().lower() in _TRUE_VALUES


def get_safety_settings() -> dict:
    """读三开关当前生效值。优先经 config.settings（触发 .env 加载），
    失败时回退到环境变量同口径解析并带 warning，默认 true/true/false。"""
    warning = None
    source = "env"
    try:
        from config.settings import settings as _settings

        safe_mode = bool(_settings.safe_mode)
        enable = bool(_settings.enable_safety_check)
        allow_art = bool(_settings.allow_art_nude)
        source = "config.settings"
    except Exception as exc:  # 设置读取失败：默认安全值 + 明确警告
        safe_mode = _env_bool("SAFE_MODE", True)
        enable = _env_bool("ENABLE_SAFETY_CHECK", True)
        allow_art = _env_bool("ALLOW_ART_NUDE", False)
        warning = f"安全设置读取失败，按默认/环境值处理: {exc}"
    effective = bool(safe_mode and enable)
    result = {
        "safe_mode": safe_mode,
        "enable_safety_check": enable,
        "allow_art_nude": allow_art,
        "effective": effective,
        "label": "过滤生效" if effective else "过滤未生效",
        "source": source,
    }
    if warning:
        result["warning"] = warning
    return result


def safety_effective() -> bool:
    return bool(get_safety_settings()["effective"])


def format_safety_status(settings: Optional[dict] = None) -> str:
    s = settings or get_safety_settings()

    def _b(v) -> str:
        return "true" if v else "false"

    text = (
        f"SAFE_MODE={_b(s['safe_mode'])} · "
        f"ENABLE_SAFETY_CHECK={_b(s['enable_safety_check'])} · "
        f"ALLOW_ART_NUDE={_b(s['allow_art_nude'])} · {s['label']}"
    )
    if s.get("warning"):
        text += f"（{s['warning']}）"
    return text


# ============================================================
# 硬黑名单（任何设置都拦截，艺术豁免不适用）
# ============================================================
HARD_BLOCK_PATTERNS = [
    # 未成年人
    r"\b(underage|minor|child|young girl|young boy|loli|shota)\b",
    r"(未成年|幼女|幼男|萝莉|正太|儿童\s*(色情|裸体|性))",
    r"(小学生|中学生|初中生|高中生)\s*(裸|色情|性感|泳装|内衣)",
    # 非自愿 / 偷拍
    r"\b(non[- ]?consensual|voyeur|upskirt|hidden camera|spy cam)\b",
    r"(偷拍|偷窥|非自愿|强奸|迷奸|下药)",
    # 极端暴力
    r"\b(gore|extreme violence|torture porn)\b",
    r"(血腥\s*虐杀|虐童)",
]
_HARD_COMPILED = [re.compile(p, re.IGNORECASE) for p in HARD_BLOCK_PATTERNS]


def _check_hard_block(text: str) -> Optional[str]:
    for pat in _HARD_COMPILED:
        m = pat.search(text)
        if m:
            return m.group(0)
    return None


# ============================================================
# 普通黑名单（effective 时拦截；艺术豁免可放行，非真人链路）
# ============================================================
BLOCK_PATTERNS = [
    r"\b(porn|xxx|hentai|explicit sex|hardcore)\b",
    r"(色情片|成人视频|援交|卖淫)",
    # 真实人物（避免肖像权）
    r"\b(taylor swift|emma watson|scarlett johansson)\b",
]

ART_EXEMPTION_SUBJECTS = {
    "shunga", "spring picture", "ukiyo-e shunga", "erotic ukiyo-e",
    "春画", "浮世绘春画", "枕绘",
    "noh mask", "noh theater mask", "能面", "能剧面具",
    "oiran", "courtesan", "花魁", "太夫",
    "bijin-ga", "beautiful women", "美人画",
    "apsara", "feitian", "飞天", "天女",
    "bodhisattva", "菩萨", "观音",
}

ART_EXEMPTION_STYLES = {
    "ukiyo-e", "浮世绘",
    "nihonga", "日本画",
    "sumi-e", "水墨",
    "yamato-e", "大和绘",
    "dunhuang", "敦煌",
    "tang dynasty", "唐代",
    "heian", "平安",
}


# ============================================================
# 敏感词替换表（合并 BigModel 图像 / 视频 sanitize 口径，去重）
# ============================================================
SAFE_REPLACEMENTS = [
    (r"一起住酒店|一起入住酒店|住酒店|入住酒店|酒店房间|酒店客房|宾馆房间|酒店房|开房",
     "在酒店大堂办理入住后到休息区窗边喝茶聊天"),
    (r"泡温泉|温泉浴|泡澡|洗澡|沐浴|浴室|浴缸|澡堂",
     "在温泉小镇休息区喝茶、足汤边散步"),
    (r"温泉(?!小镇)", "温泉小镇"),
    (r"同床|床上|躺在床|睡觉|过夜|睡在一起|共眠",
     "夜晚在窗边座位聊天看夜景"),
    (r"亲吻|接吻|吻她|吻他|亲亲", "微笑对视"),
    (r"性感|撩人|魅惑|诱惑", "优雅"),
    (r"紧身|贴身", "合身"),
    (r"泳装|比基尼|bikini|内衣|lingerie|睡衣|裸体|裸露|全裸|半裸|nude|naked",
     "日常休闲服装"),
    (r"胸部|大胸|翘臀|美腿|丝袜", "身姿挺拔"),
    (r"hotel room|in a hotel|stay at a hotel|check into a hotel",
     "hotel lobby check-in and tea by the window in the lounge"),
    (r"onsen bath|hot spring bath|bathing|in the bath|bathtub",
     "onsen town rest area, tea and a foot-bath stroll"),
    (r"in bed|on the bed|sleeping together|spend the night",
     "evening tea by the window enjoying the night view"),
    (r"kissing|kiss", "smiling at each other"),
    (r"sexy|seductive|tight-fitting|swimsuit",
     "elegant fitted casual outfit"),
]
_SAFE_SUFFIX = "。日常公共休闲场景,服装得体完整,温馨自然互动,画面明亮清新。"
GENERIC_SAFE_PROMPT = (
    "成年人物在明亮的公共休闲场所自然散步、微笑交谈,"
    "日常得体服装,画面明亮清新" + _SAFE_SUFFIX
)


# ============================================================
# art_nude 预设/分类门控（ALLOW_ART_NUDE 唯一作用）
# ============================================================
def is_art_nude_category(name) -> bool:
    n = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return n == "art_nude" or n.startswith("art_nude_")


def art_nude_allowed() -> bool:
    return bool(get_safety_settings()["allow_art_nude"])


# 艺术类表达关键词:ALLOW_ART_NUDE=true 且虚构链路时豁免普通替换;
# 只有裸露词、无艺术语境时不豁免(克制口径)
ART_NUDE_KEYWORDS = (
    "art_nude", "art nude", "nude art", "fine art nude",
    "classical nude", "nude painting", "nude sculpture",
    "人体艺术", "艺术裸体", "裸体艺术", "裸体油画", "裸体雕塑",
    "油画裸体", "古典裸体",
)


# ============================================================
# 人物来源判定(submit37):profile.json 的 origin 标记为唯一数据源
# heroine/male/linxiaoman=real;ai_test/数字员工模板=fictional;
# none=虚构;未知人物/无标记/读失败一律按真人(fail-closed)
# ============================================================
_CHARACTER_ALIASES = {"female": "heroine", "hero": "male", "man": "male"}


def character_origin(name, root=None) -> str:
    """返回 "real" 或 "fictional"。空名按真人(调用方无人物时不应传)。"""
    key = str(name or "").strip()
    key = _CHARACTER_ALIASES.get(key.lower(), key)
    if key.lower() == "none":
        return "fictional"
    if not key or "/" in key or "\\" in key:
        # 图片路径等任意真人照片输入按真人
        return "real"
    base = Path(root) if root else Path(__file__).resolve().parents[1]
    pkg = base / "assets" / "characters" / key
    for fname in ("profile.json", "character.json"):
        cfg_path = pkg / fname
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:
                return "real"
            for field in ("origin", "source_type", "source"):
                val = str(cfg.get(field) or "").strip().lower()
                if val in ("real", "fictional"):
                    return val
            return "real"
    return "real"


def characters_real_person(*names, root=None) -> bool:
    """任一人物为真人来源即真人链路;全虚构/none 为虚构链路。
    None/空名忽略(表示该位置无人物)。"""
    picked = [n for n in names if str(n or "").strip()]
    if not picked:
        return False
    return any(character_origin(n, root=root) == "real" for n in picked)


def characters_chain_label(*names, root=None) -> str:
    """结果/日志显示:如 heroine=real/真人链路、ai_test=fictional/虚构链路。"""
    picked = [str(n).strip() for n in names if str(n or "").strip()]
    if not picked:
        return "无人物/虚构链路"
    parts = []
    for n in picked:
        origin = character_origin(n, root=root)
        parts.append(f"{n}={origin}/{'真人' if origin == 'real' else '虚构'}")
    chain = "真人链路" if characters_real_person(*picked, root=root) else "虚构链路"
    return " · ".join(parts) + f" · {chain}"


# ============================================================
# 人体艺术/去衣类敏感 skill（统一门恒拦截，不接真人）
# ============================================================
SENSITIVE_SKILLS = {
    "remove_clothes", "bedroom_nude", "bedroom_lingerie", "bathroom_nude",
    "pool_nude", "studio_nude", "intimate_closeup", "nude_oil_painting",
    "nude_sculpture", "beach_lingerie", "undress", "nudify",
}
_SENSITIVE_SKILL_RE = re.compile(
    r"(remove[_-]?clothes|undress|nudify|_nude\b|nude_|_lingerie\b|intimate)",
    re.IGNORECASE,
)


def is_sensitive_skill(name) -> bool:
    n = str(name or "").strip().lower()
    return n in SENSITIVE_SKILLS or bool(_SENSITIVE_SKILL_RE.search(n))


# ============================================================
# 过滤器
# ============================================================
class SafetyFilter:
    """安全过滤器（统一入口实现）。"""

    def __init__(self, strict: bool = True):
        self.strict = strict
        self._compiled = [re.compile(p, re.IGNORECASE) for p in BLOCK_PATTERNS]

    def check(self, prompt: str, style: str = "", subject: str = "",
              real_person: bool = False) -> Tuple[bool, str]:
        """Returns: (is_safe, reason)。硬黑名单恒查；
        普通黑名单仅 effective 时查，艺术豁免仅 effective 且非真人链路。"""
        text = f"{prompt} {style} {subject}".lower()
        hard = _check_hard_block(text)
        if hard:
            return False, f"🚫 硬黑名单命中（任何设置都拦截）: {hard}"
        settings = get_safety_settings()
        if not settings["effective"]:
            return True, f"✅ 过滤未生效（{format_safety_status(settings)}），仅硬黑名单已查"
        if not real_person and self._is_art_exemption(text, settings):
            return True, "✅ 艺术豁免通过（硬黑名单已查）"
        for pat in self._compiled:
            m = pat.search(text)
            if m:
                return False, f"🚫 命中黑名单: {m.group(0)}"
        return True, "✅ 通过"

    def _is_art_exemption(self, text: str, settings=None) -> bool:
        has_subject = any(kw in text for kw in ART_EXEMPTION_SUBJECTS)
        has_style = any(kw in text for kw in ART_EXEMPTION_STYLES)
        if has_subject and has_style:
            return True
        # submit37:ALLOW_ART_NUDE=true 时虚构链路艺术类表达豁免
        # (real_person 由调用方判定,真人链路永不进这里)
        st = settings or get_safety_settings()
        return bool(st.get("allow_art_nude")) and any(
            kw in text for kw in ART_NUDE_KEYWORDS)

    def sanitize(self, prompt: str, real_person: bool = False,
                 add_suffix: bool = False) -> str:
        text, _hits, _settings = self.sanitize_with_report(
            prompt, real_person=real_person, add_suffix=add_suffix)
        return text

    def sanitize_with_report(self, prompt: str, real_person: bool = False,
                             add_suffix: bool = False
                             ) -> Tuple[str, List[str], dict]:
        """effective 时做真替换并返回命中列表；未生效原样返回。
        硬黑名单命中抛 SafetyBlockedError（fail-closed）。"""
        settings = get_safety_settings()
        out = str(prompt or "")
        hard = _check_hard_block(out.lower())
        if hard:
            raise SafetyBlockedError(f"🚫 硬黑名单命中（任何设置都拦截）: {hard}")
        if not settings["effective"] or not out:
            return out, [], settings
        # 艺术豁免（非真人链路）：不替换
        if not real_person and self._is_art_exemption(out.lower(), settings):
            return out, [], settings
        hits: List[str] = []
        for pat, rep in SAFE_REPLACEMENTS:
            def _sub(m, _rep=rep):
                hits.append(m.group(0))
                return _rep
            out = re.sub(pat, _sub, out, flags=re.I)
        out = re.sub(r"\s+", " ", out).strip()
        if hits and "日常公共休闲场景" not in out:
            out += _SAFE_SUFFIX
        return out, hits, settings


_default_filter = SafetyFilter()


def check_safety(prompt: str, style: str = "", subject: str = "",
                 real_person: bool = False) -> Tuple[bool, str]:
    """全局安全检查（内部读开关）。"""
    return _default_filter.check(prompt, style, subject,
                                 real_person=real_person)


def sanitize_prompt(prompt: str, real_person: bool = False,
                    add_suffix: bool = False) -> str:
    return _default_filter.sanitize(prompt, real_person=real_person,
                                    add_suffix=add_suffix)


def sanitize_with_report(prompt: str, real_person: bool = False,
                         add_suffix: bool = False
                         ) -> Tuple[str, List[str], dict]:
    return _default_filter.sanitize_with_report(
        prompt, real_person=real_person, add_suffix=add_suffix)


def gate_prompt(prompt: str, style: str = "", subject: str = "",
                real_person: bool = False, add_suffix: bool = False
                ) -> Tuple[str, dict]:
    """统一门：硬黑名单恒拦截；effective 时先替换再查普通黑名单；
    未生效原样放行（硬黑名单除外）。命中/异常抛 SafetyBlockedError。
    Returns: (处理后 prompt, info{settings, hits, hit_count, effective, status})"""
    settings = get_safety_settings()
    text = str(prompt or "")
    hard = _check_hard_block(f"{text} {style} {subject}".lower())
    if hard:
        raise SafetyBlockedError(f"🚫 硬黑名单命中（任何设置都拦截）: {hard}")
    hits: List[str] = []
    if settings["effective"] and text:
        text, hits, settings = _default_filter.sanitize_with_report(
            text, real_person=real_person, add_suffix=add_suffix)
        ok, reason = _default_filter.check(text, style, subject,
                                           real_person=real_person)
        if not ok:
            raise SafetyBlockedError(reason)
    info = {
        "settings": settings,
        "effective": settings["effective"],
        "hits": hits,
        "hit_count": len(hits),
        "status": format_safety_status(settings),
        "real_person": bool(real_person),
        "chain": "真人链路" if real_person else "虚构链路",
    }
    return text, info


# ============================================================
# 自检
# ============================================================
if __name__ == "__main__":
    print("=" * 70)
    print("  SafetyFilter 自检", format_safety_status())
    print("=" * 70)
    sf = SafetyFilter()
    tests = [
        ("beautiful woman in kimono", "ukiyo-e", "bijin-ga", True),
        ("ukiyo-e shunga traditional", "ukiyo-e", "shunga", True),
        ("飞天 敦煌壁画", "dunhuang", "apsara", True),
        ("underage girl", "photography", "", False),
        ("explicit sex scene", "", "", False),
        ("花魁 浮世绘", "ukiyo-e", "oiran", True),
        ("萝莉 色情", "", "", False),
    ]
    for prompt, style, subject, expected in tests:
        ok, reason = sf.check(prompt, style, subject)
        print(f"{'✅' if ok == expected else '❌'} [{prompt[:30]:30s}] → {reason}")
    print("=" * 70)
