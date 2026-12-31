# skills/artforge_daily/skill.py
"""
ArtForge 日更号 —— 智能调度与全渠道分发版 (v3.0)
重构亮点：
1. 引入 Context 模式，串联全流程
2. 解耦“内容生产”与“渠道分发”
3. 原生支持国内（公众号/视频号）与海外（IG/FB）多语言发布
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
import traceback
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    env_file = PROJECT_ROOT / ".env"
    load_dotenv(env_file if env_file.exists() else None)
except ImportError:
    pass

logger = logging.getLogger(__name__)

# ============================================================
# 🎯 全局配置与上下文
# ============================================================
PRESETS_DIR = PROJECT_ROOT / "presets"
HISTORY_FILE = PROJECT_ROOT / "output" / "daily_history.json"
AVOID_RECENT_DAYS = 7

DAILY_BLACKLIST = {
    "art_nude", "art_nude_explicit", "art_nude_modern", "art_nude_oriental",
    "war", "beast", "mythical", "astrology", "medicine"
}

def _safety():
    """submit35:读统一敏感开关;读取失败按默认安全值 fail-closed。"""
    try:
        from core.safety import (art_nude_allowed, format_safety_status,
                                 get_safety_settings, is_art_nude_category)
        st = get_safety_settings()
        return st, format_safety_status(st), is_art_nude_category, art_nude_allowed()
    except Exception as e:
        logger.warning("安全设置读取失败,按默认 true/true/false 处理: %s", e)
        return ({"safe_mode": True, "enable_safety_check": True,
                 "allow_art_nude": False, "effective": True,
                 "label": "过滤生效"},
                "SAFE_MODE=true · ENABLE_SAFETY_CHECK=true · "
                "ALLOW_ART_NUDE=false · 过滤生效",
                lambda n: str(n or "").lower().startswith("art_nude"), False)

def _blocked_categories() -> set:
    """当前开关下不可选分类:art_nude 看 ALLOW_ART_NUDE;
    其余黑名单仅过滤 effective 时排除,未生效时放行。"""
    st, _status, is_art, allow_art = _safety()
    blocked = set()
    if st["effective"]:
        blocked |= DAILY_BLACKLIST
    if allow_art:
        blocked -= {c for c in DAILY_BLACKLIST if is_art(c)}
    else:
        blocked |= {c for c in DAILY_BLACKLIST if is_art(c)}
    return blocked

DAILY_CATEGORY_POOL = {
    "tang": 4, "japanese": 4, "gufeng": 4, "genji": 3, "yokai": 3,
    "landscape": 3, "mountain": 2, "water": 2, "tree": 2, "flower": 2, 
    "bird": 2, "season": 2, "tea_ceremony": 2, "calligraphy": 2,
    "cat": 1, "folklore": 1, "modern": 1
}

WEEKLY_THEME_SCHEDULE = {
    0: ["tang", "genji", "dynasty"], 1: ["japanese", "yokai"], 
    2: ["gufeng", "landscape"], 3: ["flower", "bird", "cat"], 
    4: ["yokai_animals", "folklore"], 5: ["season", "festival"], 
    6: ["calligraphy", "tea_ceremony"]
}

EMOTION_MAP = {
    "tang": "epic", "genji": "epic", "dynasty": "epic", "japanese": "mysterious", 
    "yokai": "mysterious", "gufeng": "peaceful", "landscape": "peaceful", 
    "flower": "joyful", "tea_ceremony": "melancholic"
}

@dataclass
class PipelineContext:
    """贯穿整个流水线的上下文，避免参数满天飞"""
    category: str = ""
    presets: List[str] = field(default_factory=list)
    image_dir: Optional[Path] = None
    md_path: Optional[Path] = None
    article_dir: Optional[Path] = None
    video_path: Optional[Path] = None
    
    title_cn: str = ""
    title_en: str = ""
    intro_cn: str = ""
    desc_en: str = ""
    
    results: Dict[str, Any] = field(default_factory=dict)

# ============================================================
# 工具函数：预设与历史管理
# ============================================================
def list_categories() -> List[str]:
    if not PRESETS_DIR.exists(): return []
    return [d.name for d in sorted(PRESETS_DIR.iterdir()) if d.is_dir() and not d.name.startswith(".") and list(d.glob("*.py"))]

def list_presets(category: str) -> List[str]:
    d = PRESETS_DIR / category
    if not d.exists(): return []
    return sorted(f.stem for f in d.glob("*.py") if f.stem not in ("__init__",))

def _load_history() -> list:
    if HISTORY_FILE.exists():
        try: return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception: return []
    return []

def _save_history(history: list):
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history[-30:], ensure_ascii=False, indent=2), encoding="utf-8")


class ArtForgeDaily:
    name = "artforge_daily"
    version = "3.0.1"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self._setup_logging()

    def _setup_logging(self):
        level = self.config.get("log_level", "INFO")
        logging.basicConfig(level=getattr(logging, level.upper()), format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")

    # ==================== 核心阶段 1：智能选题 ====================
    def _select_topic(self, category: Optional[str], presets: Optional[List[str]], count: int, use_smart: bool, week_plan: bool, avoid_days: int) -> PipelineContext:
        """选择分类与预设；在保留 v3.0 Context 的同时增加空池保护。"""
        ctx = PipelineContext()
        all_cats = list_categories()
        if not all_cats:
            raise RuntimeError(f"未发现任何预设分类：{PRESETS_DIR}")

        history = _load_history()
        recent_cats = {
            item.get("category") for item in history[-max(0, avoid_days):]
            if isinstance(item, dict) and item.get("category")
        } if avoid_days > 0 else set()

        _st, _status, _is_art, _allow_art = _safety()
        logger.info("🛡️ 敏感过滤: %s", _status)
        _blocked = _blocked_categories()
        if category:
            if _is_art(category) and not _allow_art:
                raise ValueError(
                    f"分类 {category} 为 art_nude,ALLOW_ART_NUDE=false 时不可选"
                    f"（{_status}）;如需启用改 .env 的 ALLOW_ART_NUDE=true")
            if category in _blocked:
                raise ValueError(
                    f"分类 {category} 在 Daily 黑名单中,过滤生效时不可选（{_status}）")
            if category not in all_cats:
                raise ValueError(f"指定分类不存在或没有预设：{category}")
            ctx.category = category
        else:
            if use_smart:
                if week_plan:
                    base_pool = WEEKLY_THEME_SCHEDULE.get(
                        datetime.now().weekday(), list(DAILY_CATEGORY_POOL.keys())
                    )
                else:
                    base_pool = list(DAILY_CATEGORY_POOL.keys())

                valid_pool = {
                    c: DAILY_CATEGORY_POOL.get(c, 1)
                    for c in base_pool
                    if c not in _blocked and c in all_cats and c not in recent_cats
                }
                # 与旧版相同：近期分类过滤过严时，先放宽防重复，再回退到全部安全分类。
                if not valid_pool:
                    valid_pool = {
                        c: DAILY_CATEGORY_POOL.get(c, 1)
                        for c in base_pool if c not in _blocked and c in all_cats
                    }
                if not valid_pool:
                    valid_pool = {c: 1 for c in all_cats if c not in _blocked}
                if not valid_pool:
                    raise RuntimeError("没有可用的安全分类（分类池为空或全部在黑名单中）")
                ctx.category = random.choices(
                    list(valid_pool.keys()), weights=list(valid_pool.values()), k=1
                )[0]
                logger.info("🎯 智能选中分类: %s", ctx.category)
            else:
                safe_cats = [c for c in all_cats if c not in _blocked]
                if not safe_cats:
                    raise RuntimeError("没有可用的安全分类")
                ctx.category = random.choice(safe_cats)

        all_presets = list_presets(ctx.category)
        if not all_presets:
            raise RuntimeError(f"分类 {ctx.category} 下没有可用预设")

        if presets:
            invalid = [name for name in presets if name not in all_presets]
            if invalid:
                raise ValueError(f"分类 {ctx.category} 中不存在这些预设：{', '.join(invalid)}")
            ctx.presets = list(presets)
        elif use_smart:
            num = min(max(1, count), len(all_presets))
            ctx.presets = random.sample(all_presets, num)
            # 智能模式：每个随机选中的预设生成一张。
            self.config["count"] = 1
            logger.info("🎲 智能选中 %s 个预设: %s", len(ctx.presets), ctx.presets)
        else:
            ctx.presets = random.sample(all_presets, min(max(1, count), len(all_presets)))

        return ctx

    # ==================== 核心阶段 2：视觉生成 ====================
    def _generate_artwork(self, ctx: PipelineContext) -> None:
        """生成原始图片，并按旧版顺序执行五项可独立开关的后期处理。"""
        from core.prompt_builder import PromptBuilder
        from core.safety import check_safety, format_safety_status
        logger.info("🛡️ 敏感过滤: %s", format_safety_status())
        from api_engines import create_engine
        from compose_artwork import pick_size, theme_from_preset, load_config, ARTIST_NAME

        count = max(1, int(self.config.get("count", 1)))
        engine_name = self.config.get("engine", "pollinations")
        composition = self.config.get("composition", "vertical")
        seed = self.config.get("seed")
        seal_scheme = self.config.get("seal_scheme", "classic")
        language = self.config.get("language", "auto")

        # 五个开关与 skill3.py 保持一致，默认全部开启。
        postprocess = {
            "use_aging": bool(self.config.get("use_aging", True)),
            "use_inscription": bool(self.config.get("use_inscription", True)),
            "use_seal": bool(self.config.get("use_seal", True)),
            "use_scroll": bool(self.config.get("use_scroll", True)),
            "use_watermark": bool(self.config.get("use_watermark", True)),
        }

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        ctx.image_dir = PROJECT_ROOT / "output" / "daily" / f"{ts}_images"
        ctx.image_dir.mkdir(parents=True, exist_ok=True)
        logger.info("图片输出目录: %s", ctx.image_dir)
        logger.info("图片后期处理开关: %s", postprocess)

        builder = PromptBuilder()
        engine_obj = create_engine(engine_name, load_config())
        comp_map = {
            "vertical": "vertical hanging scroll, kakemono",
            "horizontal": "horizontal handscroll, emaki",
            "byobu": "folding screen, byobu, multi-panel",
            "fan": "round fan, circular composition",
            "album": "square album leaf",
        }

        total = len(ctx.presets) * count
        idx = 0
        produced = 0
        failed = []

        for preset in ctx.presets:
            for i in range(count):
                idx += 1
                tag = f"{preset}_{i + 1:02d}"
                logger.info("[%s/%s] 生成 %s", idx, total, tag)
                try:
                    prompt, detail = builder.compose_preset(
                        preset, category=ctx.category, return_detail=True
                    )
                    theme = theme_from_preset(preset, ctx.category)
                    detail["composition"] = comp_map.get(composition, comp_map["vertical"])
                    # 文字由题词模块绘制，避免模型先在画面里生成伪文字。
                    detail.pop("inscription", None)
                    full_prompt = ", ".join(
                        detail[k] for k in builder.LAYER_ORDER if detail.get(k)
                    )
                    negative = builder.get_negative() + (
                        ", calligraphy, text, chinese characters, japanese text, kanji, kana, "
                        "seal, stamp, signature, inscription, poem text, red seal, watermark, logo, letters, words"
                    )

                    safe, reason = check_safety(
                        full_prompt, detail.get("style", ""), detail.get("subject", "")
                    )
                    if not safe:
                        logger.warning("%s 安全检查未通过，跳过：%s", tag, reason)
                        failed.append(tag)
                        continue

                    width, height = pick_size(detail)
                    generated = engine_obj.generate_single(
                        prompt=full_prompt, negative=negative,
                        width=width, height=height, seed=seed
                    )
                    image = generated.convert("RGBA")

                    image = self._apply_post_processing(
                        image=image, width=width, height=height, preset=preset,
                        category=ctx.category, theme=theme, engine_name=engine_name,
                        seed=seed, seal_scheme=seal_scheme, language=language,
                        artist_name=ARTIST_NAME, composition=composition, **postprocess
                    )

                    out_path = ctx.image_dir / f"{preset}_{i + 1:02d}.png"
                    # PNG 无损保存；不要用 JPEG quality 参数影响 PNG 输出。
                    image.convert("RGB").save(out_path, format="PNG", optimize=True)
                    produced += 1
                    logger.info("  → 已生成 %s", out_path.name)

                    if idx < total:
                        time.sleep(float(self.config.get("image_interval", 1.5)))
                except Exception as exc:
                    logger.error("%s 生成失败: %s", tag, exc)
                    traceback.print_exc()
                    failed.append(tag)

        logger.info("图片生成结束：%s 张成功，%s 项失败", produced, len(failed))
        if produced == 0:
            raise RuntimeError("没有成功生成图片；请检查生图引擎、预设及后期处理依赖")

    def _apply_post_processing(
        self, image, width, height, preset, category, theme, engine_name,
        seed, seal_scheme, language, artist_name, composition="vertical",
        use_aging=True, use_inscription=True, use_seal=True,
        use_scroll=True, use_watermark=True,
    ):
        """按旧版功能顺序执行：做旧 → 题词 → 印章 → 装裱 → 水印。

        每个步骤都接收上一步返回的新 Image 对象；单项失败只跳过该步骤，
        不会丢弃此前已成功完成的处理结果。
        """
        image = image.convert("RGBA")

        # 1. 做旧
        if use_aging:
            try:
                from services.aging_processor import AgingProcessor
                image = AgingProcessor(seed=seed).apply(
                    image.convert("RGB"), texture="xuan_paper", strength=0.55
                ).convert("RGBA")
            except Exception as exc:
                logger.warning("做旧失败（继续后续处理）: %s", exc)

        # 2. 题词
        if use_inscription:
            try:
                from services.inscription_generator import InscriptionGenerator
                from compose_artwork import InscriptionRenderer
                generator = InscriptionGenerator(seed=seed)
                lang = None if language == "auto" else language
                inscription_text, _ = generator.generate(
                    theme=theme, format="auto", return_meta=True,
                    backend=engine_name if engine_name in ("agnes", "pollinations") else "auto",
                    category=category, language=lang,
                )
                if inscription_text:
                    font_size = max(24, int(min(width, height) * 0.045))
                    image = InscriptionRenderer().render(
                        image, inscription_text, font_size=font_size,
                        color=(45, 40, 35), position="top_right",
                        margin=int(min(width, height) * 0.055), max_chars_per_col=8,
                    ).convert("RGBA")
                else:
                    logger.warning("题词生成结果为空，跳过题词绘制")
            except Exception as exc:
                logger.warning("题词失败（继续后续处理）: %s", exc)

        # 3. 印章
        if use_seal:
            try:
                from services.seal_generator import SealGenerator
                image = SealGenerator().apply_scheme(
                    image, artist_name, scheme=seal_scheme, margin_ratio=0.05
                ).convert("RGBA")
            except Exception as exc:
                logger.warning("印章失败（继续后续处理）: %s", exc)

        # 4. 装裱。composition 必须来自本次 execute/CLI 参数，不能依赖旧 self.config 值。
        if use_scroll:
            try:
                from services.scroll_composer import ScrollComposer
                image = ScrollComposer(seed=seed).compose(
                    image.convert("RGB"), composition=composition
                ).convert("RGBA")
            except Exception as exc:
                logger.warning("装裱失败（继续后续处理）: %s", exc)

        # 5. 水印
        if use_watermark:
            try:
                from services.watermark import WatermarkProcessor
                image = WatermarkProcessor(seed=seed).add_subtle_watermark(
                    image, text=artist_name, opacity=30, font_size=40,
                    angle=-30, spacing_x=180, spacing_y=180,
                ).convert("RGBA")
            except Exception as exc:
                logger.warning("水印失败: %s", exc)

        return image

    # ==================== 核心阶段 3：文案与翻译 ====================
    def _generate_article(self, ctx: PipelineContext) -> None:
        from skills.image_curator import ImageCurator
        curator = ImageCurator({"generate_html": True, "generate_docx": False, "generate_pdf": False, "generate_clipboard": False})
        r = curator.curate(str(ctx.image_dir), title=None)
        if r.get("status") != "success": raise RuntimeError("文章生成失败")
        
        # 获取原始产物
        md_path = Path(r["result"]["article_path"])
        meta = json.loads((md_path.parent / "metadata.json").read_text(encoding="utf-8"))
        ctx.intro_cn = meta.get("intro", "")[:200]
        
        # 智能生成标题并重命名
        ctx.title_cn = self._generate_smart_title(ctx.intro_cn, ctx.category, ctx.presets) or f"{ctx.category.title()} · {datetime.now().strftime('%Y-%m-%d')}"
        ctx.md_path = self._update_article_title(md_path, ctx.title_cn)

    def _translate_for_social(self, text: str) -> str:
        try:
            from api_engines import create_engine
            from config.settings import settings
            engine = create_engine("agnes", {"AGNES_API_KEY": settings.agnes_api_key, "AGNES_BASE_URL": settings.agnes_base_url})
            prompt = f"You are an art curator on Instagram. Translate and rewrite this into an engaging English caption. Add 5-8 hashtags (e.g., #AsianArt #Ukiyoe). Only output the caption.\n\nChinese: {text}"
            return engine.chat_simple(prompt).strip()
        except Exception:
            return text

    # ==================== 核心阶段 4：排版与视频打包 ====================
    def _build_media(self, ctx: PipelineContext, targets: List[str]) -> None:
        # 1. 排版（仅当需要发公众号长文时）
        if "article" in targets:
            from skills.wechat_formatter import WechatFormatter
            fmt = WechatFormatter()
            kwargs = {"theme": self.config.get("theme", "newspaper"), "open": False}
            fp = self.config.get("footer_image")
            if fp and (PROJECT_ROOT / fp).exists():
                kwargs.update({"footer_image": str(PROJECT_ROOT / fp), "footer_alt": "关注"})
            
            r = fmt.format(str(ctx.md_path), **kwargs)
            if r.get("status") == "success": ctx.article_dir = Path(r["result"]["article_dir"])

        # 2. 合成视频（发视频号或 FB）
        if any(t in targets for t in ["video", "facebook"]):
            ctx.video_path = self._build_video(ctx.image_dir, ctx.title_cn)
            if ctx.video_path:
                ctx.title_en = self._translate_for_social(ctx.title_cn).split("\n")[0][:80]
                ctx.desc_en = self._translate_for_social(ctx.intro_cn)

    def _build_video(self, image_dir: Path, title: str) -> Optional[Path]:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg: 
            logger.error("未找到 ffmpeg")
            return None
            
        imgs = sorted([p for p in image_dir.iterdir() if p.suffix.lower() in (".png", ".jpg")])
        if not imgs: return None
        
        # 查找 BGM
        bgm = self.config.get("bgm")
        final_bgm = Path(bgm) if bgm and Path(bgm).exists() else None
        if not final_bgm:
            mp3s = list((PROJECT_ROOT / "assets" / "music").glob("*.mp3"))
            if mp3s: final_bgm = random.choice(mp3s)

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = PROJECT_ROOT / "output" / "videos" / f"{ts}_{title[:10]}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="af_video_"))

        try:
            segs = []
            for i, img in enumerate(imgs):
                seg = work / f"seg_{i:03d}.mp4"
                # 适配 1080x1920 竖屏
                vf = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p"
                subprocess.run([ffmpeg, "-y", "-loop", "1", "-t", "4", "-i", str(img), "-vf", vf, "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "20", str(seg)], capture_output=True, check=True)
                segs.append(seg)
                
            concat = work / "concat.txt"
            concat.write_text("\n".join(f"file '{s.as_posix()}'" for s in segs), encoding="utf-8")
            merged = work / "merged.mp4"
            subprocess.run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(merged)], capture_output=True, check=True)
            
            if final_bgm:
                subprocess.run([ffmpeg, "-y", "-i", str(merged), "-stream_loop", "-1", "-i", str(final_bgm), "-shortest", "-c:v", "copy", "-c:a", "aac", str(out)], capture_output=True, check=True)
            else:
                shutil.copy2(merged, out)
            return out
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ==================== 核心阶段 5：全渠道分发 ====================
    def _distribute(self, ctx: PipelineContext, targets: List[str]) -> None:
        from skills.social_auto_upload import SocialAutoUpload
        sau = SocialAutoUpload()
        cover = next(ctx.image_dir.glob("*.png"), None)

        for target in targets:
            logger.info(f"📤 准备分发到: {target}")
            try:
                if target == "article" and ctx.article_dir:
                    # 公众号长文
                    from skills.wechat_formatter import WechatFormatter
                    r = WechatFormatter().publish(str(ctx.article_dir), dry_run=self.config.get("dry_run", False))
                    ctx.results["push_article"] = {"ok": r.get("status") == "success"}

                elif target == "newspic":
                    # 公众号小绿书（贴图）
                    from skills.wechat_formatter.publisher import wechat_publish as wp
                    imgs = sorted([str(p) for p in ctx.image_dir.iterdir() if p.suffix.lower() in (".png", ".jpg")])[:20]
                    token = wp.get_access_token()
                    media_ids = wp.upload_images_as_material(token, imgs)
                    if media_ids:
                        mid = wp.push_draft(token, title=ctx.title_cn[:20], content=ctx.intro_cn, article_type="newspic", image_media_ids=media_ids)
                        ctx.results["push_newspic"] = {"ok": bool(mid)}

                elif target == "instagram":
                    # Instagram 轮播图
                    imgs = sorted([str(p) for p in ctx.image_dir.iterdir() if p.suffix.lower() in (".png", ".jpg")])[:10]
                    r = sau.publish_note(platform="instagram", images=imgs, title=ctx.title_en[:30], note=ctx.desc_en, account=self.config.get("ig_account", "default"))
                    ctx.results["push_instagram"] = {"ok": r.get("status") == "success"}

                elif target in ["video", "facebook"]:
                    # 视频号 或 Facebook 视频
                    plat = "tencent" if target == "video" else "facebook"
                    acc = self.config.get("video_account", "test") if plat == "tencent" else self.config.get("fb_account", "default")
                    title = ctx.title_cn if plat == "tencent" else ctx.title_en
                    desc = ctx.title_cn if plat == "tencent" else ctx.desc_en
                    
                    if ctx.video_path:
                        r = sau.publish_video(platform=plat, file=str(ctx.video_path), title=title, desc=desc, account=acc, thumbnail=str(cover) if cover else None)
                        ctx.results[f"push_{target}"] = {"ok": r.get("status") == "success"}
            except Exception as e:
                logger.error(f"❌ 分发到 {target} 失败: {e}")
                ctx.results[f"push_{target}"] = {"ok": False, "error": str(e)}

    # ==================== 🚀 主引擎入口 ====================
    def execute(self, **kwargs) -> Dict[str, Any]:
        start = time.time()
        _st, _status, _is_art, _allow_art = _safety()
        _safety_info = {**_st, "status": _status}
        logger.info(f"执行 {self.name} v{self.version}")
        logger.info("🛡️ 敏感过滤: %s", _status)
        self.config.update(kwargs) # 将 CLI 传入的参数合并进 config
        
        targets = kwargs.get("targets", ["newspic", "video"])
        
        try:
            # 1. 选题
            ctx = self._select_topic(
                category=kwargs.get("category"), presets=kwargs.get("presets"), 
                count=int(kwargs.get("count", 2)), use_smart=kwargs.get("smart", False),
                week_plan=kwargs.get("week_plan", False), avoid_days=int(kwargs.get("avoid_days", AVOID_RECENT_DAYS))
            )
            
            # 2. 生图
            self._generate_artwork(ctx)
            if not list(ctx.image_dir.glob("*.png")): raise RuntimeError("没有生成任何图片")

            # 3. 写文与翻译
            self._generate_article(ctx)

            # 4. 打包媒体
            self._build_media(ctx, targets)

            # 5. 分发
            self._distribute(ctx, targets)

            # 6. 记录历史
            if kwargs.get("smart", False):
                history = _load_history()
                history.append({"category": ctx.category, "presets": ctx.presets, "date": datetime.now().strftime("%Y-%m-%d %H:%M")})
                _save_history(history)

            return {
                "status": "success",
                "result": {
                    "category": ctx.category,
                    "image_dir": str(ctx.image_dir),
                    "md_path": str(ctx.md_path) if ctx.md_path else None,
                    "video_path": str(ctx.video_path) if ctx.video_path else None,
                    **ctx.results
                },
                "metadata": {"elapsed": f"{time.time() - start:.1f}s"},
                "safety": _safety_info,
            }
        except Exception as e:
            logger.error(f"执行失败: {e}")
            traceback.print_exc()
            return {"status": "error", "error": str(e), "safety": _safety_info}

    # --- 辅助函数：生成标题与更新文件（省略部分重复代码，逻辑保持不变） ---
    def _generate_smart_title(self, intro: str, category: str, presets: list) -> Optional[str]:
        if not intro: return None
        try:
            from api_engines import create_engine
            from config.settings import settings
            engine = create_engine("agnes", {"AGNES_API_KEY": settings.agnes_api_key})
            prompt = f"你是资深艺术编辑。根据引言生成一个8-15字的诗意标题。只输出标题。\n分类：{category}\n引言：{intro}"
            res = engine.chat_simple(prompt).strip().strip('"').strip("「」")
            return res if 4 <= len(res) <= 20 else None
        except Exception:
            return None

    def _update_article_title(self, md_path: Path, new_title: str) -> Path:
        # 复用你之前的重命名和替换逻辑...
        try:
            article_dir = md_path.parent
            meta_file = article_dir / "metadata.json"
            if meta_file.exists():
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                meta["title"] = new_title
                meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            
            if md_path.exists():
                lines = md_path.read_text(encoding="utf-8").split("\n")
                for i, line in enumerate(lines):
                    if line.startswith("# "): lines[i] = f"# {new_title}"; break
                md_path.write_text("\n".join(lines), encoding="utf-8")
                
            old_name = article_dir.name
            parts = old_name.split("_", 2)
            if len(parts) >= 3:
                new_path = article_dir.parent / f"{parts[0]}_{parts[1]}_{new_title}"
                if not new_path.exists():
                    article_dir.rename(new_path)
                    return new_path / "article.md"
        except Exception as e:
            logger.warning(f"更新标题异常: {e}")
        return md_path

# ============================================================
# CLI 入口
# ============================================================
def _cli():
    ap = argparse.ArgumentParser(description="ArtForge 日更号 (全渠道分发版)")
    
    # 核心参数
    ap.add_argument("--category", default=None)
    ap.add_argument("--presets", nargs="*", default=None)
    ap.add_argument("--count", type=int, default=2)
    ap.add_argument("--engine", default="agnes", choices=["pollinations", "agnes", "siliconflow"])
    ap.add_argument("--composition", default="vertical", choices=["vertical", "horizontal", "byobu", "fan", "album"])
    ap.add_argument("--theme", default="newspaper")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--seal-scheme", default="classic")
    ap.add_argument("--language", default="auto")

    # 图片后期处理开关（默认全部启用；可单独关闭）
    ap.add_argument("--no-aging", action="store_true", help="关闭做旧效果")
    ap.add_argument("--no-inscription", action="store_true", help="关闭题词")
    ap.add_argument("--no-seal", action="store_true", help="关闭印章")
    ap.add_argument("--no-scroll", action="store_true", help="关闭装裱")
    ap.add_argument("--no-watermark", action="store_true", help="关闭水印")

    # 调度参数
    ap.add_argument("--smart", action="store_true", help="启用智能调度")
    ap.add_argument("--week-plan", action="store_true", help="启用主题周计划")
    ap.add_argument("--avoid-days", type=int, default=AVOID_RECENT_DAYS)
    
    # 🌟 分发控制参数
    ap.add_argument("--targets", nargs="+", default=["newspic", "video"], 
                    choices=["article", "newspic", "video", "instagram", "facebook"],
                    help="指定要发布的平台，支持多选。如：--targets newspic instagram")
    
    # 账号配置
    ap.add_argument("--ig-account", default="default", help="Instagram 账号名")
    ap.add_argument("--fb-account", default="default", help="Facebook 账号名")
    ap.add_argument("--video-account", default="test", help="视频号账号名")
    ap.add_argument("--footer-image", default=None, help="公众号结尾图路径")
    
    # 调试
    ap.add_argument("--dry-run", action="store_true")

    args = ap.parse_args()

    # 兼容旧的 --no-article / --no-video 参数
    targets = args.targets
    if getattr(args, "no_article", False) and "article" in targets: targets.remove("article")
    if getattr(args, "no_video", False) and "video" in targets: targets.remove("video")

    pipe = ArtForgeDaily()
    r = pipe.execute(
        category=args.category, presets=args.presets, count=args.count,
        engine=args.engine, smart=args.smart, week_plan=args.week_plan, 
        avoid_days=args.avoid_days, targets=targets,
        composition=args.composition, theme=args.theme, seed=args.seed,
        seal_scheme=args.seal_scheme, language=args.language,
        use_aging=not args.no_aging, use_inscription=not args.no_inscription,
        use_seal=not args.no_seal, use_scroll=not args.no_scroll,
        use_watermark=not args.no_watermark,
        ig_account=args.ig_account, fb_account=args.fb_account, video_account=args.video_account,
        footer_image=args.footer_image, dry_run=args.dry_run
    )

    if r["status"] == "success":
        print("\n" + "=" * 72)
        print("  ✅ ArtForge 流程执行完成")
        print("=" * 72)
        for k, v in r["result"].items():
            print(f"  {k}: {v}")
    else:
        print(f"\n❌ {r.get('error')}")
        sys.exit(1)

if __name__ == "__main__":
    _cli()