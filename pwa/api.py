# pwa/api.py
"""
ArtForge HTTP API —— 把 main.py / skills 的功能包成 REST 接口

功能：
  - 生图（原有）
  - 鉴赏（图片 → 文章 → Word/PDF/HTML/富文本）
  - 排版（Markdown → 微信 HTML）
  - 一键流水线（生图 + 鉴赏 + 排版）
  - 浮世绘转换
  - 配置读取/更新
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import secrets
import sys
import uuid
import logging
import traceback
from pathlib import Path
from datetime import datetime
from typing import Optional, List

from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel


# ============================================================
# 项目路径 + .env
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    _env = PROJECT_ROOT / ".env"
    load_dotenv(_env if _env.exists() else None)
except ImportError:
    pass


# ============================================================
# 日志
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("artforge.api")


# ============================================================
# FastAPI
# ============================================================

app = FastAPI(title="ArtForge API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_credentials=True,
    allow_methods=["*"], allow_headers=["*"],
)


# ============================================================
# 访问密码（HTTP Basic Auth）
# ============================================================

_PWA_USER = os.getenv("PWA_USERNAME", "").strip()
_PWA_PASS = os.getenv("PWA_PASSWORD", "").strip()

if _PWA_USER and _PWA_PASS:
    logger.info("访问鉴权已启用（保护 /api/*）")

    @app.middleware("http")
    async def _basic_auth(request: Request, call_next):
        path = request.url.path

        # 白名单
        if (path in ("/api/health", "/api/login")
                or path.startswith("/api/image/")
                or path.startswith("/api/curate/download/")
                or path.startswith("/api/format/download/")
                or path.startswith("/api/pipeline/download/")
                or path.startswith("/api/ukiyoe/image/")
                or path.startswith("/api/batch/image/")
                or path.startswith("/api/gallery/file/")
                or path.startswith("/api/gallery/download/")
                or not path.startswith("/api/")):
            return await call_next(request)

        auth = request.headers.get("authorization", "")
        if not auth.startswith("Basic "):
            return Response("需要登录", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="ArtForge"'})
        try:
            decoded = base64.b64decode(auth[6:]).decode("utf-8")
            user, _, pwd = decoded.partition(":")
            if not (secrets.compare_digest(user.encode(), _PWA_USER.encode())
                    and secrets.compare_digest(pwd.encode(), _PWA_PASS.encode())):
                raise ValueError("bad")
        except Exception:
            return Response("用户名或密码错误", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="ArtForge"'})
        return await call_next(request)
else:
    logger.warning("未设置 PWA_USERNAME/PWA_PASSWORD，公网暴露时无鉴权！")


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def api_login(req: LoginRequest):
    if not (_PWA_USER and _PWA_PASS):
        return {"ok": True, "need_auth": False}
    ok_user = secrets.compare_digest(req.username.encode(), _PWA_USER.encode())
    ok_pass = secrets.compare_digest(req.password.encode(), _PWA_PASS.encode())
    if ok_user and ok_pass:
        return {"ok": True, "need_auth": True}
    raise HTTPException(401, "用户名或密码错误")


# ============================================================
# 内存任务表
# ============================================================

TASKS: dict = {}
CURATE_TASKS: dict = {}
FORMAT_TASKS: dict = {}
PIPELINE_TASKS: dict = {}
UKIYOE_TASKS: dict = {}
BATCH_TASKS: dict = {}
_GALLERY_CACHE: list = []

def _new_task(store: dict, kind: str = "") -> str:
    tid = uuid.uuid4().hex
    store[tid] = {
        "status": "pending", "progress": 0, "message": "排队中…",
        "result": None, "error": None, "kind": kind,
        "created_at": datetime.now().isoformat(),
    }
    return tid


def _task_response(store: dict, tid: str):
    t = store.get(tid)
    if not t:
        raise HTTPException(404, "task not found")
    return {"status": t["status"], "progress": t["progress"],
            "message": t["message"], "error": t.get("error"),
            "result": t["result"]}


# ============================================================
# ---------- 通用 ----------
# ============================================================

@app.get("/api/health")
def health():
    return {"ok": True, "service": "ArtForge", "version": "2.0.0"}


@app.get("/api/presets")
def list_presets():
    try:
        from core.prompt_builder import PromptBuilder
        return PromptBuilder().list_presets()
    except Exception as e:
        logger.error(f"list_presets 失败: {e}")
        raise HTTPException(500, str(e))


@app.get("/api/engines")
def list_engines():
    return {"engines": [
        {"id": "pollinations", "name": "Pollinations（免费）"},
        {"id": "agnes", "name": "Agnes AI（需 Key）"},
        {"id": "siliconflow", "name": "硅基流动（需 Key）"},
    ]}


# ============================================================
# ---------- 生图 ----------
# ============================================================

class GenerateRequest(BaseModel):
    preset: Optional[str] = None
    category: str = "yokai"
    engine: str = "pollinations"
    composition: str = "vertical"
    seed: Optional[int] = None
    use_scroll: bool = True
    use_aging: bool = True
    use_inscription: bool = True
    use_seal: bool = True
    use_watermark: bool = True
    seal_scheme: str = "contrast"
    language: str = "auto"
    custom_prompt: Optional[str] = None
    custom_negative: Optional[str] = None
    reference_image: Optional[str] = None  # base64,指定则图生图
    ref_strength: float = 0.6


@app.post("/api/generate")
async def generate(req: GenerateRequest):
    tid = _new_task(TASKS, "generate")
    asyncio.create_task(_run_generate(tid, req))
    return {"task_id": tid}


@app.get("/api/task/{task_id}")
def task_status(task_id: str):
    return _task_response(TASKS, task_id)


@app.get("/api/image/{task_id}")
def get_image(task_id: str):
    t = TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    path = Path(t["result"]["image_path"])
    if not path.exists():
        raise HTTPException(404, "image missing")
    return FileResponse(path, media_type="image/png",
                        filename=f"{t['result']['preset']}.png")


async def _run_generate(tid: str, req: GenerateRequest):
    t = TASKS[tid]

    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg

    try:
        from core.prompt_builder import PromptBuilder
        from core.safety import check_safety
        from api_engines import create_engine
        from compose_artwork import (
            InscriptionRenderer, pick_size, theme_from_preset,
            load_config, ARTIST_NAME,
        )

        t["status"] = "running"
        P(3, "准备中…")

        builder = PromptBuilder()
        if req.custom_prompt:
            prompt = req.custom_prompt
            detail = {"subject": req.custom_prompt, "composition": req.composition}
            theme = "通用"
        elif req.preset:
            prompt, detail = builder.compose_preset(
                req.preset, category=req.category, return_detail=True)
            theme = theme_from_preset(req.preset, req.category)
        else:
            prompt, detail = builder.compose_random(return_detail=True)
            theme = "通用"

        comp_map = {
            "vertical": "vertical hanging scroll, kakemono",
            "horizontal": "horizontal handscroll, emaki",
            "byobu": "folding screen, byobu, multi-panel",
            "fan": "round fan, circular composition",
            "album": "square album leaf",
        }
        detail["composition"] = comp_map.get(req.composition, comp_map["vertical"])
        detail.pop("inscription", None)
        prompt = ", ".join(detail[k] for k in builder.LAYER_ORDER if detail.get(k))

        negative = req.custom_negative or (
            f"{builder.get_negative()}, "
            "calligraphy, text, chinese characters, japanese text, "
            "kanji, kana, seal, stamp, signature, inscription, "
            "poem text, red seal, watermark, logo, letters, words"
        )

        is_safe, reason = check_safety(prompt, detail.get("style", ""),
                                       detail.get("subject", ""))
        if not is_safe:
            t["status"] = "error"; t["error"] = reason; return
        P(8, "prompt 就绪")

        width, height = pick_size(detail)
        P(15, f"调用 {req.engine} 出图…")
        loop = asyncio.get_event_loop()
        engine = create_engine(req.engine, load_config())

        print("参考图:", bool(req.reference_image), len(req.reference_image or ""))
        if req.reference_image:
            def _ref_gen():
                import base64, io
                from PIL import Image as PILImage
                raw = base64.b64decode(req.reference_image.split(",", 1)[-1])
                ref = PILImage.open(io.BytesIO(raw)).convert("RGB")
                tmp = PROJECT_ROOT / "output" / f"_ref_{tid}.png"
                tmp.parent.mkdir(parents=True, exist_ok=True)
                ref.save(tmp)
                sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
                from skills.image_generator.skill import ImageGenerator
                gen = ImageGenerator({"output_dir": str(PROJECT_ROOT / "output")})
                ref_prompt = ("严格保留参考图的人物、脸、姿态、服装和场景构图,"
                              "只按以下风格重新渲染,不要改变场景不要添加无关物体: " + prompt)
                r = gen.generate_from_image(ref_prompt, [str(tmp)],
                                            strength=req.ref_strength)
                path = r.get("result", {}).get("image_path")
                if not path:
                    raise RuntimeError(r.get("error", "参考图生成失败"))
                return PILImage.open(path).convert("RGB")
            image = await loop.run_in_executor(None, _ref_gen)
        else:
            image = await loop.run_in_executor(None, lambda: engine.generate_single(
                prompt=prompt, negative=negative,
                width=width, height=height, seed=req.seed))
        if image.mode != "RGBA": image = image.convert("RGBA")
        P(45, "出图完成")

        if req.use_aging:
            P(50, "做旧…")
            try:
                from services.aging_processor import AgingProcessor
                image = await loop.run_in_executor(None, lambda:
                    AgingProcessor(seed=req.seed).apply(
                        image.convert("RGB"), texture="xuan_paper",
                        strength=0.55).convert("RGBA"))
            except Exception as e:
                logger.warning(f"做旧失败: {e}")

        inscription_text = ""
        if req.use_inscription:
            P(58, "题词…")
            try:
                from services.inscription_generator import InscriptionGenerator
                def _gen():
                    ig = InscriptionGenerator(seed=req.seed)
                    lang = None if req.language == "auto" else req.language
                    text, _ = ig.generate(
                        theme=theme, format="auto", return_meta=True,
                        backend=req.engine if req.engine in ("agnes", "pollinations") else "auto",
                        category=req.category, language=lang)
                    return text
                inscription_text = await loop.run_in_executor(None, _gen)
                renderer = InscriptionRenderer()
                fs = max(24, int(min(width, height) * 0.045))
                image = renderer.render(image, inscription_text, font_size=fs,
                                        color=(45, 40, 35), position="top_right",
                                        margin=int(min(width, height) * 0.055),
                                        max_chars_per_col=8)
            except Exception as e:
                logger.warning(f"题词失败: {e}")

        if req.use_seal:
            P(70, "盖章…")
            try:
                from services.seal_generator import SealGenerator
                image = SealGenerator().apply_scheme(
                    image, ARTIST_NAME, scheme=req.seal_scheme, margin_ratio=0.05)
            except Exception as e:
                logger.warning(f"印章失败: {e}")

        if req.use_scroll:
            P(80, "装裱…")
            try:
                from services.scroll_composer import ScrollComposer
                image = await loop.run_in_executor(None, lambda:
                    ScrollComposer(seed=req.seed).compose(
                        image.convert("RGB"), composition=req.composition).convert("RGBA"))
            except Exception as e:
                logger.warning(f"装裱失败: {e}")

        if req.use_watermark:
            P(88, "水印…")
            try:
                from services.watermark import WatermarkProcessor
                image = WatermarkProcessor(seed=req.seed).add_subtle_watermark(
                    image, text=ARTIST_NAME, opacity=30, font_size=40,
                    angle=-30, spacing_x=180, spacing_y=180)
                if image.mode != "RGBA": image = image.convert("RGBA")
            except Exception as e:
                logger.warning(f"水印失败: {e}")

        P(95, "保存…")
        out_dir = PROJECT_ROOT / "output" / req.category
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = req.preset or "random"
        out_path = out_dir / f"{name}_{ts}.png"
        image.convert("RGB").save(out_path, quality=95)

        t["result"] = {
            "image_path": str(out_path),
            "prompt": prompt, "theme": theme,
            "inscription": inscription_text,
            "seed": req.seed, "category": req.category,
            "preset": req.preset or "random",
            "engine": req.engine, "composition": req.composition,
            "width": image.size[0], "height": image.size[1],
        }
        t["status"] = "done"; P(100, "完成")
        logger.info(f"[{tid[:8]}] 生图完成: {out_path}")

    except Exception as e:
        tb = traceback.format_exc()
        logger.error(f"[{tid[:8]}] 生图失败: {e}\n{tb}")
        t["status"] = "error"; t["error"] = str(e); t["traceback"] = tb


# ============================================================
# ---------- 鉴赏 ----------
# ============================================================

@app.get("/api/curate/dirs")
def curate_dirs():
    """列出 output/ 下所有含图片的目录"""
    out = PROJECT_ROOT / "output"
    dirs = []
    if out.exists():
        for d in sorted(out.rglob("*")):
            if d.is_dir():
                imgs = list(d.glob("*.png")) + list(d.glob("*.jpg")) + list(d.glob("*.jpeg"))
                if imgs:
                    dirs.append({
                        "path": str(d.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                        "count": len(imgs),
                    })
    return {"dirs": dirs}


class CurateRequest(BaseModel):
    image_dir: str
    title: Optional[str] = None
    generate_html: bool = True
    generate_docx: bool = True
    generate_pdf: bool = True
    generate_clipboard: bool = True
    max_images: int = 100


@app.post("/api/curate")
async def curate(req: CurateRequest):
    tid = _new_task(CURATE_TASKS, "curate")
    asyncio.create_task(_run_curate(tid, req))
    return {"task_id": tid}


@app.get("/api/curate/task/{task_id}")
def curate_status(task_id: str):
    return _task_response(CURATE_TASKS, task_id)


@app.get("/api/curate/download/{task_id}/{kind}")
def curate_download(task_id: str, kind: str):
    t = CURATE_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    r = t["result"]
    kind_map = {
        "md": ("md_path", "text/markdown", "article.md"),
        "html": ("html_path", "text/html", "article.html"),
        "docx": ("docx_path",
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 "article.docx"),
        "pdf": ("pdf_path", "application/pdf", "article.pdf"),
        "clipboard": ("clipboard_path", "text/html", "clipboard.html"),
    }
    if kind not in kind_map:
        raise HTTPException(400, "unknown kind")
    key, mime, fname = kind_map[kind]
    path = r.get(key)
    if not path or not Path(path).exists():
        raise HTTPException(404, f"{kind} not found")
    return FileResponse(path, media_type=mime, filename=fname)


async def _run_curate(tid: str, req: CurateRequest):
    t = CURATE_TASKS[tid]

    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg

    try:
        from skills.image_curator import ImageCurator

        t["status"] = "running"
        P(5, "初始化…")

        img_dir = Path(req.image_dir)
        if not img_dir.is_absolute():
            img_dir = PROJECT_ROOT / img_dir
        if not img_dir.exists():
            t["status"] = "error"; t["error"] = f"目录不存在: {img_dir}"; return

        P(10, "开始鉴赏（每张约 5-10 秒）…")
        loop = asyncio.get_event_loop()

        def _do():
            curator = ImageCurator({
                "generate_html": req.generate_html,
                "generate_docx": req.generate_docx,
                "generate_pdf": req.generate_pdf,
                "generate_clipboard": req.generate_clipboard,
                "max_images": req.max_images,
            })
            return curator.curate(str(img_dir), title=req.title or None)

        r = await loop.run_in_executor(None, _do)

        if r.get("status") != "success":
            t["status"] = "error"; t["error"] = r.get("error", "unknown"); return

        res = r["result"]
        t["result"] = {
            "md_path": res.get("article_path"),
            "html_path": res.get("html_path"),
            "docx_path": res.get("docx_path"),
            "pdf_path": res.get("pdf_path"),
            "clipboard_path": res.get("clipboard_path"),
            "article_dir": res.get("article_dir"),
            "title": res.get("title"),
            "image_count": res.get("image_count"),
        }
        t["status"] = "done"; P(100, "完成")
        logger.info(f"[{tid[:8]}] 鉴赏完成: {res.get('article_dir')}")

    except Exception as e:
        tb = traceback.format_exc()
        logger.error(f"[{tid[:8]}] 鉴赏失败: {e}\n{tb}")
        t["status"] = "error"; t["error"] = str(e); t["traceback"] = tb


# ============================================================
# ---------- 排版 ----------
# ============================================================

@app.get("/api/format/themes")
def format_themes():
    themes_dir = PROJECT_ROOT / "skills" / "wechat_formatter" / "themes"
    themes = sorted([f.stem for f in themes_dir.glob("*.json")])
    return {"themes": themes}


class FormatRequest(BaseModel):
    md_path: str
    theme: str = "newspaper"


@app.post("/api/format")
async def format_md(req: FormatRequest):
    tid = _new_task(FORMAT_TASKS, "format")
    asyncio.create_task(_run_format(tid, req))
    return {"task_id": tid}


@app.get("/api/format/task/{task_id}")
def format_status(task_id: str):
    return _task_response(FORMAT_TASKS, task_id)


@app.get("/api/format/download/{task_id}/{kind}")
def format_download(task_id: str, kind: str):
    t = FORMAT_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    r = t["result"]
    kind_map = {
        "article": ("article_path", "text/html", "article.html"),
        "preview": ("preview_path", "text/html", "preview.html"),
    }
    if kind not in kind_map:
        raise HTTPException(400, "unknown kind")
    key, mime, fname = kind_map[kind]
    path = r.get(key)
    if not path or not Path(path).exists():
        raise HTTPException(404, f"{kind} not found")
    return FileResponse(path, media_type=mime, filename=fname)


async def _run_format(tid: str, req: FormatRequest):
    t = FORMAT_TASKS[tid]

    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg

    try:
        from skills.wechat_formatter import WechatFormatter

        t["status"] = "running"
        P(20, "排版中…")

        md_path = Path(req.md_path)
        if not md_path.is_absolute():
            md_path = PROJECT_ROOT / md_path
        if not md_path.exists():
            t["status"] = "error"; t["error"] = f"文件不存在: {md_path}"; return

        loop = asyncio.get_event_loop()

        def _do():
            fmt = WechatFormatter()
            return fmt.format(str(md_path), theme=req.theme, open=False)

        r = await loop.run_in_executor(None, _do)

        if r.get("status") != "success":
            t["status"] = "error"; t["error"] = r.get("error", "unknown"); return

        res = r["result"]
        t["result"] = {
            "article_path": res.get("article_path"),
            "preview_path": res.get("preview_path"),
            "article_dir": res.get("article_dir"),
            "title": res.get("title"),
            "theme": res.get("theme"),
            "word_count": res.get("word_count"),
        }
        t["status"] = "done"; P(100, "完成")
        logger.info(f"[{tid[:8]}] 排版完成: {res.get('article_dir')}")

    except Exception as e:
        tb = traceback.format_exc()
        logger.error(f"[{tid[:8]}] 排版失败: {e}\n{tb}")
        t["status"] = "error"; t["error"] = str(e); t["traceback"] = tb


# ============================================================
# ---------- 一键流水线 ----------
# ============================================================

class PipelineRequest(BaseModel):
    # 生图
    category: str = "yokai"
    preset: Optional[str] = None
    engine: str = "pollinations"
    composition: str = "vertical"
    seed: Optional[int] = None
    count: int = 3        # 生成几张
    # 鉴赏
    do_curate: bool = True
    curate_title: Optional[str] = None
    # 排版
    do_format: bool = True
    theme: str = "newspaper"


@app.post("/api/pipeline")
async def pipeline(req: PipelineRequest):
    tid = _new_task(PIPELINE_TASKS, "pipeline")
    asyncio.create_task(_run_pipeline(tid, req))
    return {"task_id": tid}


@app.get("/api/pipeline/task/{task_id}")
def pipeline_status(task_id: str):
    return _task_response(PIPELINE_TASKS, task_id)


@app.get("/api/pipeline/download/{task_id}/{kind}")
def pipeline_download(task_id: str, kind: str):
    t = PIPELINE_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    r = t["result"]
    # kind 支持 md/docx/pdf/html/article/preview
    mapping = {
        "md": (r.get("md_path"), "text/markdown", "article.md"),
        "html": (r.get("html_path"), "text/html", "article.html"),
        "docx": (r.get("docx_path"),
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 "article.docx"),
        "pdf": (r.get("pdf_path"), "application/pdf", "article.pdf"),
        "clipboard": (r.get("clipboard_path"), "text/html", "clipboard.html"),
        "article": (r.get("article_path"), "text/html", "article.html"),
        "preview": (r.get("preview_path"), "text/html", "preview.html"),
    }
    if kind not in mapping:
        raise HTTPException(400, "unknown kind")
    path, mime, fname = mapping[kind]
    if not path or not Path(path).exists():
        raise HTTPException(404, f"{kind} not found")
    return FileResponse(path, media_type=mime, filename=fname)


async def _run_pipeline(tid: str, req: PipelineRequest):
    t = PIPELINE_TASKS[tid]

    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg

    try:
        t["status"] = "running"
        P(2, "开始流水线…")

        from core.prompt_builder import PromptBuilder
        from api_engines import create_engine
        from compose_artwork import (
            InscriptionRenderer, pick_size, theme_from_preset,
            load_config, ARTIST_NAME,
        )

        # ---------- 1. 生图 ----------
        # 输出目录
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = PROJECT_ROOT / "output" / "daily" / f"{ts}_images"
        out_dir.mkdir(parents=True, exist_ok=True)

        builder = PromptBuilder()
        engine = create_engine(req.engine, load_config())

        total = max(1, req.count)
        produced = []

        for i in range(total):
            P(int(2 + i * 45 / total), f"生图 {i+1}/{total}…")

            try:
                if req.preset:
                    prompt, detail = builder.compose_preset(
                        req.preset, category=req.category, return_detail=True)
                    theme = theme_from_preset(req.preset, req.category)
                else:
                    prompt, detail = builder.compose_random(return_detail=True)
                    theme = "通用"

                comp_map = {
                    "vertical": "vertical hanging scroll, kakemono",
                    "horizontal": "horizontal handscroll, emaki",
                    "byobu": "folding screen, byobu, multi-panel",
                    "fan": "round fan, circular composition",
                    "album": "square album leaf",
                }
                detail["composition"] = comp_map.get(req.composition, comp_map["vertical"])
                detail.pop("inscription", None)
                prompt = ", ".join(detail[k] for k in builder.LAYER_ORDER if detail.get(k))
                negative = builder.get_negative() + (
                    ", calligraphy, text, chinese characters, seal, stamp, signature, watermark")

                width, height = pick_size(detail)
                loop = asyncio.get_event_loop()
                image = await loop.run_in_executor(None, lambda: engine.generate_single(
                    prompt=prompt, negative=negative,
                    width=width, height=height, seed=req.seed))
                if image.mode != "RGBA": image = image.convert("RGBA")

                # 做旧
                try:
                    from services.aging_processor import AgingProcessor
                    image = await loop.run_in_executor(None, lambda:
                        AgingProcessor(seed=req.seed).apply(
                            image.convert("RGB"), texture="xuan_paper",
                            strength=0.55).convert("RGBA"))
                except Exception: pass

                # 题词
                try:
                    from services.inscription_generator import InscriptionGenerator
                    def _gen():
                        ig = InscriptionGenerator(seed=req.seed)
                        text, _ = ig.generate(
                            theme=theme, format="auto", return_meta=True,
                            backend=req.engine if req.engine in ("agnes", "pollinations") else "auto",
                            category=req.category, language=None)
                        return text
                    inscription_text = await loop.run_in_executor(None, _gen)
                    renderer = InscriptionRenderer()
                    fs = max(24, int(min(width, height) * 0.045))
                    image = renderer.render(image, inscription_text, font_size=fs,
                                            color=(45, 40, 35), position="top_right",
                                            margin=int(min(width, height) * 0.055),
                                            max_chars_per_col=8)
                except Exception: pass

                # 印章
                try:
                    from services.seal_generator import SealGenerator
                    image = SealGenerator().apply_scheme(
                        image, ARTIST_NAME, scheme="contrast", margin_ratio=0.05)
                except Exception: pass

                # 装裱
                try:
                    from services.scroll_composer import ScrollComposer
                    image = await loop.run_in_executor(None, lambda:
                        ScrollComposer(seed=req.seed).compose(
                            image.convert("RGB"), composition=req.composition).convert("RGBA"))
                except Exception: pass

                # 保存
                p = out_dir / f"作品{i+1:02d}.png"
                image.convert("RGB").save(p, quality=95)
                produced.append(str(p))

            except Exception as e:
                logger.warning(f"第 {i+1} 张失败: {e}")
                continue

        if not produced:
            t["status"] = "error"; t["error"] = "未生成任何图片"; return

        P(50, f"生图完成 {len(produced)}/{total}")

        result = {
            "image_dir": str(out_dir),
            "images": produced,
            "count": len(produced),
        }

        # ---------- 2. 鉴赏 ----------
        if req.do_curate:
            P(55, "鉴赏中…")
            try:
                from skills.image_curator import ImageCurator
                def _curate():
                    curator = ImageCurator({
                        "generate_html": True, "generate_docx": True,
                        "generate_pdf": True, "generate_clipboard": True,
                    })
                    return curator.curate(str(out_dir), title=req.curate_title or None)
                r = await loop.run_in_executor(None, _curate)
                if r.get("status") == "success":
                    res = r["result"]
                    result.update({
                        "md_path": res.get("article_path"),
                        "html_path": res.get("html_path"),
                        "docx_path": res.get("docx_path"),
                        "pdf_path": res.get("pdf_path"),
                        "clipboard_path": res.get("clipboard_path"),
                        "article_dir": res.get("article_dir"),
                    })
                    P(80, "鉴赏完成")
                else:
                    logger.warning(f"鉴赏失败: {r.get('error')}")
            except Exception as e:
                logger.warning(f"鉴赏异常: {e}")

        # ---------- 3. 排版 ----------
        if req.do_format and result.get("md_path"):
            P(85, "排版中…")
            try:
                from skills.wechat_formatter import WechatFormatter
                def _format():
                    fmt = WechatFormatter()
                    return fmt.format(result["md_path"], theme=req.theme, open=False)
                fr = await loop.run_in_executor(None, _format)
                if fr.get("status") == "success":
                    res = fr["result"]
                    result.update({
                        "article_path": res.get("article_path"),
                        "preview_path": res.get("preview_path"),
                        "wechat_dir": res.get("article_dir"),
                    })
                    P(98, "排版完成")
                else:
                    logger.warning(f"排版失败: {fr.get('error')}")
            except Exception as e:
                logger.warning(f"排版异常: {e}")

        t["result"] = result
        t["status"] = "done"; P(100, "全部完成")
        logger.info(f"[{tid[:8]}] 流水线完成")

    except Exception as e:
        tb = traceback.format_exc()
        logger.error(f"[{tid[:8]}] 流水线失败: {e}\n{tb}")
        t["status"] = "error"; t["error"] = str(e); t["traceback"] = tb


# ============================================================
# ---------- 浮世绘 ----------
# ============================================================

@app.get("/api/ukiyoe/dirs")
def ukiyoe_dirs():
    out = PROJECT_ROOT / "output"
    dirs = []
    if out.exists():
        for d in sorted(out.rglob("*")):
            if d.is_dir():
                imgs = list(d.glob("*.png")) + list(d.glob("*.jpg")) + list(d.glob("*.jpeg"))
                if imgs:
                    dirs.append({
                        "path": str(d.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                        "count": len(imgs),
                    })
    return {"dirs": dirs}


class UkiyoeRequest(BaseModel):
    image_dir: str
    engine: str = "pollinations"
    strength: float = 0.75
    seal_text: str = "東方藝術"
    max_images: int = 10


@app.post("/api/ukiyoe")
async def ukiyoe(req: UkiyoeRequest):
    tid = _new_task(UKIYOE_TASKS, "ukiyoe")
    asyncio.create_task(_run_ukiyoe(tid, req))
    return {"task_id": tid}


@app.get("/api/ukiyoe/task/{task_id}")
def ukiyoe_status(task_id: str):
    return _task_response(UKIYOE_TASKS, task_id)


async def _run_ukiyoe(tid: str, req: UkiyoeRequest):
    t = UKIYOE_TASKS[tid]

    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg

    try:
        from skills.ukiyoe_converter import UkiyoeConverter

        t["status"] = "running"
        P(5, "初始化…")

        img_dir = Path(req.image_dir)
        if not img_dir.is_absolute():
            img_dir = PROJECT_ROOT / img_dir
        if not img_dir.exists():
            t["status"] = "error"; t["error"] = f"目录不存在: {img_dir}"; return

        # 收集图片
        exts = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
        images = sorted([p for p in img_dir.iterdir()
                        if p.is_file() and p.suffix.lower() in exts])
        images = images[:req.max_images]
        if not images:
            t["status"] = "error"; t["error"] = "目录里没有图片"; return

        # 输出目录
        out_dir = img_dir.parent / f"{img_dir.name}_ukiyoe"
        out_dir.mkdir(parents=True, exist_ok=True)

        loop = asyncio.get_event_loop()
        produced = []

        for i, img_path in enumerate(images):
            P(int(10 + i * 80 / len(images)), f"转换 {i+1}/{len(images)}…")

            def _conv(p):
                conv = UkiyoeConverter()
                out_file = out_dir / f"{p.stem}_ukiyoe.png"
                return conv.convert(
                    image_path=str(p),
                    output_path=str(out_file),
                    engine_name=req.engine,
                    strength=req.strength,
                    seal_text=req.seal_text,
                )

            r = await loop.run_in_executor(None, _conv, img_path)
            if r.get("status") == "success":
                produced.append(r["result"]["output_path"])
            else:
                logger.warning(f"转换失败 {img_path.name}: {r.get('error')}")

        t["result"] = {
            "output_dir": str(out_dir),
            "images": produced,
            "count": len(produced),
            "total": len(images),
        }
        t["status"] = "done"; P(100, "完成")
        logger.info(f"[{tid[:8]}] 浮世绘完成: {len(produced)}/{len(images)}")

    except Exception as e:
        tb = traceback.format_exc()
        logger.error(f"[{tid[:8]}] 浮世绘失败: {e}\n{tb}")
        t["status"] = "error"; t["error"] = str(e); t["traceback"] = tb


@app.get("/api/ukiyoe/image/{task_id}")
def ukiyoe_image(task_id: str, idx: int = 0):
    """按索引返回转换后的某张图"""
    t = UKIYOE_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    images = t["result"]["images"]
    if idx < 0 or idx >= len(images):
        raise HTTPException(404, "index out of range")
    return FileResponse(images[idx], media_type="image/png")


# ============================================================
# ---------- 配置 ----------
# ============================================================

@app.get("/api/config")
def get_config():
    """
    读取 .env（严格脱敏）
    - 敏感字段（KEY/SECRET/TOKEN/PASSWORD）：只显示 "已配置" / "未配置"
    - URL 里带 token/key 参数：隐藏
    - 其他字段正常显示
    """
    SENSITIVE_KEYWORDS = (
        "KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD",
        "CREDENTIAL", "AUTH", "COOKIE", "SESSION",
    )

    env_path = PROJECT_ROOT / ".env"
    cfg = {}
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip()

            # 去掉引号
            if (v.startswith('"') and v.endswith('"')) or \
               (v.startswith("'") and v.endswith("'")):
                v = v[1:-1]

            key_upper = k.upper()

            # 敏感字段：只显示状态
            if any(kw in key_upper for kw in SENSITIVE_KEYWORDS):
                if v:
                    cfg[k] = f"***已配置（{len(v)} 字符）***"
                else:
                    cfg[k] = "（未配置）"
                continue

            # URL 带敏感参数
            if "URL" in key_upper and v:
                if any(kw in v.lower() for kw in ("token=", "key=", "secret=", "apikey=")):
                    cfg[k] = "***包含敏感参数的 URL 已隐藏***"
                    continue

            # 疑似密钥（长十六进制/随机串）
            if v and len(v) >= 24 and all(
                c in "0123456789abcdefABCDEF-_" for c in v
            ):
                cfg[k] = f"***疑似密钥（{len(v)} 字符）已隐藏***"
                continue

            cfg[k] = v

    # 排序：敏感字段放最后
    def sort_key(kv):
        k = kv[0].upper()
        is_sensitive = any(kw in k for kw in SENSITIVE_KEYWORDS)
        return (is_sensitive, k)

    sorted_cfg = dict(sorted(cfg.items(), key=sort_key))
    return {"config": sorted_cfg}


# 作品库 gallery 路由见下方递归版(旧一层版已删,避免遮蔽嵌套图)


# ============================================================
# ---------- 批量生成 ----------
# ============================================================

class BatchRequest(BaseModel):
    presets: List[str]
    category: str = "yokai"
    count_per_preset: int = 1
    engine: str = "pollinations"
    composition: str = "vertical"
    seed: Optional[int] = None
    use_scroll: bool = True
    use_aging: bool = True
    use_inscription: bool = True
    use_seal: bool = True
    use_watermark: bool = True
    seal_scheme: str = "contrast"
    language: str = "auto"


@app.post("/api/batch")
async def batch_generate(req: BatchRequest):
    if not req.presets:
        raise HTTPException(400, "presets 不能为空")
    if req.count_per_preset < 1 or req.count_per_preset > 5:
        raise HTTPException(400, "count_per_preset 必须在 1-5 之间")
    if len(req.presets) > 20:
        raise HTTPException(400, "一次最多 20 个预设")

    tid = _new_task(BATCH_TASKS, "batch")
    BATCH_TASKS[tid]["total"] = len(req.presets) * req.count_per_preset
    BATCH_TASKS[tid]["done"] = 0
    asyncio.create_task(_run_batch(tid, req))
    return {"task_id": tid}


@app.get("/api/batch/task/{task_id}")
def batch_status(task_id: str):
    if task_id not in BATCH_TASKS:
        raise HTTPException(404, "task not found")
    t = BATCH_TASKS[task_id]
    return {
        "status": t["status"],
        "progress": t["progress"],
        "message": t["message"],
        "error": t.get("error"),
        "result": t["result"],
        "total": t.get("total", 0),
        "done": t.get("done", 0),
    }


@app.get("/api/batch/image/{task_id}/{idx}")
def batch_image(task_id: str, idx: int):
    t = BATCH_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    images = t["result"]["images"]
    if idx < 0 or idx >= len(images):
        raise HTTPException(404, "index out of range")
    return FileResponse(images[idx]["path"], media_type="image/png")


async def _run_batch(tid: str, req: BatchRequest):
    t = BATCH_TASKS[tid]

    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg

    try:
        from core.prompt_builder import PromptBuilder
        from api_engines import create_engine
        from compose_artwork import (
            InscriptionRenderer, pick_size, theme_from_preset,
            load_config, ARTIST_NAME,
        )

        t["status"] = "running"
        total = t["total"]
        P(1, f"准备中…（共 {total} 张）")

        builder = PromptBuilder()
        engine = create_engine(req.engine, load_config())
        loop = asyncio.get_event_loop()

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = PROJECT_ROOT / "output" / req.category / f"batch_{ts}"
        out_dir.mkdir(parents=True, exist_ok=True)

        produced = []
        done = 0
        errors = []

        for preset in req.presets:
            for i in range(req.count_per_preset):
                try:
                    progress = int(5 + done * 90 / total)
                    P(progress, f"{preset} ({done+1}/{total})")

                    prompt, detail = builder.compose_preset(
                        preset, category=req.category, return_detail=True)
                    theme = theme_from_preset(preset, req.category)

                    comp_map = {
                        "vertical": "vertical hanging scroll, kakemono",
                        "horizontal": "horizontal handscroll, emaki",
                        "byobu": "folding screen, byobu, multi-panel",
                        "fan": "round fan, circular composition",
                        "album": "square album leaf",
                    }
                    detail["composition"] = comp_map.get(
                        req.composition, comp_map["vertical"])
                    detail.pop("inscription", None)
                    full_prompt = ", ".join(
                        detail[k] for k in builder.LAYER_ORDER if detail.get(k))

                    negative = builder.get_negative() + (
                        ", calligraphy, text, chinese characters, japanese text, "
                        "kanji, kana, seal, stamp, signature, inscription, "
                        "poem text, red seal, watermark, logo, letters, words")

                    width, height = pick_size(detail)

                    image = await loop.run_in_executor(None, lambda:
                        engine.generate_single(
                            prompt=full_prompt, negative=negative,
                            width=width, height=height, seed=req.seed))

                    if image.mode != "RGBA":
                        image = image.convert("RGBA")

                    if req.use_aging:
                        try:
                            from services.aging_processor import AgingProcessor
                            image = await loop.run_in_executor(None, lambda:
                                AgingProcessor(seed=req.seed).apply(
                                    image.convert("RGB"),
                                    texture="xuan_paper",
                                    strength=0.55).convert("RGBA"))
                        except Exception:
                            pass

                    if req.use_inscription:
                        try:
                            from services.inscription_generator import InscriptionGenerator
                            def _gen():
                                ig = InscriptionGenerator(seed=req.seed)
                                lang = None if req.language == "auto" else req.language
                                text, _ = ig.generate(
                                    theme=theme, format="auto", return_meta=True,
                                    backend=req.engine
                                    if req.engine in ("agnes", "pollinations")
                                    else "auto",
                                    category=req.category, language=lang)
                                return text
                            inscription_text = await loop.run_in_executor(None, _gen)
                            renderer = InscriptionRenderer()
                            fs = max(24, int(min(width, height) * 0.045))
                            image = renderer.render(
                                image, inscription_text, font_size=fs,
                                color=(45, 40, 35), position="top_right",
                                margin=int(min(width, height) * 0.055),
                                max_chars_per_col=8)
                        except Exception:
                            pass

                    if req.use_seal:
                        try:
                            from services.seal_generator import SealGenerator
                            image = SealGenerator().apply_scheme(
                                image, ARTIST_NAME, scheme=req.seal_scheme,
                                margin_ratio=0.05)
                        except Exception:
                            pass

                    if req.use_scroll:
                        try:
                            from services.scroll_composer import ScrollComposer
                            image = await loop.run_in_executor(None, lambda:
                                ScrollComposer(seed=req.seed).compose(
                                    image.convert("RGB"),
                                    composition=req.composition).convert("RGBA"))
                        except Exception:
                            pass

                    if req.use_watermark:
                        try:
                            from services.watermark import WatermarkProcessor
                            image = WatermarkProcessor(seed=req.seed).add_subtle_watermark(
                                image, text=ARTIST_NAME, opacity=30,
                                font_size=40, angle=-30,
                                spacing_x=180, spacing_y=180)
                            if image.mode != "RGBA":
                                image = image.convert("RGBA")
                        except Exception:
                            pass

                    name = f"{preset}_{i+1:02d}"
                    out_path = out_dir / f"{name}.png"
                    image.convert("RGB").save(out_path, quality=95)

                    produced.append({
                        "path": str(out_path),
                        "preset": preset,
                        "index": i,
                        "theme": theme,
                    })

                except Exception as e:
                    err_msg = str(e)
                    # 简化常见错误
                    if "402" in err_msg or "Insufficient balance" in err_msg:
                        err_msg = "余额不足"
                    elif "401" in err_msg or "Unauthorized" in err_msg:
                        err_msg = "API Key 无效"
                    elif "429" in err_msg or "rate limit" in err_msg.lower():
                        err_msg = "限流"
                    elif "timeout" in err_msg.lower():
                        err_msg = "超时"
                    else:
                        err_msg = err_msg[:60]

                    logger.warning(f"[{tid[:8]}] {preset} #{i+1} 失败: {e}")
                    errors.append(f"{preset} #{i+1}: {err_msg}")

                done += 1
                t["done"] = done

        t["result"] = {
            "output_dir": str(out_dir),
            "category": req.category,
            "images": produced,
            "count": len(produced),
            "total": total,
            "errors": errors,
        }
        t["status"] = "done"
        P(100, f"完成 {len(produced)}/{total}")
        logger.info(f"[{tid[:8]}] 批量生成完成: {len(produced)}/{total}")

    except Exception as e:
        tb = traceback.format_exc()
        logger.error(f"[{tid[:8]}] 批量失败: {e}\n{tb}")
        t["status"] = "error"
        t["error"] = str(e)
        t["traceback"] = tb


# ============================================================
# ---------- 作品库 ----------
# ============================================================

@app.get("/api/gallery")
def gallery_list(category: str = "", limit: int = 200):
    out = PROJECT_ROOT / "output"
    if not out.exists():
        return {"items": [], "total": 0, "categories": []}

    exts = {".png", ".jpg", ".jpeg", ".webp"}
    items = []
    categories_set = set()

    for cat_dir in sorted(out.iterdir()):
        if not cat_dir.is_dir():
            continue
        cat_name = cat_dir.name
        if cat_name in ("articles", "wechat", "daily", "tmp", "seals", "videos"):
            continue

        for p in cat_dir.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in exts:
                continue
            if category and cat_name != category:
                continue

            categories_set.add(cat_name)
            stat = p.stat()
            rel = p.relative_to(PROJECT_ROOT / "output")

            items.append({
                "name": p.name,
                "category": cat_name,
                "rel": str(rel).replace("\\", "/"),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "created": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })

    items.sort(key=lambda x: x["mtime"], reverse=True)
    items = items[:limit]

    global _GALLERY_CACHE
    _GALLERY_CACHE = items
    for i, it in enumerate(items):
        it["id"] = i

    return {
        "items": items,
        "total": len(items),
        "categories": sorted(categories_set),
    }


@app.get("/api/gallery/file/{idx}")
def gallery_file(idx: int):
    if idx < 0 or idx >= len(_GALLERY_CACHE):
        raise HTTPException(404, "index out of range")
    it = _GALLERY_CACHE[idx]
    path = PROJECT_ROOT / "output" / it["rel"]
    if not path.exists():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type="image/png", filename=it["name"])


@app.get("/api/gallery/download/{idx}")
def gallery_download(idx: int):
    return gallery_file(idx)
    

# ============================================================
# ---------- 女主生成 ----------
# ============================================================

HEROINE_TASKS: dict = {}
SKILL_TASKS: dict = {}
class SkillRequest(BaseModel):
    skill: str
    image: Optional[str] = None
    prompt: str = ""
@app.get("/api/skills")
async def list_skills():
    root = PROJECT_ROOT / "skills"
    return {"skills": sorted(d.name for d in root.iterdir() if d.is_dir() and (d/"skill.py").exists())}
@app.post("/api/skills/run")
async def run_skill(req: SkillRequest):
    tid = _new_task(SKILL_TASKS, "skill")
    asyncio.create_task(_run_skill(tid, req))
    return {"task_id": tid}
@app.get("/api/skills/task/{task_id}")
async def skill_task(task_id: str):
    return _task_response(SKILL_TASKS, task_id)
async def _run_skill(tid, req):
    t = SKILL_TASKS[tid]
    try:
        import base64 as _b64
        kwargs = {"prompt": req.prompt}
        if req.image:
            raw = _b64.b64decode(req.image.split(",",1)[-1])
            import hashlib; h=hashlib.md5(raw).hexdigest()[:12]
            p = PROJECT_ROOT / "output" / "input" / f"_skill_{h}.png"; p.parent.mkdir(parents=True,exist_ok=True)
            if not p.exists(): p.write_bytes(raw)
            kwargs.update(image_path=str(p), input_path=str(p), image=str(p))
        from markflow.cli.commands import execute_skill
        r = await asyncio.to_thread(execute_skill, req.skill, **kwargs)
        t["result"] = str(r)[:2000]; t["status"] = "done"; t["progress"] = 100; t["message"] = "完成"
    except Exception as e:
        t["status"] = "error"; t["result"] = str(e); t["message"] = "失败"


# Web 支持的生成 mode(manga 走 scripts/heroine_manga.py 子进程/计划任务,
# 不在此静默回退到 daily)
HEROINE_MODES = ("daily", "painting", "pose", "portrait")

def _resolver():
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import character_resolver as cr
    return cr

@app.get("/api/characters")
def list_characters():
    """可用人物:name/label/status + 各 mode 今日输出目录(相对路径)。"""
    cr = _resolver()
    items = []
    for name in cr.available_characters(PROJECT_ROOT):
        try:
            profile = cr.resolve_character(name, root=PROJECT_ROOT)
        except Exception as e:
            items.append({"name": name, "label": name, "status": "error",
                          "error": str(e), "output_dirs": {}})
            continue
        output_dirs = {}
        for mode in cr.OUTPUT_MODES:
            d = cr.output_dir(profile, mode, root=PROJECT_ROOT)
            output_dirs[mode] = str(d.relative_to(PROJECT_ROOT)).replace("\\", "/")
        items.append({"name": profile.name, "label": profile.label,
                      "status": profile.status, "output_dirs": output_dirs})
    return {"characters": items, "modes": list(HEROINE_MODES)}


# 自定义短场景扩写:短词(如「骑行」)在图生图里太弱,会被参考图的
# 坐姿/椅子/灰背景压过。扩写成含动作、环境、构图、光线与明确排除项
# 的完整场景描述,再配合降低 strength 与脸部裁剪参考图。
_CUSTOM_SCENE_EXPANSIONS = (
    (("骑行", "骑车", "自行车", "单车", "cycling", "bicycle"),
     "户外河边自行车道上正在骑行,她骑在一辆完整清晰的自行车上,"
     "双手握住车把,双脚踩在脚踏上蹬踏前行,身体随骑行自然前倾,"
     "自行车车轮、车架和把手完整入镜,背景是河面、绿树和远山,"
     "自然日光,动态抓拍,全身构图。明确不要椅子、不要影棚、"
     "不要灰色背景、不要办公室坐姿、不要站着摆拍"),
    (("跑步", "晨跑", "慢跑", "running", "jogging"),
     "户外公园步道上正在跑步,双臂自然摆动,双脚离地呈跑步动态,"
     "背景是绿树和湖面,清晨自然光,全身动态抓拍。"
     "明确不要椅子、不要影棚、不要灰色背景、不要站着摆拍"),
    (("游泳", "泳池", "swimming"),
     "户外泳池中正在游泳,身体在水面中呈游泳动作,水花自然,"
     "背景是蓝色泳池和遮阳伞,明亮自然光,动态抓拍。"
     "明确不要椅子、不要影棚、不要灰色背景"),
    (("瑜伽", "yoga"),
     "明亮瑜伽教室或户外草坪上正在做瑜伽动作,姿态舒展标准,"
     "瑜伽垫完整入镜,柔和自然光,全身构图。"
     "明确不要椅子、不要影棚灰背景、不要办公室"),
    (("登山", "爬山", "徒步", "hiking"),
     "山间步道上正在徒步登山,背着小背包迈步上行,"
     "背景是山峦、松林和云海,自然日光,全身构图。"
     "明确不要椅子、不要影棚、不要灰色背景"),
    (("海边", "沙滩", "海滩", "beach"),
     "海边沙滩上赤脚沿水线行走,海浪轻拍脚边,海风吹动发丝,"
     "背景是海面与天空,自然日光,全身构图。"
     "明确不要椅子、不要影棚、不要灰色背景"),
    (("咖啡", "咖啡馆", "cafe"),
     "温馨咖啡馆里坐在窗边小桌旁,手边有咖啡杯,窗外街道虚化,"
     "暖色自然光,半身构图。明确不要影棚灰背景、不要办公室"),
    (("办公室", "办公", "office"),
     "现代办公室落地窗前站立,背景是办公桌与城市窗景,"
     "明亮自然光,全身构图。明确不要影棚灰背景"),
    (("厨房", "做饭", "烹饪", "kitchen"),
     "明亮家庭厨房里正在做饭,手持锅铲,灶台与食材完整入镜,"
     "暖色自然光,半身构图。明确不要影棚灰背景"),
    (("滑雪", "skiing"),
     "雪山滑雪场雪道上正在滑雪,双手持雪杖,雪板溅起雪花,"
     "背景是雪山与松林,明亮自然光,全身动态抓拍。"
     "明确不要椅子、不要影棚、不要灰色背景"),
    (("跳舞", "舞蹈", "芭蕾", "dancing", "ballet"),
     "明亮舞蹈教室里正在起舞,手臂舒展,裙摆随动作飘动,"
     "落地镜与木地板入镜,柔和自然光,全身动态构图。"
     "明确不要椅子、不要影棚灰背景"),
    (("打球", "网球", "羽毛球", "篮球", "tennis"),
     "户外球场上正在运动击球,动作舒展有力,球拍与球完整入镜,"
     "背景是球网与绿树,自然日光,全身动态抓拍。"
     "明确不要椅子、不要影棚、不要灰色背景"),
)

def _expand_custom_scene(scene: str) -> str:
    """短场景词扩写为详细描述;长描述保留原文并补构图与排除项。"""
    text = (scene or "").strip()
    if not text:
        return text
    low = text.lower()
    # 仅短场景词走关键词扩写;长描述已有细节,扩写会改掉用户的时间/
    # 光线等设定(如夜景被扩成日光),只在下方补排除项
    if len(text) <= 18:
        for keywords, expanded in _CUSTOM_SCENE_EXPANSIONS:
            if any(k in low for k in keywords):
                # 用户原文在前保留意图,扩写紧随其后强化动作与环境
                return f"{text}:{expanded}"
    if len(text) <= 18:
        return (f"{text},场景环境完整清晰入镜,她正在该场景中自然活动,"
                f"动作与场景一致,背景细节丰富真实,自然光线,"
                f"全身或中景构图,真实生活照片。明确不要影棚、"
                f"不要纯灰色背景、不要无关的椅子坐姿摆拍")
    # 长描述:不改写,只补排除项(用户明确要影棚/椅子/办公室时不排除)
    extra = ""
    if not any(w in text for w in ("影棚", "灰背景", "灰色背景")):
        extra += "。不要影棚纯灰背景"
    if not any(w in text for w in ("椅子", "坐姿", "办公室")):
        extra += ",不要无关的椅子坐姿摆拍"
    return text + extra

def _custom_strength(requested: float, has_scene: bool) -> float:
    """自定义时压低 strength,避免参考图姿态/背景锁死画面。

    strength 越低越像参考图;0.6 会把坐姿椅子灰背景一起锁住。
    自定义场景上限 0.45,只指定服装上限 0.5。
    """
    cap = 0.45 if has_scene else 0.5
    return min(float(requested), cap)

def _face_crop_ref(ref_path, out_dir) -> str:
    """裁剪参考图上部中央脸部区域,去掉椅子/背景对生成的牵引。

    无人脸检测依赖的保守裁剪:横向中央 62%、纵向顶部 52%。
    裁剪失败时明确打印并回退原图,不静默吞错。
    """
    from PIL import Image
    src = Path(ref_path)
    try:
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
    except Exception as e:
        logger.warning(f"脸部裁剪失败,回退原参考图 {src}: {e}")
        return str(src)

class HeroineRequest(BaseModel):
    character: str = "heroine"  # 人物名(/api/characters),none=不锁人物
    mode: str = "daily"         # daily / painting / pose / portrait
    category: str = ""          # 空=随机类别
    source: str = "mix"         # life / preset / mix
    count: int = 4
    strength: float = 0.6
    scene: str = ""
    outfit: str = ""
    template: str = "auto"      # auto=自动随机 / 分类名 / 空=不用模板
    seed: int = 0               # 0=每次随机(避开近期历史);指定数值可复现

@app.post("/api/heroine")
async def heroine(req: HeroineRequest):
    cr = _resolver()
    if req.mode == "manga":
        raise HTTPException(400, "mode=manga 不走 Web 生成,请用 "
                            "python scripts/heroine_manga.py --character "
                            f"{req.character or 'heroine'} --character2 male")
    if req.mode not in HEROINE_MODES:
        raise HTTPException(400, f"未知 mode: {req.mode!r},"
                            f"可用: {', '.join(HEROINE_MODES)}")
    try:
        profile = cr.resolve_character(req.character or "heroine",
                                       root=PROJECT_ROOT)
    except ValueError as e:
        raise HTTPException(400, str(e))
    req.character = profile.name
    tid = _new_task(HEROINE_TASKS, "heroine")
    asyncio.create_task(_run_heroine(tid, req))
    out = cr.output_dir(profile, req.mode, root=PROJECT_ROOT)
    return {"task_id": tid, "character": profile.name, "mode": req.mode,
            "output_dir": str(out)}

@app.get("/api/heroine/task/{task_id}")
def heroine_status(task_id: str):
    return _task_response(HEROINE_TASKS, task_id)

@app.get("/api/heroine/file/{task_id}/{idx}")
def heroine_file(task_id: str, idx: int):
    t = HEROINE_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    imgs = t["result"]["images"]
    if idx < 0 or idx >= len(imgs):
        raise HTTPException(404, "index out of range")
    path = Path(imgs[idx]["path"])
    if not path.exists():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type="image/png", filename=path.name)

async def _run_heroine(tid: str, req: HeroineRequest):
    t = HEROINE_TASKS[tid]
    def P(p, msg=""):
        t["progress"] = p
        if msg: t["message"] = msg
    try:
        t["status"] = "running"
        P(3, "准备中…")
        def _do():
            import random
            import time as _time
            sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
            import heroine_daily as hd
            from character_resolver import (build_solo_prompt, output_dir,
                                            resolve_character, select_refs)
            from scene_history import (load_history, recent_categories,
                                       save_history)
            from skills.image_generator.skill import ImageGenerator
            profile = resolve_character(req.character or "heroine",
                                        root=PROJECT_ROOT)
            if req.mode not in HEROINE_MODES:
                raise ValueError(f"未知 mode: {req.mode!r}")
            if req.category and req.category not in hd.LIFE:
                raise ValueError(f"未知 category: {req.category!r},"
                                 f"可用: {', '.join(hd.LIFE)}")
            mode = req.mode
            out = output_dir(profile, mode, root=PROJECT_ROOT)
            out.mkdir(parents=True, exist_ok=True)
            gen = ImageGenerator({"output_dir": str(out)})
            # 与 CLI 同步:每次随机种子(可指定复现)+ 近期历史去重
            seed = req.seed or (_time.time_ns() % 2_000_000_000)
            rng = random.Random(seed)
            logger.info(f"heroine seed={seed} character={profile.name} mode={mode}")
            history_path = out.parent / ".scene_history.json"
            history = load_history(history_path)
            new_keys = []
            count = max(1, min(req.count, 12))
            custom_scene = (req.scene or "").strip()
            custom_outfit = (req.outfit or "").strip()
            is_custom = bool(custom_scene or custom_outfit)
            expanded_scene = _expand_custom_scene(custom_scene)
            if custom_scene:
                # 自定义按 count 生成:扩写后场景/服装不变,仅机位构图微变化。
                # 机位词不得引入与场景矛盾的姿态(如坐姿休息/半身近景
                # 会把骑行拉回椅子影棚),只变镜头位置与景别。
                variants = ["侧前方全身机位,环境完整入镜",
                            "正面偏侧全身机位,自然看向镜头",
                            "侧面全身动态抓拍机位",
                            "三分之二侧脸全身机位,背景清晰",
                            "稍低角度全身机位,线条修长",
                            "远景全身机位,场景氛围突出",
                            "近距离陪伴视角全身机位,如同站在她身旁",
                            "背面回眸全身机位,脸部清晰,场景动作不变"]
                picks = [("自定义",
                          f"{expanded_scene}。{variants[i % len(variants)]}",
                          custom_outfit or "日常修身服装")
                         for i in range(count)]
            elif mode == "painting":
                import heroine_painting as hp
                avoid_schools = {k.split("|")[1] for k in history
                                 if k.startswith("painting|") and "|" in k}
                picks, seen = [], set()
                while len(picks) < count:
                    item = hp.pick_painting(
                        rng, avoid_schools=avoid_schools | seen)
                    if item[0] not in seen:
                        seen.add(item[0]); picks.append(item)
                        new_keys.append(f"painting|{item[0]}")
            else:
                # daily / pose / portrait 共用优化后场景池:
                # preset 占比 35%、避开近期组合与最近3类别、批次内类别不重复
                presets = hd.load_presets() if req.source != "life" else []
                picks, seen, used_cats = [], set(), set()
                avoid_cats = (recent_categories(history, 3)
                              if not req.category else set())
                tries = 0
                while len(picks) < count and tries < count * 80:
                    tries += 1
                    if presets and (req.source == "preset"
                                    or rng.random() < 0.35):
                        item = hd.pick_preset(rng, presets)
                        key = f"preset|{item[0]}|{item[1][:40]}"
                        cat = item[0]
                    else:
                        cat, scene, outfit, key = hd.pick_with_key(
                            rng, req.category,
                            avoid_keys=set(history) | set(new_keys),
                            avoid_cats=((avoid_cats | used_cats)
                                        if not req.category else set()))
                        item = (cat, scene, outfit)
                    if item in seen or key in history:
                        continue
                    if (not req.category and cat in used_cats
                            and len(used_cats) < len(hd.LIFE)):
                        continue
                    seen.add(item); used_cats.add(cat)
                    picks.append(item); new_keys.append(key)
            if custom_outfit and not custom_scene:
                picks = [(cat, scene, custom_outfit) for cat, scene, _ in picks]
            # 姿态/风格模板:无放回抽取,近期用过的排最后(与 heroine_pose 同步)
            # 自定义时禁用模板图:模板场景/服装会覆盖用户指定内容
            tpl_queue = []
            if req.template and mode in ("daily", "pose") and not is_custom:
                base = PROJECT_ROOT / "assets" / "templates" / "style"
                pool = sorted(base.rglob("*.png")) if base.exists() else []
                if req.template != "auto":
                    pool = [f for f in pool if req.template in str(f)] or pool
                if mode == "pose" and req.template == "auto":
                    pose_base = PROJECT_ROOT / "assets" / "poses"
                    if pose_base.exists():
                        pool += sorted(
                            p for p in pose_base.glob("*")
                            if p.suffix.lower()
                            in (".png", ".jpg", ".jpeg", ".webp"))
                shuffled = pool[:]; rng.shuffle(shuffled)
                tpl_queue = ([x for x in shuffled
                              if f"pose|{x.name}" not in history]
                             + [x for x in shuffled
                                if f"pose|{x.name}" in history])
                new_keys += [f"pose|{tpl_queue[i % len(tpl_queue)].name}"
                             for i in range(len(picks))] if tpl_queue else []
            if new_keys:
                save_history(history_path, history + new_keys)
            images = []
            for i, (cat, scene, outfit) in enumerate(picks):
                P(int(5 + 90 * i / len(picks)),
                  f"生成 {i+1}/{len(picks)} [{profile.name}/{mode} {cat}]")
                outfit = outfit or "与场景搭配的服装"
                tpl = (tpl_queue[i % len(tpl_queue)]
                       if tpl_queue else None)
                if mode == "pose" and tpl is None:
                    raise RuntimeError("mode=pose 需要模板姿态图,"
                                       "assets/templates/style 为空或 template 为空")
                if is_custom:
                    # 指定场景/服装最高优先级:prompt 首尾重复,只传1张脸参考图
                    solo = ("exactly one person in the frame, solo portrait, "
                            "no second person, no clone, no twin, "
                            "no duplicate person. 画面中只能有一个人。")
                    outfit_text = outfit
                    if any(w in outfit_text for w in ("性感", "紧身")):
                        outfit_text += ",合体修身、优雅得体、美而不色情"
                    priority = (f"最高优先级指定内容,必须原样呈现:"
                                f"场景是「{expanded_scene or scene}」,"
                                f"服装是「{outfit_text}」。"
                                f"参考图只用于锁定她的脸,不要复制参考图的"
                                f"姿态、椅子、服装和背景。"
                                f"不要改成其他场景或服装,不要泳池泳装。")
                    prompt = (solo + priority
                              + build_solo_prompt(profile, scene=scene,
                                                  outfit=outfit_text)
                              + priority + solo)
                    eff_strength = _custom_strength(
                        req.strength, bool(custom_scene))
                    logger.info(
                        f"custom scene={custom_scene!r} "
                        f"expanded={expanded_scene[:60]!r} "
                        f"strength {req.strength}->{eff_strength}")
                    if profile.is_none:
                        r = gen.generate(prompt)
                    else:
                        refs = select_refs(profile, scene=scene,
                                           outfit=outfit, count=1)
                        # 只传脸部裁剪图:整图会把坐姿/椅子/灰背景锁进画面
                        images_in = [_face_crop_ref(refs[0], out)]
                        r = gen.generate_from_image(
                            prompt, images_in, strength=eff_strength)
                elif tpl:
                    # 单人只传1张图:模板图里已有人,再加脸参考图会被模型
                    # 拼成两个人(克隆)。女主模板本身就是女主,只传模板;
                    # 其他人物只传1张脸参考,模板仅取姿态文字描述。
                    solo = ("exactly one person in the frame, solo portrait, "
                            "no second person, no clone, no twin, "
                            "no duplicate person. 画面中只能有一个人。")
                    if profile.name == "heroine":
                        images_in = [str(tpl)]
                        prompt = (solo + "参考图中的同一位女性,保持她的脸型五官"
                                  "与姿态构图,换成新场景服装。"
                                  + build_solo_prompt(profile, scene=scene,
                                                      outfit=outfit)
                                  + solo)
                    elif profile.is_none:
                        images_in = []
                        prompt = solo + build_solo_prompt(
                            profile, scene=f"{tpl.stem}姿态,{scene}",
                            outfit=outfit) + solo
                    else:
                        images_in = [str(x) for x in select_refs(
                            profile, scene=scene, outfit=outfit, count=1)]
                        prompt = (solo + build_solo_prompt(
                            profile, scene=f"{tpl.stem}姿态,{scene}",
                            outfit=outfit) + solo)
                    if images_in:
                        r = gen.generate_from_image(
                            prompt, images_in, strength=req.strength)
                    else:
                        r = gen.generate_portrait(
                            f"{tpl.stem}姿态,{scene}", outfit,
                            strength=req.strength, character=profile.name)
                    cat = f"{cat}·模板:{tpl.stem}"
                else:
                    r = gen.generate_portrait(scene, outfit,
                                              strength=req.strength,
                                              character=profile.name)
                path = r.get("result", {}).get("image_path") if isinstance(r, dict) else None
                if path:
                    images.append({"path": path, "category": cat,
                                   "scene": scene, "outfit": outfit})
            return {"images": images, "output_dir": str(out),
                    "character": profile.name, "mode": mode, "seed": seed}
        t["result"] = await asyncio.to_thread(_do)
        t["status"] = "done"
        P(100, f"完成 {len(t['result']['images'])} 张")
    except Exception as e:
        logger.error(f"heroine 失败: {e}\n{traceback.format_exc()}")
        t["status"] = "error"
        t["error"] = str(e)

# ============================================================
# 静态文件（放最后！）
# ============================================================

STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")