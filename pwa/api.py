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
import json
import re
import os
import secrets
import sys
import tempfile
import uuid
import logging
import traceback
import threading
import time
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

class _ConnResetNoiseFilter(logging.Filter):
    """隧道/手机断开的 WinError 10054 是正常断连,不刷屏 traceback。"""
    def filter(self, record):
        msg = record.getMessage()
        if "ConnectionResetError" in msg or "WinError 10054" in msg \
                or "_call_connection_lost" in msg:
            return False
        exc = record.exc_info[1] if record.exc_info else None
        if isinstance(exc, ConnectionResetError):
            return False
        return True

for _h in logging.getLogger().handlers:
    _h.addFilter(_ConnResetNoiseFilter())
logging.getLogger("asyncio").addFilter(_ConnResetNoiseFilter())

def _install_conn_reset_handler():
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _prev = loop.get_exception_handler()
    def _handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, ConnectionResetError) or \
                "10054" in str(context.get("message", "")):
            return  # 客户端断连,静默
        if _prev:
            _prev(loop, context)
        else:
            loop.default_exception_handler(context)
    loop.set_exception_handler(_handler)

BUILD_ID = "20261231-submit37"

# 引擎规则(2026-12-31 用户决定):文生图可选 API,图生图固定 Agnes。
TEXT_ENGINES = ("agnes", "pollinations", "bigmodel", "cloudflare")
_ENGINE_ALIASES = {"zhipu": "bigmodel", "glm": "bigmodel",
                   "cogview": "bigmodel", "cf": "cloudflare",
                   "workers_ai": "cloudflare", "flux": "cloudflare"}

def _norm_engine(name, default="agnes"):
    n = str(name or "").strip().lower()
    return _ENGINE_ALIASES.get(n, n) or default

def _validate_text_engine(name):
    """文生图引擎白名单校验,返回规范名;非法抛 ValueError(端点转 400)。"""
    n = _norm_engine(name)
    if n not in TEXT_ENGINES:
        raise ValueError(
            f"文生图 engine 须为 {'/'.join(TEXT_ENGINES)},收到 {name!r}")
    return n

def _resolve_image_engine(requested, has_reference):
    """按规则定实际引擎,返回 (actual, warning|None)。

    有参考图/输入图=图生图,固定 Agnes:选了其他引擎不忽略参考图、
    不静默换,而是改 Agnes 并给警告,结果回显实际引擎。
    无参考图=文生图,四引擎可选,非法值抛 ValueError。
    """
    req = _validate_text_engine(requested)
    if has_reference and req != "agnes":
        return "agnes", (f"图生图固定 Agnes:已忽略所选 {req},"
                         "实际引擎 agnes(参考图保留)")
    return req, None

# ============================================================
# 统一敏感过滤门(submit34 第2层 PWA 入口,core/safety.py 单一入口)
# ============================================================
def _safety_dict(info=None, hit_count=None):
    """把 gate info/settings 展平成响应 safety 字段(hits 保持 int 兼容漫画前端)。"""
    try:
        from core.safety import format_safety_status, get_safety_settings
        settings = (info or {}).get("settings") or get_safety_settings()
        status = (info or {}).get("status") or format_safety_status(settings)
    except Exception as e:  # fail-closed 的状态回显:不假装已过滤
        settings = {"safe_mode": True, "enable_safety_check": True,
                    "allow_art_nude": False, "effective": True,
                    "label": "过滤生效", "source": "fallback",
                    "warning": f"安全设置读取失败: {e}"}
        status = ("SAFE_MODE=true · ENABLE_SAFETY_CHECK=true · "
                  "ALLOW_ART_NUDE=false · 过滤生效（" + settings["warning"] + "）")
    if hit_count is None:
        hit_count = (info or {}).get("hit_count", 0)
    try:
        hit_count = int(hit_count or 0)
    except Exception:
        hit_count = len(hit_count) if isinstance(hit_count, (list, tuple)) else 0
    return {
        "safe_mode": bool(settings.get("safe_mode", True)),
        "enable_safety_check": bool(settings.get("enable_safety_check", True)),
        "allow_art_nude": bool(settings.get("allow_art_nude", False)),
        "effective": bool(settings.get("effective", True)),
        "label": settings.get("label") or ("过滤生效" if settings.get("effective", True) else "过滤未生效"),
        "source": settings.get("source", ""),
        "warning": settings.get("warning", "") or "",
        "status": status,
        "hits": hit_count,
        "hit_count": hit_count,
        "real_person": bool((info or {}).get("real_person", False)),
        "chain": (info or {}).get("chain", ""),
        "character_chain": (info or {}).get("character_chain", ""),
    }

def _merge_safety(prev, info):
    """累计多次过门的命中数,返回新的 safety dict。"""
    prev_hits = 0
    if isinstance(prev, dict):
        prev_hits = prev.get("hit_count", prev.get("hits", 0)) or 0
        if isinstance(prev_hits, (list, tuple)):
            prev_hits = len(prev_hits)
    new_hits = (info or {}).get("hit_count", 0) or 0
    merged = _safety_dict(info, hit_count=int(prev_hits) + int(new_hits))
    if isinstance(prev, dict):
        for _k in ("real_person", "chain", "character_chain"):
            if prev.get(_k) and not merged.get(_k):
                merged[_k] = prev[_k]
    return merged

def _character_real(*names):
    """submit37:按 profile origin 判定真人链路;异常 fail-closed 按真人。"""
    try:
        from core.safety import characters_real_person
        return characters_real_person(*names, root=PROJECT_ROOT)
    except Exception:
        return True

def _character_chain(*names):
    try:
        from core.safety import characters_chain_label
        return characters_chain_label(*names, root=PROJECT_ROOT)
    except Exception:
        return "人物来源判定失败,按真人链路"

def _gate_text(text, style="", subject="", real_person=False):
    """统一门:返回 (处理后文本, info)。拦截/异常 fail-closed 抛错,不静默放行。"""
    try:
        from core.safety import SafetyBlockedError, gate_prompt
    except Exception as e:
        raise RuntimeError(f"敏感过滤入口不可用,已 fail-closed 拒绝生成: {e}") from e
    try:
        return gate_prompt(str(text or ""), style=style or "",
                           subject=subject or "", real_person=bool(real_person))
    except SafetyBlockedError:
        raise
    except Exception as e:
        raise RuntimeError(f"敏感过滤异常,已 fail-closed 拒绝生成: {e}") from e

def _check_hard_only(text, what="negative"):
    """只查硬黑名单(negative 里 nude 等排除词不做普通替换/拦截)。"""
    try:
        from core.safety import _check_hard_block
    except Exception as e:
        raise RuntimeError(f"敏感过滤入口不可用,已 fail-closed 拒绝生成: {e}") from e
    hit = _check_hard_block(str(text or "").lower())
    if hit:
        raise ValueError(f"🚫 {what} 硬黑名单命中（任何设置都拦截）: {hit}")

SERVER_STARTED_AT = datetime.now().isoformat(timespec="seconds")
TASK_LOG_PATH = PROJECT_ROOT / "output" / "pwa_task_log.jsonl"


def _download_name(base, path, task_id, idx=None) -> str:
    """唯一下载名:主题/预设_日期时间_任务短ID[_序号].扩展名,避免手机下载同名。"""
    p = Path(path) if path else Path("artforge.png")
    stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", str(base or p.stem or "artforge")).strip("_") or "artforge"
    try:
        ts = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
    except Exception:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    short = re.sub(r"[^0-9A-Za-z]", "", str(task_id or ""))[:6] or "task"
    suffix = p.suffix.lower() if p.suffix else ".png"
    extra = f"_{idx+1:02d}" if idx is not None else ""
    return f"{stem}_{ts}_{short}{extra}{suffix}"
_TASK_LOG_LOCK = threading.Lock()


def _file_stamp(path: Path) -> dict:
    try:
        st = path.stat()
        return {"mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "size": st.st_size}
    except Exception:
        return {"mtime": None, "size": None}


def _build_info() -> dict:
    return {
        "ok": True, "service": "ArtForge", "version": "2.0.0",
        "build": BUILD_ID, "server_started_at": SERVER_STARTED_AT,
        "pid": os.getpid(),
        "api_py": _file_stamp(Path(__file__)),
        "index_html": _file_stamp(Path(__file__).parent / "static" / "index.html"),
        "task_log": str(TASK_LOG_PATH),
    }


def _task_log(event: str, **fields) -> None:
    """持久任务日志(JSONL):手机提交是否到达服务端,以此为准,不含图片/密码。"""
    rec = {"ts": datetime.now().isoformat(timespec="seconds"),
           "build": BUILD_ID, "event": event}
    for k, v in fields.items():
        if v is not None:
            rec[k] = v
    try:
        TASK_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _TASK_LOG_LOCK:
            with TASK_LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning(f"任务日志写入失败: {e}")
    logger.info("[task-log] %s", json.dumps(rec, ensure_ascii=False))


# ============================================================
# FastAPI
# ============================================================

app = FastAPI(title="ArtForge API", version="2.0.0")

@app.on_event("startup")
async def _startup_conn_reset():
    _install_conn_reset_handler()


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
                or path.startswith("/api/skills/image/")
                or path.startswith("/api/heroine/file/")
                or path.startswith("/api/manga/file/")
                or path.startswith("/api/video/file/")
                or path.startswith("/api/video/keyframe/")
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


@app.middleware("http")
async def _request_task_log(request: Request, call_next):
    started = time.time()
    is_task_post = request.method == "POST" and request.url.path.startswith("/api/")
    if is_task_post:
        _task_log("request_received", method=request.method, path=request.url.path,
                  content_length=request.headers.get("content-length"),
                  client_build=request.headers.get("x-artforge-build"))
    try:
        response = await call_next(request)
    except Exception as e:
        if is_task_post:
            _task_log("request_error", method=request.method, path=request.url.path,
                      error=repr(e), duration_ms=int((time.time()-started)*1000))
        raise
    response.headers["X-ArtForge-Build"] = BUILD_ID
    if request.url.path in ("/", "/index.html", "/sw.js", "/manifest.json"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    if is_task_post:
        task_id = None
        # 任务创建响应是小 JSON,读出 task_id 后原样重建响应
        if "application/json" in response.headers.get("content-type", ""):
            body = b"".join([chunk async for chunk in response.body_iterator])
            try:
                task_id = json.loads(body or b"{}").get("task_id")
            except Exception:
                pass
            headers = dict(response.headers)
            headers.pop("content-length", None)
            response = Response(content=body, status_code=response.status_code,
                                headers=headers,
                                media_type=response.headers.get("content-type"))
            response.headers["X-ArtForge-Build"] = BUILD_ID
        _task_log("request_completed", method=request.method, path=request.url.path,
                  status_code=response.status_code, task_id=task_id,
                  duration_ms=int((time.time()-started)*1000))
    return response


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
    _task_log("task_created", task_id=tid, kind=kind)
    return tid


def _task_response(store: dict, tid: str):
    t = store.get(tid)
    if not t:
        raise HTTPException(404, "task not found")
    if t["status"] in ("done", "error") and not t.get("_terminal_logged"):
        t["_terminal_logged"] = True
        _task_log("task_terminal", task_id=tid, kind=t.get("kind"),
                  status=t["status"], error=t.get("error"))
    started = t.get("_started_ts")
    elapsed = int(time.time() - started) if started else None
    return {"status": t["status"], "progress": t["progress"],
            "message": t["message"], "error": t.get("error"),
            "result": t["result"], "task_id": tid, "build": BUILD_ID,
            "created_at": t.get("created_at"),
            "stage": t.get("stage"), "elapsed_sec": elapsed,
            "queue": t.get("queue"),
            "engine": t.get("engine"),
            "agent_plan": list(t.get("agent_plan") or []),
            "agent_decisions": list(t.get("agent_decisions") or []),
            "updated_at": t.get("updated_at"),
            "fallback_reason": t.get("fallback_reason"),
            "cancel_requested": bool(t.get("cancel_requested")),
            "skip_requested": bool(t.get("skip_requested")),
            "safety": t.get("safety") or _safety_dict(),
            "log_tail": t.get("log_tail") or []}


# ============================================================
# 原图就地 / 输出目录统一解析（改造 A）
# 规则：选中图片不改变原目录、不放 input；生成图放原参考目录、不放 images；
#       无原图才 output/characters 或 output/generic；不删历史 input/images。
# ============================================================

_POLLUTED_OUTPUT_DIRS = ("input", "images")  # 历史污染目录：只读引用，生成图不回写
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _safe_segment(value, default: str) -> str:
    """把 character/mode/flow 清洗成单个安全目录段，防路径穿越。"""
    seg = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "").strip()).strip("_")
    return seg if seg and seg not in (".", "..") else default


def _output_rel(path) -> Optional[str]:
    """path 在 output/ 下时返回相对 output 的 posix 路径（gallery rel），否则 None。"""
    try:
        return Path(path).resolve().relative_to(
            (PROJECT_ROOT / "output").resolve()).as_posix()
    except Exception:
        return None


def _is_polluted_output_dir(directory: Path) -> bool:
    """父目录是 output/input、output/images 或其子目录（历史污染）。"""
    try:
        d = Path(directory).resolve()
    except Exception:
        return False
    for name in _POLLUTED_OUTPUT_DIRS:
        root = (PROJECT_ROOT / "output" / name).resolve()
        if d == root or root in d.parents:
            return True
    return False


def _generic_output_dir(flow: str) -> Path:
    day = datetime.now().strftime("%Y%m%d")
    return (PROJECT_ROOT / "output" / "generic"
            / _safe_segment(flow, "generic") / day)


def _character_output_dir(character: str, mode: Optional[str]) -> Path:
    day = datetime.now().strftime("%Y%m%d")
    return (PROJECT_ROOT / "output" / "characters"
            / _safe_segment(character, "heroine")
            / _safe_segment(mode, "daily") / day)


def _resolve_source_output(source_rel=None, source_path=None,
                           character=None, mode=None, flow="generate",
                           source_filename=None, source_size=None):
    """统一解析原图与输出目录，返回 (source: Path|None, out_dir: Path, origin: str)。

    - source_path（PC 本地绝对路径）优先，其次 source_rel（gallery 相对 output 的路径）；
      显式给出但不存在/越界直接报错，不静默回退。原图就地引用，不复制、不移动。
    - 有原图：out_dir = 原图父目录；父目录是历史污染 output/input|images 时
      out_dir 走 output/generic/<flow>/<date>，原图不动。
    - 无原图（纯文本或 base64 外部上传）：character 走
      output/characters/<name>/<mode>/<date>，否则 output/generic/<flow>/<date>。
    """
    source = None
    origin = "none"
    if source_path and str(source_path).strip():
        p = Path(str(source_path).strip()).expanduser()
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        p = p.resolve()
        if not p.is_file():
            raise ValueError(f"source_path 不存在或不是文件: {p}")
        source, origin = p, "source_path"
    elif source_rel and str(source_rel).strip():
        rel = str(source_rel).strip().replace("\\", "/").lstrip("/")
        if rel.startswith("output/"):
            rel = rel[len("output/"):]
        out_root = (PROJECT_ROOT / "output").resolve()
        p = (out_root / rel).resolve()
        if p != out_root and out_root not in p.parents:
            raise ValueError(f"source_rel 越出 output 目录: {source_rel}")
        if not p.is_file():
            raise ValueError(f"source_rel 不存在或不是文件: {source_rel}")
        source, origin = p, "source_rel"
    elif source_filename and str(source_filename).strip():
        # 浏览器选 PC 文件只给文件名:在 output/assets 自动匹配唯一原图
        m = _match_source_by_filename(source_filename, source_size)
        if m["status"] == "unique":
            source = Path(m["match"]["source_path"])
            origin = "filename_match"
        elif m["status"] == "multiple":
            paths = "; ".join(c["source_path"] for c in m["candidates"])
            raise ValueError(
                f"文件名 {m['filename']} 在 output/assets 有 {m['count']} 个候选,"
                f"请填 source_rel/source_path 指定原图: {paths}")
        # none:无匹配,按外部上传走 characters/generic

    if source is not None:
        if _is_polluted_output_dir(source.parent):
            return source, _generic_output_dir(flow), origin + "_polluted_generic"
        return source, source.parent, origin
    if character and str(character).strip().lower() not in ("none", "generic"):
        return None, _character_output_dir(str(character).strip(), mode), "character"
    return None, _generic_output_dir(flow), "generic"



def _find_source_candidates(filename, size=None):
    """按浏览器给出的文件名在 output/assets 中找原图（浏览器不给原路径）。

    精确文件名（不分大小写）匹配；给了 size 且有同大小候选时只留同大小，
    用于同名文件消歧。历史污染目录 input/images 的候选排最后，
    .face_refs 等中间目录跳过。返回按修改时间倒序的 Path 列表。
    """
    name = Path(str(filename or "")).name.strip()
    if not name or Path(name).suffix.lower() not in _IMAGE_EXTS:
        return []
    found = []
    for root_name in ("output", "assets"):
        root = PROJECT_ROOT / root_name
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if d not in (".face_refs", "__pycache__")]
            for fn in filenames:
                if fn.lower() == name.lower():
                    found.append(Path(dirpath) / fn)
    if size:
        try:
            want = int(size)
            same = [p for p in found if p.stat().st_size == want]
            if same:
                found = same
        except Exception:
            pass
    def _key(p):
        try:
            mt = p.stat().st_mtime
        except Exception:
            mt = 0
        return (_is_polluted_output_dir(p.parent), -mt)
    return sorted(found, key=_key)


def _source_candidate_info(p: Path) -> dict:
    try:
        st = p.stat()
        size, mt = st.st_size, st.st_mtime
    except Exception:
        size, mt = None, None
    out_dir = (_generic_output_dir("generate")
               if _is_polluted_output_dir(p.parent) else p.parent)
    return {
        "source_path": str(p),
        "source_rel": _output_rel(p),
        "output_dir": str(out_dir),
        "size": size,
        "modified": (datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M:%S")
                     if mt else None),
    }


def _match_source_by_filename(filename, size=None) -> dict:
    cands = _find_source_candidates(filename, size)
    infos = [_source_candidate_info(p) for p in cands[:20]]
    status = ("unique" if len(cands) == 1
              else "multiple" if len(cands) > 1 else "none")
    return {"status": status, "filename": Path(str(filename or "")).name,
            "count": len(cands), "candidates": infos,
            "match": infos[0] if status == "unique" else None}


class SourceMatchRequest(BaseModel):
    filename: str
    size: Optional[int] = None


@app.post("/api/source/match")
def source_match(req: SourceMatchRequest):
    """Web 选 PC 文件时浏览器只给文件名：按文件名在 output/assets 匹配原图。

    unique=唯一原图（前端自动填 source_path，原地引用、生成回原目录）；
    multiple=多候选（前端提示点选）；none=无匹配（按外部上传落 generic/characters）。
    """
    return _match_source_by_filename(req.filename, req.size)


def _jsonable(obj, _depth: int = 0):
    """把 skill 返回值转成可 JSON 序列化的结构（截断长字符串）。"""
    if _depth > 6:
        return str(obj)[:500]
    if isinstance(obj, dict):
        return {str(k): _jsonable(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v, _depth + 1) for v in obj[:50]]
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, str):
        return obj[:2000]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj)[:2000]


def _collect_image_paths(obj, _out=None) -> list:
    """从 skill 结构化返回值里收集真实存在的图片路径（不做正则抠文本）。"""
    if _out is None:
        _out = []
    if isinstance(obj, dict):
        for v in obj.values():
            _collect_image_paths(v, _out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_image_paths(v, _out)
    elif isinstance(obj, (str, Path)):
        text = str(obj).strip()
        if Path(text).suffix.lower() in _IMAGE_EXTS:
            p = Path(text)
            if not p.is_absolute():
                p = PROJECT_ROOT / p
            try:
                p = p.resolve()
            except Exception:
                return _out
            if p.is_file() and str(p) not in _out:
                _out.append(str(p))
    return _out


def _snapshot_images(directory: Path) -> set:
    """out_dir 直接子文件中的图片集合，用于识别本次运行新生成的图。"""
    try:
        if not directory.is_dir():
            return set()
        return {str(p.resolve()) for p in directory.iterdir()
                if p.is_file() and p.suffix.lower() in _IMAGE_EXTS}
    except Exception:
        return set()


# ============================================================
# ---------- 通用 ----------
# ============================================================

@app.get("/api/health")
def health():
    return _build_info()


@app.get("/api/version")
def version():
    return _build_info()


@app.get("/api/task-log")
def task_log(limit: int = 100):
    rows = []
    try:
        lines = TASK_LOG_PATH.read_text(encoding="utf-8").splitlines()
        for line in lines[-max(1, min(limit, 500)):]:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    except FileNotFoundError:
        pass
    return {"build": BUILD_ID, "path": str(TASK_LOG_PATH), "rows": rows}


@app.get("/sw.js")
def service_worker():
    # 动态下发新版 SW:旧 v12 缓存优先会让手机长期拿旧 index.html。
    # SW 更新检查直连网络取本文件,字节变化即安装新版;导航/index 改网络优先。
    js = f"""
const CACHE_NAME = 'artforge-{BUILD_ID}';
self.addEventListener('install', (event) => {{ self.skipWaiting(); }});
self.addEventListener('activate', (event) => {{
  event.waitUntil((async () => {{
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)));
    await self.clients.claim();
  }})());
}});
self.addEventListener('fetch', (event) => {{
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.pathname.startsWith('/api/')) return;
  if (event.request.mode === 'navigate' || url.pathname === '/' ||
      url.pathname === '/index.html' || url.pathname === '/sw.js' ||
      url.pathname === '/manifest.json') {{
    event.respondWith(fetch(event.request, {{cache: 'no-store'}}).catch(() => caches.match('/index.html')));
    return;
  }}
  event.respondWith(caches.match(event.request).then(cached => cached || fetch(event.request).then(resp => {{
    if (resp.status === 200) {{
      const clone = resp.clone();
      caches.open(CACHE_NAME).then(cache => cache.put(event.request, clone));
    }}
    return resp;
  }})));
}});
"""
    return Response(js, media_type="application/javascript",
                    headers={"Cache-Control": "no-store, no-cache, must-revalidate",
                             "Service-Worker-Allowed": "/"})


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
    # 文生图四引擎可选;图生图按规则固定 Agnes
    return {"engines": [
        {"id": "agnes", "name": "Agnes AI（推荐）",
         "text_to_image": True, "image_to_image": True},
        {"id": "pollinations", "name": "Pollinations（免费但易限额）",
         "text_to_image": True, "image_to_image": False},
        {"id": "bigmodel", "name": "BigModel 智谱 CogView 免费生图（需 Key）",
         "text_to_image": True, "image_to_image": False},
        {"id": "cloudflare",
         "name": "Cloudflare Workers AI FLUX 免费生图（需 Account ID/Token）",
         "text_to_image": True, "image_to_image": False},
    ], "image_to_image_engine": "agnes"}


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
    reference_image: Optional[str] = None  # base64 外部上传(无原目录,落 generic/characters)
    ref_strength: float = 0.45  # 0.1-0.9,越低越像原图
    source_rel: Optional[str] = None    # gallery 相对路径(相对 output/),原图就地引用
    source_path: Optional[str] = None   # PC 本地绝对路径,原图就地引用
    source_filename: Optional[str] = None  # 浏览器选文件的文件名,服务端自动匹配原图
    source_size: Optional[int] = None      # 选文件大小,同名消歧
    character: Optional[str] = None     # 无原图时 output/characters/<character>/<mode>/<date>
    mode: Optional[str] = None
    client_request_id: Optional[str] = None


@app.post("/api/generate")
async def generate(req: GenerateRequest):
    try:
        req.engine = _validate_text_engine(req.engine)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if req.reference_image and len(req.reference_image) > 12_000_000:
        raise HTTPException(413, "参考图过大，请压缩后重试（前端应自动压缩到长边1280）")
    tid = _new_task(TASKS, "generate")
    _task_log("generate_accepted", task_id=tid,
              client_request_id=req.client_request_id,
              preset=req.preset, category=req.category,
              has_reference=bool(req.reference_image),
              reference_chars=len(req.reference_image or ""),
              source_filename=req.source_filename)
    asyncio.create_task(_run_generate(tid, req))
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "safety": _safety_dict(),
            "client_request_id": req.client_request_id}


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
                        filename=t["result"].get("download_name") or _download_name(
                            t["result"].get("preset") or t["result"].get("theme"),
                            path, task_id),
                        content_disposition_type="inline")


async def _run_generate(tid: str, req: GenerateRequest):
    t = TASKS[tid]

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

        _gen_real = bool(req.reference_image or req.source_rel
                         or req.source_path
                         or _character_real(req.character))
        prompt, _safety_info = _gate_text(
            prompt, style=detail.get("style", ""),
            subject=f"{detail.get('subject', '')} {req.category or ''}",
            real_person=_gen_real)
        _safety_info["character_chain"] = _character_chain(req.character)
        _check_hard_only(negative, "negative")
        t["safety"] = _safety_dict(_safety_info)
        P(8, "prompt 就绪 · " + t["safety"]["status"]
          + f" · 命中{t['safety']['hit_count']}")

        width, height = pick_size(detail)
        loop = asyncio.get_event_loop()

        # 原图就地 / 输出目录统一解析:有原图生成图回原目录,无原图才 characters/generic
        source, out_dir, origin = _resolve_source_output(
            source_rel=req.source_rel, source_path=req.source_path,
            character=req.character, mode=req.mode,
            flow=req.category or "generate",
            source_filename=req.source_filename, source_size=req.source_size)
        if req.reference_image and source is None:
            origin = "external_upload_" + origin
        print("参考图:", bool(source or req.reference_image),
              "source:", source, "out_dir:", out_dir, "origin:", origin)
        # 规则:有参考图=图生图固定 Agnes(警告+回显),无参考图=文生图可选
        warnings = []
        has_reference = source is not None or bool(req.reference_image)
        actual_engine, warn = _resolve_image_engine(req.engine, has_reference)
        if warn:
            warnings.append(warn)
            P(12, "⚠️ " + warn)
            logger.warning(f"[{tid[:8]}] {warn}")
        t["engine"] = actual_engine
        use_reference = has_reference
        _ref_safety = {}
        P(15, f"调用 {actual_engine} "
              f"{'图生图' if use_reference else '文生图'}出图…")
        engine = None if use_reference else create_engine(
            actual_engine, load_config())
        if use_reference:
            def _ref_gen():
                from PIL import Image as PILImage
                # 中间图只进系统临时目录并自动清理;最终图另存 out_dir。
                # 不再写 output/_ref_*.png,也不把原图复制进 input/images。
                with tempfile.TemporaryDirectory(prefix="artforge_ref_") as td:
                    if source is not None:
                        ref_path = str(source)  # 原路径就地读
                    else:
                        raw = base64.b64decode(
                            req.reference_image.split(",", 1)[-1])
                        ref = PILImage.open(io.BytesIO(raw)).convert("RGB")
                        ref_path = str(Path(td) / "reference.png")
                        ref.save(ref_path)
                    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
                    from skills.image_generator.skill import ImageGenerator
                    gen = ImageGenerator({"output_dir": td,
                                          "engine": "agnes",
                                          "auto_fallback": False})
                    ref_prompt = ("严格保留参考图的人物、脸、姿态、服装和场景构图,"
                                  "只按以下风格重新渲染,不要改变场景不要添加无关物体: " + prompt)
                    # 参考图前缀拼接后整体再过统一门(锁脸=真人链路)
                    ref_prompt, _ri = _gate_text(ref_prompt, real_person=_gen_real)
                    _ref_safety.update(_ri)
                    r = gen.generate_from_image(
                        ref_prompt, [ref_path],
                        strength=max(0.1, min(0.9, req.ref_strength)),
                        engine="agnes")
                    path = r.get("result", {}).get("image_path")
                    if not path:
                        raise RuntimeError(r.get("error", "参考图生成失败"))
                    with PILImage.open(path) as im:
                        return im.convert("RGB").copy()
            image = await loop.run_in_executor(None, _ref_gen)
            if _ref_safety:
                t["safety"] = _merge_safety(t.get("safety"), _ref_safety)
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
                        backend=actual_engine if actual_engine in ("agnes", "pollinations") else "auto",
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
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = req.preset or "random"
        out_path = out_dir / f"{name}_{ts}.png"
        _n = 2
        while out_path.exists() or (source is not None
                                     and out_path.resolve() == source):
            out_path = out_dir / f"{name}_{ts}_{_n}.png"
            _n += 1
        image.convert("RGB").save(out_path, quality=95)

        t["result"] = {
            "image_path": str(out_path),
            "image_url": f"/api/image/{tid}",
            "download_name": _download_name(req.preset or theme, out_path, tid),
            "output_dir": str(out_dir),
            "output_rel": _output_rel(out_path),
            "source_path": str(source) if source else None,
            "source_rel": _output_rel(source) if source else req.source_rel,
            "origin": origin,
            "prompt": prompt, "theme": theme,
            "inscription": inscription_text,
            "seed": req.seed, "category": req.category,
            "preset": req.preset or "random",
            "engine": actual_engine, "engine_requested": req.engine,
            "composition": req.composition,
            "warnings": warnings,
            "safety": t.get("safety") or _safety_dict(),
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
    return {"task_id": tid, "build": BUILD_ID, "status": "pending"}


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
    return FileResponse(path, media_type=mime,
                        filename=_download_name(r.get("title") or kind, path, task_id),
                        content_disposition_type="inline" if kind in ("html", "clipboard") else "attachment")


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
    return {"task_id": tid, "build": BUILD_ID, "status": "pending"}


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
    return FileResponse(path, media_type=mime,
                        filename=_download_name(r.get("title") or kind, path, task_id),
                        content_disposition_type="inline" if kind == "preview" else "attachment")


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
    try:
        req.engine = _validate_text_engine(req.engine)
    except ValueError as e:
        raise HTTPException(400, str(e))
    tid = _new_task(PIPELINE_TASKS, "pipeline")
    asyncio.create_task(_run_pipeline(tid, req))
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "safety": _safety_dict()}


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
    return FileResponse(path, media_type=mime,
                        filename=_download_name("pipeline_" + kind, path, task_id),
                        content_disposition_type="inline" if kind in ("preview", "clipboard", "html") else "attachment")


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
        # 流水线出图是文生图:四引擎可选;鉴赏步骤仍固定 Agnes
        actual_engine = _validate_text_engine(req.engine)
        t["engine"] = actual_engine
        engine = create_engine(actual_engine, load_config())

        total = max(1, req.count)
        produced = []
        errors = []
        safety = _safety_dict()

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
                prompt, _si = _gate_text(prompt, style=detail.get("style", ""),
                                         subject=f"{detail.get('subject', '')} {req.category or ''}")
                _check_hard_only(negative, "negative")
                safety = _merge_safety(safety, _si)
                t["safety"] = safety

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
                            backend=actual_engine if actual_engine in ("agnes", "pollinations") else "auto",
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
                # 逐项失败逐项报错,不拖垮整批
                logger.warning(f"第 {i+1} 张失败: {e}")
                errors.append(f"第{i+1}张: {e}")
                continue

        if not produced:
            t["status"] = "error"
            t["error"] = "未生成任何图片" + ("; " + "; ".join(errors) if errors else "")
            t["safety"] = safety
            return

        P(50, f"生图完成 {len(produced)}/{total}")

        result = {
            "image_dir": str(out_dir),
            "images": produced,
            "count": len(produced),
            "engine": actual_engine, "engine_requested": req.engine,
            "curate_engine": "agnes" if req.do_curate else None,
            "errors": errors,
            "safety": safety,
            "warnings": (["流水线鉴赏步骤固定 Agnes(视觉+文本),"
                          "出图引擎只控制文生图"]
                         if req.do_curate else []),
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
    engine: str = "agnes"  # 图生图固定 Agnes;旧请求传其他值时警告并改 agnes
    strength: float = 0.75
    seal_text: str = "東方藝術"
    max_images: int = 10


@app.post("/api/ukiyoe")
async def ukiyoe(req: UkiyoeRequest):
    tid = _new_task(UKIYOE_TASKS, "ukiyoe")
    asyncio.create_task(_run_ukiyoe(tid, req))
    return {"task_id": tid, "build": BUILD_ID, "status": "pending"}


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
        # 浮世绘是图生图:固定 Agnes,旧请求传 pollinations 等明确警告
        actual_engine, warn = _resolve_image_engine(req.engine, True)
        warnings = [warn] if warn else []
        if warn:
            P(8, "⚠️ " + warn); logger.warning(f"[{tid[:8]}] {warn}")
        t["engine"] = actual_engine

        for i, img_path in enumerate(images):
            P(int(10 + i * 80 / len(images)), f"转换 {i+1}/{len(images)}…")

            def _conv(p):
                conv = UkiyoeConverter()
                out_file = out_dir / f"{p.stem}_ukiyoe.png"
                return conv.convert(
                    image_path=str(p),
                    output_path=str(out_file),
                    engine_name=actual_engine,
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
            "engine": actual_engine, "engine_requested": req.engine,
            "warnings": warnings,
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
    return FileResponse(images[idx], media_type="image/png",
                        filename=_download_name("ukiyoe", images[idx], task_id, idx),
                        content_disposition_type="inline")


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
    # 三开关当前生效值走 settings/get_safety_settings 口径,不是 .env 原文
    safety = _safety_dict()
    restart_hint = "改 .env 的 SAFE_MODE/ENABLE_SAFETY_CHECK/ALLOW_ART_NUDE 后需重启 PWA 才生效"
    safety = {**safety, "restart_hint": restart_hint}
    return {"config": sorted_cfg, "safety": safety,
            "safety_status": safety["status"],
            "restart_hint": restart_hint, "build": BUILD_ID}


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
    try:
        req.engine = _validate_text_engine(req.engine)
    except ValueError as e:
        raise HTTPException(400, str(e))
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
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "safety": _safety_dict()}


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
        "safety": t.get("safety") or _safety_dict(),
        "task_id": task_id, "build": BUILD_ID,
    }


@app.get("/api/batch/image/{task_id}/{idx}")
def batch_image(task_id: str, idx: int):
    t = BATCH_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    images = t["result"]["images"]
    if idx < 0 or idx >= len(images):
        raise HTTPException(404, "index out of range")
    return FileResponse(images[idx]["path"], media_type="image/png",
                        filename=_download_name(images[idx].get("preset") or "batch", images[idx]["path"], task_id, idx),
                        content_disposition_type="inline")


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
        actual_engine = _validate_text_engine(req.engine)  # 批量=文生图
        t["engine"] = actual_engine
        engine = create_engine(actual_engine, load_config())
        loop = asyncio.get_event_loop()

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = PROJECT_ROOT / "output" / req.category / f"batch_{ts}"
        out_dir.mkdir(parents=True, exist_ok=True)

        produced = []
        done = 0
        errors = []
        safety = _safety_dict()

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
                    full_prompt, _si = _gate_text(
                        full_prompt, style=detail.get("style", ""),
                        subject=f"{detail.get('subject', '')} {req.category or ''}")
                    _check_hard_only(negative, "negative")
                    safety = _merge_safety(safety, _si)
                    t["safety"] = safety
                    item_safety = _safety_dict(_si)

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
                                    backend=actual_engine
                                    if actual_engine in ("agnes", "pollinations")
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
                        "engine": actual_engine,
                        "safety": item_safety,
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
                    elif "黑名单" in err_msg or "敏感过滤" in err_msg:
                        err_msg = err_msg[:200]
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
            "safety": safety,
            "engine": actual_engine, "engine_requested": req.engine,
        }
        t["status"] = "done"
        P(100, f"完成 {len(produced)}/{total} · {safety['status']} · 命中{safety['hit_count']}")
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
        if cat_name in ("articles", "wechat", "daily", "tmp", "seals", "videos",
                        "input", "images"):  # 历史污染目录不进作品库(不删)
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
                "source_rel": str(rel).replace("\\", "/"),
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
    return FileResponse(path, media_type="image/png",
                        filename=_download_name(Path(it["name"]).stem, path, str(idx)),
                        content_disposition_type="inline")


@app.get("/api/gallery/download/{idx}")
def gallery_download(idx: int):
    if idx < 0 or idx >= len(_GALLERY_CACHE):
        raise HTTPException(404, "index out of range")
    it = _GALLERY_CACHE[idx]
    path = PROJECT_ROOT / "output" / it["rel"]
    if not path.exists():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type="image/png",
                        filename=_download_name(Path(it["name"]).stem, path, str(idx)),
                        content_disposition_type="attachment")
    

# ============================================================
# ---------- 女主生成 ----------
# ============================================================

HEROINE_TASKS: dict = {}
SKILL_TASKS: dict = {}
MANGA_TASKS: dict = {}
VIDEO_TASKS: dict = {}
class SkillRequest(BaseModel):
    skill: str
    image: Optional[str] = None        # base64 外部上传(无原目录,落 generic/characters)
    prompt: str = ""
    engine: str = "agnes"  # 文生图类技能可选四引擎;带输入图固定 Agnes
    source_rel: Optional[str] = None   # gallery 相对路径(相对 output/),原图就地引用
    source_path: Optional[str] = None  # PC 本地绝对路径,原图就地引用
    source_filename: Optional[str] = None  # 浏览器选文件的文件名,服务端自动匹配原图
    source_size: Optional[int] = None      # 选文件大小,同名消歧
    character: Optional[str] = None    # 无原图时 output/characters/<character>/<mode>/<date>
    mode: Optional[str] = None
    params: Optional[dict] = None      # 额外技能参数(不覆盖 output_dir/原图路径)
@app.get("/api/skills")
async def list_skills():
    root = PROJECT_ROOT / "skills"
    if not root.is_dir():
        return {"skills": [], "cloud_skills": []}
    try:
        from markflow.cli.commands import CLOUD_SKILLS
        cloud = sorted(CLOUD_SKILLS)
    except Exception:
        cloud = []
    return {"skills": sorted(d.name for d in root.iterdir() if d.is_dir() and (d/"skill.py").exists()),
            "cloud_skills": cloud}
@app.post("/api/skills/run")
async def run_skill(req: SkillRequest):
    try:
        req.engine = _validate_text_engine(req.engine)
    except ValueError as e:
        raise HTTPException(400, str(e))
    tid = _new_task(SKILL_TASKS, "skill")
    asyncio.create_task(_run_skill(tid, req))
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "safety": _safety_dict()}
@app.get("/api/skills/task/{task_id}")
async def skill_task(task_id: str):
    return _task_response(SKILL_TASKS, task_id)
@app.get("/api/skills/image/{task_id}")
def skill_image(task_id: str):
    """按任务返回 skill 生成图(前端读结构化 result.image_url,不再正则抠路径)。"""
    t = SKILL_TASKS.get(task_id)
    if not t or t["status"] != "done" or not isinstance(t.get("result"), dict):
        raise HTTPException(404, "not ready")
    path = Path(t["result"].get("image_path") or "")
    if not path.is_file():
        raise HTTPException(404, "image missing")
    return FileResponse(path, filename=t["result"].get("download_name") or _download_name(
        t["result"].get("skill"), path, task_id),
        content_disposition_type="inline")


async def _run_skill(tid, req):
    t = SKILL_TASKS[tid]
    tmp_ctx = None
    try:
        t["status"] = "running"; t["progress"] = 10; t["message"] = "运行中…"
        # Skills 入口 prompt 过统一门(submit37:带任意图=真人输入;
        # 人物包按 origin,虚构人物走虚构链路;敏感 skill 拦截在 markflow)
        _real = bool(req.image or req.source_rel or req.source_path
                     or _character_real(req.character))
        _gated_prompt, _si = _gate_text(req.prompt or "", real_person=_real)
        _si["character_chain"] = _character_chain(req.character)
        safety = _safety_dict(_si)
        t["safety"] = safety
        # 原图就地 / 输出目录统一解析(同 _run_generate)
        source, out_dir, origin = _resolve_source_output(
            source_rel=req.source_rel, source_path=req.source_path,
            character=req.character, mode=req.mode, flow=req.skill,
            source_filename=req.source_filename, source_size=req.source_size)
        out_dir.mkdir(parents=True, exist_ok=True)
        kwargs = {"prompt": _gated_prompt, "output_dir": str(out_dir)}
        if req.params:
            for k, v in req.params.items():
                # engine 也不许经 params JSON 注入,只能走顶层字段+规则校验
                if k not in ("output_dir", "image_path", "input_path",
                             "image", "source_path", "source_rel", "engine"):
                    kwargs[k] = v
        # params 里的文本字段同样过门,防绕 prompt 入口
        for _k in ("scene", "outfit", "theme", "story", "action"):
            if isinstance(kwargs.get(_k), str) and kwargs[_k]:
                kwargs[_k], _pi = _gate_text(kwargs[_k], real_person=_real)
                safety = _merge_safety(safety, _pi)
                t["safety"] = safety
        if req.character:
            kwargs["character"] = req.character
        if req.mode:
            kwargs["mode"] = req.mode
        if source is not None:
            # 原图就地引用:不复制进 input,不改变原目录
            kwargs.update(image_path=str(source), input_path=str(source),
                          image=str(source), source_path=str(source),
                          source_rel=_output_rel(source))
        elif req.image:
            # base64 外部上传无原目录:系统临时目录用后清理,输出 generic/characters
            origin = "external_upload_" + origin
            raw = base64.b64decode(req.image.split(",", 1)[-1])
            tmp_ctx = tempfile.TemporaryDirectory(prefix="artforge_skill_")
            p = Path(tmp_ctx.name) / "input.png"
            p.write_bytes(raw)
            kwargs.update(image_path=str(p), input_path=str(p), image=str(p))
        # 规则:云端技能带输入图=图生图固定 Agnes;无输入图=文生图可选;
        # 本地技能不走生图引擎,选择不生效并明确说明
        warnings = []
        try:
            from markflow.cli.commands import CLOUD_SKILLS
            is_cloud = req.skill in CLOUD_SKILLS and \
                os.environ.get("SKILL_ENGINE", "cloud") == "cloud"
        except Exception:
            is_cloud = False
        has_input = source is not None or bool(req.image)
        if is_cloud:
            actual_engine, warn = _resolve_image_engine(
                req.engine, has_input)
            if warn:
                warnings.append(warn)
            kwargs["engine"] = actual_engine
        else:
            actual_engine = "local"
            if _norm_engine(req.engine) != "agnes":
                warnings.append(
                    f"{req.skill} 是本地技能,不走生图引擎,"
                    f"所选 {req.engine} 不生效")
        t["engine"] = actual_engine
        before = _snapshot_images(out_dir)
        from markflow.cli.commands import execute_skill
        r = await asyncio.to_thread(execute_skill, req.skill, **kwargs)
        new_images = sorted(_snapshot_images(out_dir) - before)
        image_paths = new_images + [p for p in _collect_image_paths(r)
                                     if p not in new_images]
        image_path = image_paths[0] if image_paths else None
        t["result"] = {
            "skill": req.skill,
            "engine": actual_engine, "engine_requested": req.engine,
            "warnings": warnings,
            "source_path": str(source) if source else None,
            "source_rel": _output_rel(source) if source else req.source_rel,
            "output_dir": str(out_dir),
            "output_rel": _output_rel(out_dir),
            "origin": origin,
            "image_path": image_path,
            "image_paths": image_paths,
            "image_rel": _output_rel(image_path) if image_path else None,
            "image_url": f"/api/skills/image/{tid}" if image_path else None,
            "download_name": _download_name(req.skill, image_path, tid) if image_path else None,
            "safety": safety,
            "raw": _jsonable(r),
        }
        if isinstance(r, dict) and r.get("status") == "error":
            t["status"] = "error"; t["error"] = str(r.get("error") or "skill 失败")
            t["message"] = "失败"
        else:
            t["status"] = "done"; t["message"] = "完成"
        t["progress"] = 100
    except Exception as e:
        logger.error(f"[{tid[:8]}] skill 失败: {e}\n{traceback.format_exc()}")
        t["status"] = "error"; t["error"] = str(e)
        t["result"] = {"skill": req.skill, "error": str(e),
                       "safety": t.get("safety") or _safety_dict(),
                       "image_path": None, "image_url": None}
        t["message"] = "失败"
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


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
                          "origin": "real", "error": str(e), "output_dirs": {}})
            continue
        output_dirs = {}
        for mode in cr.OUTPUT_MODES:
            d = cr.output_dir(profile, mode, root=PROJECT_ROOT)
            output_dirs[mode] = str(d.relative_to(PROJECT_ROOT)).replace("\\", "/")
        items.append({"name": profile.name, "label": profile.label,
                      "status": profile.status,
                      "origin": getattr(profile, "origin", "real"),
                      "chain": getattr(profile, "chain_label", ""),
                      "output_dirs": output_dirs})
    return {"characters": items, "modes": list(HEROINE_MODES), "manga": True, "video": True}


# 自定义场景智能规划:短词(如「室内瑜伽」)只扩写环境还不够,模型会
# 退化成同一种站立摆拍。每个场景类别配专属姿态池,同批姿态不重复,
# 跨批次按历史最久未用优先;环境、机位、表情、发型同步微变化。
# 姿态均为优雅得体、动作清晰可辨的描述,保持美而不色情。
_CUSTOM_SCENE_PROFILES = (
    {"label": "骑行", "keywords": ("骑行", "骑车", "自行车", "单车", "cycling", "bicycle"),
     "outfit": "合体骑行运动装配运动鞋",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景、不要办公室坐姿、不要站着摆拍",
     "envs": ("户外河边自行车道,河面、绿树与远山入镜,自然日光",
              "林荫绿道,斑驳树影洒在路面,清晨柔和阳光",
              "海滨骑行道,远处海面与蓝天白云,微风轻拂"),
     "poses": (("侧面蹬踏", "骑在完整清晰的自行车上侧面蹬踏前行,双手握把,双脚踩脚踏,车轮车架完整入镜"),
               ("迎面骑来", "骑着自行车迎面而来,双手握把身体微前倾,笑看镜头,整车完整入镜"),
               ("回眸减速", "骑行中减速回眸看向镜头,一脚轻点地面保持平衡,自行车完整入镜"),
               ("爬坡站骑", "上坡时微微站起踩踏,双手握把,姿态有力舒展,自行车完整入镜"),
               ("转弯倾斜", "沿弯道骑行身体自然倾斜,双手握把目视前方,动态感强"),
               ("下坡滑行", "下坡滑行双脚停在脚踏上,发丝被风吹起,表情放松愉悦"),
               ("推车漫步", "推着自行车沿河边步道漫步,一手扶车把,侧头看向镜头"),
               ("停车靠栏", "把自行车靠在河边栏杆旁,单手扶车座站立,背景河面开阔"))},
    {"label": "跑步", "keywords": ("跑步", "晨跑", "慢跑", "running", "jogging"),
     "outfit": "合体跑步运动装配跑鞋",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景、不要站着摆拍",
     "envs": ("户外公园湖边步道,绿树与湖面入镜,清晨自然光",
              "林荫跑道,阳光透过树叶,空气清新",
              "河滨步道,远山与河面开阔,黄昏暖光"),
     "poses": (("侧面大步", "侧面大步奔跑,双臂自然摆动,一脚离地,动态抓拍"),
               ("迎面跑来", "迎面跑向镜头,步伐轻盈,笑容自然"),
               ("回眸慢跑", "慢跑中回眸看向镜头,马尾随步伐摆动"),
               ("起跑姿态", "起跑预备姿态,身体前倾重心压低,专注看向前方"),
               ("冲刺瞬间", "加速冲刺,步幅打开,衣角与发丝飞扬"),
               ("跑后拉伸", "跑后扶栏杆做小腿拉伸,姿态舒展放松"),
               ("系鞋带", "蹲下系跑鞋鞋带,抬头看向镜头微笑"),
               ("擦汗休息", "跑后站在湖边擦汗喝水,呼吸平复,表情满足"))},
    {"label": "游泳", "keywords": ("游泳", "泳池", "swimming"),
     "outfit": "得体连体泳装",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景",
     "envs": ("户外泳池,蓝色池水与遮阳伞入镜,明亮自然光",
              "室内恒温泳池,大窗透进天光,水面波光粼粼",
              "度假酒店泳池,棕榈树与躺椅在远处虚化,午后阳光"),
     "poses": (("自由泳划水", "在泳道中自由泳划水,一臂出水前伸,水花自然,脸部清晰"),
               ("蛙泳抬头", "蛙泳中抬头换气看向镜头,双臂划水,水面齐肩"),
               ("仰泳漂浮", "仰泳漂浮在水面,双臂交替划水,表情放松"),
               ("池边坐姿", "坐在泳池边双脚浸在水中轻踢水花,双手撑在身侧"),
               ("浅水站立", "站在浅水区水没过腰,双手轻拨水面,笑看镜头"),
               ("扶梯入水", "扶着泳池扶梯缓步入水,回头看向镜头"),
               ("出发台预备", "站在出发台上做入水预备姿态,身体微弓专注前方"),
               ("水中回眸", "在水中转身回眸,湿发贴在肩头,水珠晶莹"))},
    {"label": "瑜伽", "keywords": ("瑜伽", "yoga"),
     "outfit": "合体瑜伽服",
     "avoid": "明确不要灰墙、不要假草地、不要影棚、不要办公室、不要只是笔直站立摆拍",
     "envs": ("明亮瑜伽教室,浅色木地板,整面大窗透进自然光,瑜伽垫完整铺开,角落有绿植",
              "简约瑜伽工作室,镜面墙与木地板,柔和天光,瑜伽垫与瑜伽砖整齐摆放",
              "家中客厅落地窗前,木地板与浅色地毯,阳光洒在瑜伽垫上,沙发书架在背景虚化"),
     "envs_outdoor": ("清晨公园草坪,真实草地与大树入镜,瑜伽垫铺在草地上,柔和晨光",
                      "湖边木质平台,湖面与远山开阔,瑜伽垫完整入镜,微风轻拂",
                      "海边沙滩平坦处,海浪在远处,瑜伽垫铺在细沙上,清晨柔光"),
     "poses": (("树式", "树式站立,一脚掌贴在另一腿内侧,双手在头顶合十,姿态稳定优雅,全身入镜"),
               ("战士二式", "战士二式,双腿前后大步打开屈膝,双臂向两侧平举舒展,目光看向指尖"),
               ("三角式", "三角式,双腿打开身体侧弯,一手扶小腿一手向上伸展,线条修长"),
               ("下犬式", "下犬式,双手双脚撑地身体呈倒V形,背部平直延展,侧面全身入镜"),
               ("猫牛式", "猫牛式跪姿,双手撑地,背部随呼吸起伏舒展,侧面入镜"),
               ("坐姿扭转", "坐姿脊柱扭转,盘坐在瑜伽垫上上身转向一侧,双手轻扶膝盖,回眸看镜头"),
               ("鸽子式", "鸽子式,一腿前屈一腿向后伸展,上身挺直双手撑地,姿态优雅,侧面入镜"),
               ("桥式", "桥式仰卧屈膝,臀部抬起双手交握于身下,线条舒展,侧面入镜"),
               ("半月式", "半月式单腿站立,另一腿向后抬起与身体成直线,一手扶瑜伽砖一手上举"),
               ("眼镜蛇式", "眼镜蛇式俯卧撑起上身,双臂微屈,目光平视前方,姿态舒展"))},
    {"label": "登山", "keywords": ("登山", "爬山", "徒步", "hiking"),
     "outfit": "户外徒步装配登山鞋与小背包",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景",
     "envs": ("山间步道,山峦松林与云海入镜,自然日光",
              "溪谷木栈道,溪水与绿苔岩石,清凉林荫",
              "山顶观景台,群山连绵云雾缭绕,视野开阔"),
     "poses": (("迈步上行", "背小背包沿石阶迈步上行,手持登山杖,全身入镜"),
               ("回眸等候", "在步道转弯处回眸看向镜头,单手扶背包肩带"),
               ("山顶张臂", "站在山顶张开双臂迎风,背景云海群山"),
               ("溪边休整", "坐在溪边岩石上休息喝水,双脚轻晃"),
               ("扶栏远眺", "扶着观景台栏杆远眺群山,侧脸清晰"),
               ("跨步过溪", "踩着溪中石块跨步过溪,双臂微张保持平衡"),
               ("林间穿行", "穿行松林小径,阳光透过枝叶洒在身上"),
               ("看地图", "站在路标旁展开地图查看路线,抬头微笑"))},
    {"label": "海边", "keywords": ("海边", "沙滩", "海滩", "beach"),
     "outfit": "清爽夏日连衣裙",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景",
     "envs": ("海边沙滩,海浪轻拍岸边,海面与天空开阔,自然日光",
              "礁石海岸,浪花拍打礁石,远处灯塔入镜",
              "黄昏海滩,晚霞映红海面,沙滩泛着暖光"),
     "poses": (("沿水线行走", "赤脚沿水线行走,海浪轻拍脚边,裙摆被海风吹起"),
               ("回眸一笑", "在沙滩上转身回眸,发丝飞扬,笑容明亮"),
               ("拾贝壳", "弯腰拾起一枚贝壳,抬头看向镜头展示"),
               ("张臂迎风", "面对大海张开双臂,闭眼感受海风"),
               ("坐沙滩看海", "坐在沙滩上抱膝看海,侧脸宁静"),
               ("踩浪花", "小跑踩进浅浪里,水花溅起,表情愉悦"),
               ("扶帽远眺", "单手扶住草帽远眺海面,海风吹动裙摆"),
               ("礁石站立", "站在平坦礁石上,背景浪花与灯塔,姿态挺拔"))},
    {"label": "咖啡馆", "keywords": ("咖啡", "咖啡馆", "cafe"),
     "outfit": "温柔针织衫配长裙",
     "avoid": "明确不要影棚灰背景、不要办公室",
     "envs": ("温馨咖啡馆窗边,木桌与咖啡杯入镜,窗外街道虚化,暖色自然光",
              "复古咖啡馆,书架与暖黄吊灯,皮质座椅,氛围安静",
              "街角露天咖啡座,遮阳伞与绿植,午后阳光"),
     "poses": (("窗边品咖", "坐在窗边双手捧咖啡杯轻啜,目光看向窗外"),
               ("看书", "坐在桌边翻看一本书,咖啡杯在手边,神情专注"),
               ("托腮微笑", "单手托腮看向镜头微笑,桌面有拉花咖啡"),
               ("推门而入", "推开咖啡馆玻璃门走进来,回头看向镜头"),
               ("吧台点单", "站在吧台前点单,侧身回眸"),
               ("写手帐", "在桌边写手帐,笔尖停顿抬头微笑"),
               ("抱杯取暖", "双手抱着热咖啡杯取暖,肩膀微缩,表情满足"),
               ("窗边侧脸", "坐在窗边侧脸望向街道,光影柔和"))},
    {"label": "办公室", "keywords": ("办公室", "办公", "office"),
     "outfit": "干练修身职业装",
     "avoid": "明确不要影棚灰背景",
     "envs": ("现代办公室落地窗前,办公桌与城市窗景入镜,明亮自然光",
              "开放式办公区,绿植与玻璃隔断,同事工位在背景虚化",
              "会议室长桌旁,白板与投影屏入镜,光线明亮"),
     "poses": (("窗前站立", "站在落地窗前抱臂看向镜头,姿态干练自信"),
               ("抱文件行走", "抱着文件夹走过办公区,步伐利落,回眸微笑"),
               ("桌边讲解", "站在会议桌边手持翻页笔讲解,目光自信"),
               ("敲键盘", "坐在工位前敲键盘,侧头看向镜头"),
               ("接电话", "站在窗边接电话,另一手轻扶窗框"),
               ("端咖啡", "端着咖啡杯走过走廊,笑容明亮"),
               ("白板书写", "在白板上写字后转身看向镜头,马克笔在手"),
               ("伸懒腰", "在工位旁起身伸懒腰,表情放松"))},
    {"label": "厨房", "keywords": ("厨房", "做饭", "烹饪", "kitchen"),
     "outfit": "居家针织衫配围裙",
     "avoid": "明确不要影棚灰背景",
     "envs": ("明亮家庭厨房,灶台与食材完整入镜,暖色自然光",
              "原木风厨房,吊柜与绿植,窗边阳光洒在台面",
              "开放式厨房岛台,餐具与新鲜蔬菜摆放整齐"),
     "poses": (("颠勺炒菜", "手持锅铲颠勺炒菜,蒸汽升腾,回头微笑"),
               ("切菜", "在案板前切蔬菜,刀工利落,侧脸专注"),
               ("尝味道", "用小勺尝一口汤,表情满足点头"),
               ("端盘上桌", "双手端着菜盘走向餐桌,笑容明亮"),
               ("揉面团", "在台面揉面团,手上沾着面粉,抬头微笑"),
               ("洗水果", "在水槽边洗草莓,水珠晶莹,侧头看镜头"),
               ("系围裙", "转身系围裙带子,回眸看向镜头"),
               ("开冰箱", "打开冰箱挑选食材,探头回望"))},
    {"label": "滑雪", "keywords": ("滑雪", "skiing"),
     "outfit": "修身滑雪服配雪镜",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景",
     "envs": ("雪山滑雪场雪道,雪山与松林入镜,明亮自然光",
              "林间雪道,雪松夹道,阳光在雪面闪烁",
              "山顶雪原,云海在脚下,视野辽阔"),
     "poses": (("侧滑转弯", "双板侧滑转弯,雪杖点地,雪花溅起,动态抓拍"),
               ("直滑迎面", "迎面直滑而来,双膝微屈,笑容明亮"),
               ("回眸停驻", "横板停在雪道边回眸,雪杖撑地"),
               ("腾空小跳", "越过小雪丘腾空,双板离地,姿态舒展"),
               ("坐雪休息", "坐在雪地上调整雪鞋绑带,抬头微笑"),
               ("举杖欢呼", "站在山顶高举雪杖欢呼,背景云海"),
               ("林间穿行", "在雪松林间蛇形滑行,身姿灵活"),
               ("摘雪镜", "停下摘下雪镜挂在额头,看向镜头"))},
    {"label": "舞蹈", "keywords": ("跳舞", "舞蹈", "芭蕾", "dancing", "ballet"),
     "outfit": "优雅舞蹈练功服配长裙",
     "avoid": "明确不要椅子、不要影棚灰背景、不要只是笔直站立摆拍",
     "envs": ("明亮舞蹈教室,落地镜与木地板入镜,柔和自然光",
              "剧场舞台,幕布与追光,氛围优雅",
              "落地窗舞蹈工作室,阳光洒在木地板上"),
     "poses": (("阿拉贝斯克", "阿拉贝斯克舞姿,一腿向后高抬,双臂舒展,线条优雅"),
               ("旋转瞬间", "旋转中裙摆飞扬,单脚点地,动态抓拍"),
               ("踮脚伸展", "踮起脚尖双臂向上伸展,如天鹅展翅"),
               ("侧身下腰", "侧身优雅下腰,一臂划出弧线,姿态柔美"),
               ("把杆压腿", "扶把杆压腿拉伸,上身前倾舒展"),
               ("跳跃腾空", "小跳腾空双腿打开,裙摆飘起"),
               ("回眸定格", "舞步定格回眸看向镜头,一臂高举"),
               ("坐地拉伸", "坐在木地板上劈叉拉伸,上身挺直微笑"))},
    {"label": "球类运动", "keywords": ("打球", "网球", "羽毛球", "篮球", "tennis"),
     "outfit": "合体运动装配运动鞋",
     "avoid": "明确不要椅子、不要影棚、不要灰色背景、不要站着摆拍",
     "envs": ("户外球场,球网与绿树入镜,自然日光",
              "室内体育馆,木地板与高窗天光",
              "黄昏球场,夕阳拉长影子,氛围热烈"),
     "poses": (("挥拍击球", "挥拍击球瞬间,手臂舒展,球拍与球完整入镜"),
               ("发球抛球", "抛球发球,身体后仰蓄力,目光锁定球"),
               ("网前截击", "网前截击,身体前探球拍前伸,反应敏捷"),
               ("底线抽球", "底线大力抽球,转体挥拍,动态感强"),
               ("跳起扣杀", "跳起扣杀,身体腾空手臂高举"),
               ("擦汗休息", "坐在场边长椅擦汗喝水,球拍靠在腿边"),
               ("捡球回眸", "弯腰捡球回眸看向镜头,笑容明亮"),
               ("胜利举拍", "赢球后高举球拍欢呼,表情兴奋"))},
)

# 机位/表情/发型微变化池:同批不重复轮换,避免同批图一个模子。
_CUSTOM_CAMERAS = ("侧前方全身机位,环境完整入镜", "正面偏侧全身机位",
                   "侧面全身机位,线条清晰", "三分之二侧脸机位,背景清晰",
                   "稍低角度全身机位,线条修长", "远景全身机位,场景氛围突出",
                   "近距离陪伴视角,如同站在她身旁", "背面回眸机位,脸部清晰")
_CUSTOM_EXPRESSIONS = ("自然微笑看向镜头", "专注投入的神情", "放松愉悦的笑容",
                       "目光望向远方,神情宁静", "回眸浅笑", "闭眼感受的宁静表情")
_CUSTOM_HAIRSTYLES = ("高马尾,发丝整洁", "丸子头,碎发自然", "侧编发垂在肩头",
                      "低马尾,温柔利落", "长发自然披肩,发丝柔顺", "半扎发,清爽自然")
_GENERIC_POSES = (("自然行走", "在场景中自然行走,步伐轻盈,回眸看向镜头"),
                  ("侧身回眸", "侧身站立转头回眸,姿态自然舒展"),
                  ("伸手互动", "伸手与场景中的物件自然互动,动作真实"),
                  ("远眺", "站在场景中远眺,侧脸清晰,神情宁静"),
                  ("整理发丝", "抬手整理被风吹乱的发丝,笑容自然"),
                  ("抱臂站立", "抱臂站立看向镜头,姿态自信放松"),
                  ("弯腰拾取", "弯腰拾起地上的小物,抬头微笑"),
                  ("张臂舒展", "张开双臂舒展身体,表情放松愉悦"))


def _custom_profile(text: str):
    """短场景词匹配类别档案;长描述返回 None(保留用户细节不改写)。"""
    if not text or len(text) > 24:
        return None
    low = text.lower()
    for profile in _CUSTOM_SCENE_PROFILES:
        if any(k in low for k in profile["keywords"]):
            return profile
    return None


def _history_ordered(items, key_fn, rng, history):
    """按历史最久未用优先排序:未用过的在前(随机),用过的按上次位置升序。"""
    last = {}
    for idx, key in enumerate(history):
        last[key] = idx
    decorated = []
    for item in items:
        pos = last.get(key_fn(item))
        decorated.append((0 if pos is None else 1,
                          -1 if pos is None else pos,
                          rng.random(), item))
    decorated.sort(key=lambda x: x[:3])
    return [x[3] for x in decorated]


def _cycle_ordered(items, count, key_fn, rng, history):
    """取 count 个不重复轮换:先按历史排序,超过池大小时重洗续轮,
    且相邻两张不相同。"""
    if not items:
        return []
    ordered = _history_ordered(items, key_fn, rng, history)
    out = []
    while len(out) < count:
        for item in ordered:
            if len(out) >= count:
                break
            if out and item == out[-1] and len(items) > 1:
                continue
            out.append(item)
        if len(out) < count:
            ordered = items[:]
            rng.shuffle(ordered)
            if ordered[0] == out[-1] and len(ordered) > 1:
                ordered[0], ordered[1] = ordered[1], ordered[0]
    return out


def _plan_custom_picks(scene_text, outfit_text, count, rng, history):
    """自定义场景智能规划:返回 (picks, new_keys, expanded_for_log)。

    picks 为 [(类别, 完整场景描述, 服装)];同批姿态/环境/机位/表情/
    发型均不重复,跨批次靠 custompose/customenv 历史键最久未用优先。
    用户在场景里点名具体姿态时只用该姿态,靠环境与机位变化区分。
    """
    text = (scene_text or "").strip()
    profile = _custom_profile(text)
    if profile is None and len(text) > 24:
        # 长描述:保留原文,只补排除项 + 机位/表情/发型微变化
        base = _expand_custom_scene(text)
        cams = _cycle_ordered(list(_CUSTOM_CAMERAS), count,
                               lambda c: f"customcam|{c}", rng, history)
        exprs = _cycle_ordered(list(_CUSTOM_EXPRESSIONS), count,
                                lambda c: f"customexpr|{c}", rng, history)
        hairs = _cycle_ordered(list(_CUSTOM_HAIRSTYLES), count,
                                lambda c: f"customhair|{c}", rng, history)
        picks = [("自定义", f"{base}。{cams[i]},{exprs[i]},{hairs[i]}",
                  outfit_text or "日常修身服装") for i in range(count)]
        keys = ([f"customcam|{c}" for c in cams]
                + [f"customexpr|{c}" for c in exprs]
                + [f"customhair|{c}" for c in hairs])
        return picks, keys, base
    if profile is None:
        profile = {"label": "通用", "outfit": "日常修身服装",
                   "avoid": "明确不要影棚、不要纯灰色背景、不要无关的椅子坐姿摆拍",
                   "envs": (f"{text}的真实场景环境完整清晰入镜,背景细节丰富真实,自然光线",),
                   "poses": _GENERIC_POSES}
    label = profile["label"]
    # 环境:用户写了室内/户外时严格按其选;瑜伽默认室内教室,不再出假草地
    if any(w in text for w in ("户外", "室外", "草坪", "公园", "海边", "湖边")) \
            and profile.get("envs_outdoor"):
        env_pool = list(profile["envs_outdoor"])
    else:
        env_pool = list(profile["envs"])
    pose_pool = list(profile["poses"])
    named = [p for p in pose_pool if p[0] in text]
    if named:
        pose_pool = named
    poses = _cycle_ordered(pose_pool, count,
                            lambda p: f"custompose|{label}|{p[0]}",
                            rng, history)
    envs = _cycle_ordered(env_pool, count,
                           lambda e: f"customenv|{label}|{e[:24]}",
                           rng, history)
    cams = _cycle_ordered(list(_CUSTOM_CAMERAS), count,
                           lambda c: f"customcam|{c}", rng, history)
    exprs = _cycle_ordered(list(_CUSTOM_EXPRESSIONS), count,
                            lambda c: f"customexpr|{c}", rng, history)
    hairs = _cycle_ordered(list(_CUSTOM_HAIRSTYLES), count,
                            lambda c: f"customhair|{c}", rng, history)
    outfit = outfit_text or profile["outfit"]
    picks = []
    for i in range(count):
        pose_name, pose_desc = poses[i]
        scene = (f"{text}:{envs[i]}。她正在做「{pose_name}」:"
                 f"{pose_desc},姿态必须清晰可辨,不要退化成普通站立摆拍。"
                 f"{cams[i]},{exprs[i]},{hairs[i]}。{profile['avoid']}")
        picks.append((f"自定义·{label}·{pose_name}", scene, outfit))
    keys = ([f"custompose|{label}|{p[0]}" for p in poses]
            + [f"customenv|{label}|{e[:24]}" for e in envs]
            + [f"customcam|{c}" for c in cams]
            + [f"customexpr|{c}" for c in exprs]
            + [f"customhair|{c}" for c in hairs])
    expanded = f"{text}:{envs[0]}。姿态池{len(profile['poses'])}种"
    return picks, keys, expanded


# ============================================================
# 自定义场景:大模型实时生成组合(失败回退预设姿态池)
# ------------------------------------------------------------
# 人物不变原则:LLM 只生成场景/姿态/环境/光线/机位/表情文字,
# 不描述人物本身;prompt 明令禁止改年龄/脸型/五官/发型基本特征/
# 眼镜/身份,代码再用禁词过滤兜底。生图侧不变:1 张脸部裁剪
# 参考图锁脸 + strength 上限 0.45 + profile identity/body/
# negative(build_solo_prompt)+ 单人约束 + 指定服装最高优先级。
# LLM 失败/超时/解析失败/全被去重过滤时明确打日志并回退
# _plan_custom_picks 预设姿态池,不静默。
# 环境变量:CUSTOM_LLM_SCENE=0 关闭;CUSTOM_LLM_SCENE_MODEL
# (默认 agnes-2.5-flash);CUSTOM_LLM_SCENE_TIMEOUT 秒(默认 45);
# CUSTOM_LLM_SCENE_ATTEMPTS 尝试次数(默认 2,上限 3)。
# ============================================================

_LLM_IDENTITY_LOCK = ("人物不变:保持参考图同一人的年龄、脸型、五官、"
                      "发型基本特征、眼镜与身份不变,只换场景、姿态、"
                      "环境、光线、机位与表情;画面中只能有她一个人,"
                      "优雅得体、美而不色情")

# LLM 输出里出现这些词说明它在改人物/加人/性化,直接丢弃该组
# (用户自己在场景/服装里写了的词除外,用户指定优先)。
_LLM_FORBIDDEN_TERMS = (
    "第二个人", "另一个人", "路人", "人群", "男人", "男孩", "男朋友",
    "情侣", "双人", "合影", "性感", "暴露", "内衣", "透视", "低胸",
    "比基尼", "裸露", "少女", "萝莉", "御姐", "年龄", "脸型", "五官",
    "大眼睛", "小脸", "瓜子脸", "眼镜", "墨镜", "太阳镜", "发色",
    "染发", "短发", "身材火辣", "丰满", "性感身材",
)


def _llm_scene_model() -> str:
    return (os.getenv("CUSTOM_LLM_SCENE_MODEL", "").strip()
            or "agnes-2.5-flash")


def _llm_scene_client():
    """经 api_engines/agnes.py 现有接口建文本客户端(只用 chat)。"""
    api_key = os.getenv("AGNES_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未设置 AGNES_API_KEY,无法调用大模型生成场景")
    from api_engines.agnes import AgnesEngine
    return AgnesEngine(api_key=api_key, text_model=_llm_scene_model())


def _call_llm_scene(client, messages, timeout=None) -> str:
    """带超时的 LLM 文本调用。

    AgnesEngine.chat 内部超时 120 秒且多路由重试,可能拖很久;
    这里用守护线程 + 队列在外层截断,超时即抛 TimeoutError
    走回退,迟到的结果直接丢弃。
    """
    import queue
    import threading
    if timeout is None:
        try:
            timeout = float(os.getenv("CUSTOM_LLM_SCENE_TIMEOUT", "45"))
        except ValueError:
            timeout = 45.0
    timeout = max(1.0, timeout)
    q: "queue.Queue" = queue.Queue(maxsize=1)

    def _work():
        try:
            q.put(("ok", client.chat(messages, model=_llm_scene_model(),
                                     temperature=0.9, max_tokens=2048)))
        except Exception as e:  # noqa: BLE001 - 原样抛回主线程记录
            q.put(("err", e))

    threading.Thread(target=_work, daemon=True,
                     name="llm-scene").start()
    try:
        kind, value = q.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError(f"大模型场景生成超时({timeout:.0f}秒)")
    if kind == "err":
        raise value
    return value if isinstance(value, str) else str(value or "")


def _history_llm_texts(history):
    """从 .scene_history.json 的 key 里还原近期 LLM 组合文本。"""
    texts, pose_names, envs = [], set(), []
    for key in list(history)[-80:]:
        parts = str(key).split("|")
        if parts[0] == "customllm" and len(parts) >= 3:
            texts.append(" ".join(parts[1:]))
            if len(parts) >= 4:
                pose_names.add(parts[2])
                envs.append(parts[3])
        elif parts[0] == "custompose" and len(parts) >= 3:
            pose_names.add(parts[2])
        elif parts[0] == "customenv" and len(parts) >= 3:
            envs.append(parts[2])
    return texts, pose_names, envs


def _scene_bigrams(text: str) -> set:
    norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())
    return {norm[i:i + 2] for i in range(len(norm) - 1)} or (
        {norm} if norm else set())


def _scene_similarity(a: str, b: str) -> float:
    """字符二元组 Jaccard,做语义近似去重(同主题不同姿态/环境
    相似度低,换汤不换药的组合相似度高)。"""
    sa, sb = _scene_bigrams(a), _scene_bigrams(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _combo_text(item: dict) -> str:
    return " ".join(str(item.get(k, "")) for k in
                    ("pose_name", "pose", "environment",
                     "lighting", "camera", "expression"))


def _duplicate_reason(item, history_texts, history_poses,
                      history_envs, batch_texts):
    """与历史/同批组合语义重复时返回原因,否则 None。"""
    text = _combo_text(item)
    for old in history_texts:
        if _scene_similarity(text, old) >= 0.55:
            return f"与近期历史组合语义重复:{old[:40]}"
    for old in batch_texts:
        if _scene_similarity(text, old) >= 0.65:
            return "与同批已选组合语义重复"
    if item.get("pose_name") in history_poses:
        for env in history_envs:
            if _scene_similarity(item.get("environment", ""), env) >= 0.5:
                return (f"姿态「{item['pose_name']}」与近期环境"
                        f"组合重复")
    return None


def _forbidden_reason(item, user_text: str):
    text = _combo_text(item) + " " + str(item.get("outfit", ""))
    if re.search(r"\d+\s*岁", text):
        return "描述了年龄"
    for term in _LLM_FORBIDDEN_TERMS:
        if term in text and term not in user_text:
            return f"含改人物/加人/性化词「{term}」"
    return None


def _build_llm_scene_messages(scene_text, outfit_text, want,
                              history, avoid_notes=None):
    history_texts, history_poses, _ = _history_llm_texts(history)
    recent = history_texts[-12:]
    outfit_rule = (
        f"指定服装最高优先级:服装必须是「{outfit_text}」原样,"
        f"不得改服装、不得另加服装描述,outfit 字段原样回填该服装。"
        if outfit_text else
        "用户未指定服装:outfit 字段给与场景搭配、优雅得体、"
        "美而不色情的服装建议。")
    system = (
        "你是摄影场景组合设计器,只生成场景文字,不生成人物。"
        "人物不变硬约束:禁止改变年龄、脸型、五官、发型基本特征、"
        "眼镜和身份;不得描述年龄、脸型、五官、肤色、身材、发色、"
        "发长;不得描述新人物,不得出现第二个人、路人或人群,"
        "画面中只能有她一个人。只允许变化:场景环境、姿态动作、"
        "光线、机位、表情。姿态必须清晰可辨、与场景一致,"
        "不要退化成普通站立摆拍;优雅得体、美而不色情,"
        "不要性感暴露描写。" + outfit_rule +
        "只输出 JSON 数组,不要解释、不要 markdown 代码块。")
    avoid = ""
    if recent or history_poses:
        avoid = ("\n近期已用组合(语义上必须避开,姿态/环境/机位"
                 "至少换两项):" + "；".join(recent))
        if history_poses:
            avoid += "\n近期已用姿态名:" + "、".join(
                sorted(history_poses)[-20:])
    if avoid_notes:
        avoid += ("\n上一轮被判定重复、必须避开:" +
                  "；".join(avoid_notes))
    user = (
        f"用户指定场景:「{scene_text}」(必须紧扣该场景,不得换主题;"
        f"用户写了室内/户外就严格按其来)\n"
        f"请实时生成 {want} 组互不重复的组合,同批姿态、环境、"
        f"机位、表情均不重复。{avoid}\n"
        "每组字段:pose_name(姿态短名,2-8字)、pose(姿态动作描述)、"
        "environment(环境细节)、lighting(光线)、camera(机位)、"
        "expression(表情)、outfit(服装)。\n"
        '输出格式:[{"pose_name":"...","pose":"...",'
        '"environment":"...","lighting":"...","camera":"...",'
        '"expression":"...","outfit":"..."}]')
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def _parse_llm_scene_json(raw: str):
    """解析 LLM 返回的 JSON 数组;容忍代码块/前后杂文,失败抛错。"""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text,
                  flags=re.IGNORECASE)
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        # 也接受 {"scenes": [...]} 之类对象包装
        obj_start, obj_end = text.find("{"), text.rfind("}")
        if obj_start < 0 or obj_end <= obj_start:
            raise ValueError(f"大模型返回无 JSON 数组:{text[:120]!r}")
        data = json.loads(text[obj_start:obj_end + 1])
        if isinstance(data, dict):
            for key in ("scenes", "items", "combinations", "list"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if not isinstance(data, list):
            raise ValueError("大模型返回 JSON 不是数组")
    else:
        data = json.loads(text[start:end + 1])
    if not isinstance(data, list) or not data:
        raise ValueError("大模型返回空组合数组")
    items = []
    limits = {"pose_name": 16, "pose": 140, "environment": 180,
              "lighting": 60, "camera": 60, "expression": 40,
              "outfit": 80}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        item = {k: str(entry.get(k, "") or "").strip()[:n]
                for k, n in limits.items()}
        if not item["pose"] or not item["environment"]:
            continue
        item["pose_name"] = item["pose_name"] or item["pose"][:8]
        item["lighting"] = item["lighting"] or "自然光线"
        item["camera"] = item["camera"] or "侧前方全身机位,环境完整入镜"
        item["expression"] = item["expression"] or "自然微笑看向镜头"
        items.append(item)
    if not items:
        raise ValueError("大模型组合缺少 pose/environment 字段")
    return items


def _plan_custom_picks_smart(scene_text, outfit_text, count, rng,
                             history, client_factory=None,
                             timeout=None):
    """自定义生成规划:先大模型实时生成,失败/不足回退预设姿态池。

    返回与 _plan_custom_picks 相同的 (picks, new_keys, expanded)。
    """
    text = (scene_text or "").strip()
    if os.getenv("CUSTOM_LLM_SCENE", "1").strip().lower() in (
            "0", "false", "no", "off"):
        logger.warning("CUSTOM_LLM_SCENE 已关闭,回退预设姿态池规划")
        return _plan_custom_picks(scene_text, outfit_text, count,
                                  rng, history)
    history_texts, history_poses, history_envs = \
        _history_llm_texts(history)
    user_text = f"{text} {outfit_text or ''}"
    try:
        attempts = int(os.getenv("CUSTOM_LLM_SCENE_ATTEMPTS", "2"))
    except ValueError:
        attempts = 2
    attempts = max(1, min(attempts, 3))
    collected, batch_texts, avoid_notes = [], [], []
    last_reason = "大模型未返回可用组合"
    for attempt in range(attempts):
        if len(collected) >= count:
            break
        want = (count - len(collected)) + (2 if attempt == 0
                                           and count > 1 else 0)
        messages = _build_llm_scene_messages(
            text, outfit_text, want, history, avoid_notes)
        try:
            client = (client_factory or _llm_scene_client)()
            raw = _call_llm_scene(client, messages, timeout=timeout)
        except Exception as e:  # noqa: BLE001 - 记录原因后回退
            last_reason = f"{type(e).__name__}: {e}"
            logger.warning(
                f"大模型场景生成失败(第{attempt + 1}次,"
                f"model={_llm_scene_model()}):{last_reason}")
            break
        try:
            candidates = _parse_llm_scene_json(raw)
        except Exception as e:  # noqa: BLE001 - 解析失败可重试一轮
            last_reason = f"JSON 解析失败:{e}"
            logger.warning(
                f"大模型场景{last_reason}(第{attempt + 1}次),"
                f"原始返回前200字:{str(raw)[:200]!r}")
            avoid_notes.append("上一轮输出不是合法 JSON 数组")
            continue
        dropped = 0
        for item in candidates:
            if len(collected) >= count:
                break
            reason = (_forbidden_reason(item, user_text)
                      or _duplicate_reason(item, history_texts,
                                           history_poses,
                                           history_envs, batch_texts))
            if reason:
                dropped += 1
                last_reason = reason
                avoid_notes.append(
                    f"{item['pose_name']}/{item['environment'][:24]}")
                logger.info(f"大模型组合被过滤({reason}):"
                            f"{item['pose_name']}")
                continue
            collected.append(item)
            batch_texts.append(_combo_text(item))
        logger.info(
            f"大模型场景生成第{attempt + 1}轮:model="
            f"{_llm_scene_model()} 候选{len(candidates)}组,"
            f"过滤{dropped}组,已选{len(collected)}/{count}组")
        if len(collected) < count and attempt + 1 < attempts:
            logger.info("组合不足/有重复,要求大模型避开已用组合"
                        f"重生成剩余{count - len(collected)}组")
    profile = _custom_profile(text)
    avoid_text = profile["avoid"] if profile else (
        "明确不要影棚、不要纯灰色背景、不要无关的椅子坐姿摆拍")
    picks, keys = [], []
    for item in collected:
        # 指定服装最高优先级:代码层覆盖,不信任 LLM 回填
        outfit = outfit_text or item["outfit"] or (
            profile["outfit"] if profile else "日常修身服装")
        scene = (f"{text}:{item['environment']}。她正在做"
                 f"「{item['pose_name']}」:{item['pose']},"
                 f"姿态必须清晰可辨,不要退化成普通站立摆拍。"
                 f"光线:{item['lighting']}。{item['camera']},"
                 f"{item['expression']}。{_LLM_IDENTITY_LOCK}。"
                 f"{avoid_text}")
        picks.append((f"自定义·LLM·{item['pose_name']}",
                      scene, outfit))
        keys.append(
            f"customllm|{text}|{item['pose_name']}|"
            f"{item['environment'][:40]}|{item['camera'][:24]}|"
            f"{item['expression'][:16]}")
    if len(picks) >= count:
        expanded = (f"{text}:大模型({_llm_scene_model()})实时生成"
                    f"{len(picks)}组:"
                    + "、".join(i["pose_name"] for i in collected))
        logger.info(f"自定义场景采用大模型组合:{expanded}")
        return picks, keys, expanded
    remaining = count - len(picks)
    if picks:
        logger.warning(
            f"大模型组合不足({len(picks)}/{count},原因:{last_reason}),"
            f"剩余{remaining}组回退预设姿态池补齐")
    else:
        logger.warning(
            f"大模型场景生成不可用(原因:{last_reason}),"
            f"全部{count}组回退预设姿态池")
    preset_picks, preset_keys, preset_expanded = _plan_custom_picks(
        scene_text, outfit_text, remaining, rng, list(history) + keys)
    expanded = (f"{text}:大模型{len(picks)}组+预设池补{remaining}组"
                f"(回退原因:{last_reason});{preset_expanded}")
    return picks + preset_picks, keys + preset_keys, expanded


def _expand_custom_scene(scene: str) -> str:
    """短场景词扩写为详细描述;长描述保留原文并补构图与排除项。

    实际生成走 _plan_custom_picks 的姿态池规划;本函数保留给日志与
    长描述补排除项使用。
    """
    text = (scene or "").strip()
    if not text:
        return text
    profile = _custom_profile(text)
    if profile is not None:
        return f"{text}:{profile['envs'][0]}。{profile['avoid']}"
    if len(text) <= 24:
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

def _video_face_crop_ref(ref_path, out_dir) -> str:
    """视频身份参考专用紧裁剪:只留脸/发型,去掉躯干姿态和背景。

    旧裁剪中央62%×顶部52%对全身瑜伽图仍含躯干/手臂/室内背景,
    模型把姿态一起锁住。紧裁剪中央44%×顶部36%,再放大到512。
    """
    from PIL import Image
    src = Path(ref_path)
    try:
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            cw, ch = int(w * 0.44), int(h * 0.36)
            x0 = max(0, (w - cw) // 2)
            crop = im.crop((x0, 0, x0 + cw, ch))
            crop = crop.resize((512, max(256, int(512 * crop.height / crop.width))))
            dst_dir = Path(out_dir) / ".face_refs"
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / f"{src.stem}_video_face.jpg"
            crop.save(dst, quality=92)
            return str(dst)
    except Exception as e:
        logger.warning(f"视频脸部紧裁剪失败,回退普通裁剪 {src}: {e}")
        return _face_crop_ref(ref_path, out_dir)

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
    engine: str = "agnes"       # character=none 文生图可选四引擎;有人物锁脸固定 Agnes

@app.post("/api/heroine")
async def heroine(req: HeroineRequest):
    try:
        req.engine = _validate_text_engine(req.engine)
    except ValueError as e:
        raise HTTPException(400, str(e))
    cr = _resolver()
    if req.mode == "manga":
        raise HTTPException(400, "mode=manga 请用漫画页 /api/manga 生成")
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
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "character": profile.name, "mode": req.mode,
            "origin": getattr(profile, "origin", "real"),
            "safety": {**_safety_dict(),
                       "character_chain": _character_chain(profile.name)},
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
    return FileResponse(path, media_type="image/png",
                        filename=imgs[idx].get("download_name") or _download_name(
                            f"{t['result'].get('character','heroine')}_{t['result'].get('mode','daily')}",
                            path, task_id, idx),
                        content_disposition_type="inline")

# ============================================================
# ---------- 漫画页:复用 scripts/heroine_manga.py 流水线 ----------
# ============================================================

class MangaRequest(BaseModel):
    character: str = "heroine"
    character2: str = "male"   # male/人物包名/none(单人)
    pages: int = 4
    theme: str = ""            # 空=按上一话钩子/随机续写
    title: str = ""            # 可选系列标题

def _manga_safety_status():
    """漫画 safety 接口保持(submit32 行为):三开关当前生效值走
    core.safety.get_safety_settings 口径,结果回显过滤状态。"""
    return _safety_dict()

@app.get("/api/manga/safety")
def manga_safety():
    return {"build": BUILD_ID, "safety": _manga_safety_status()}

@app.post("/api/manga")
async def manga(req: MangaRequest):
    cr = _resolver()
    if not (2 <= int(req.pages) <= 8):
        raise HTTPException(400, "pages 须为 2-8")
    req.theme = str(req.theme or "").strip()[:60]
    req.title = str(req.title or "").strip()[:60]
    try:
        profile = cr.resolve_character(req.character or "heroine", root=PROJECT_ROOT)
        profile2 = cr.resolve_character2(req.character2 or "male", root=PROJECT_ROOT) \
            if hasattr(cr, "resolve_character2") else None
    except TypeError:
        # 旧 resolver 签名兼容:resolve_character2(value)
        try:
            profile2 = cr.resolve_character2(req.character2 or "male")
        except ValueError as e:
            raise HTTPException(400, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    req.character = profile.name
    req.character2 = profile2.name if profile2 else "none"
    tid = _new_task(MANGA_TASKS, "manga")
    asyncio.create_task(_run_manga(tid, req))
    out = cr.output_dir(profile, "manga", root=PROJECT_ROOT)
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "character": req.character, "character2": req.character2,
            "pages": req.pages, "output_dir": str(out),
            "safety": {**_manga_safety_status(),
                       "character_chain": _character_chain(
                           req.character, req.character2)}}

@app.get("/api/manga/task/{task_id}")
def manga_status(task_id: str):
    return _task_response(MANGA_TASKS, task_id)

@app.get("/api/manga/file/{task_id}/{idx}")
def manga_file(task_id: str, idx: int):
    t = MANGA_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    imgs = (t.get("result") or {}).get("images") or []
    if idx < 0 or idx >= len(imgs):
        raise HTTPException(404, "index out of range")
    path = Path(imgs[idx]["path"])
    if not path.exists():
        raise HTTPException(404, "file missing")
    return FileResponse(path, media_type="image/png",
                        filename=imgs[idx].get("download_name") or _download_name(
                            "manga", path, task_id, idx),
                        content_disposition_type="inline")

async def _run_manga(tid: str, req: MangaRequest):
    """子进程跑 heroine_manga.py:编剧->锁脸出图->气泡->排版,stdout 映射进度。"""
    t = MANGA_TASKS[tid]
    t["_started_ts"] = time.time()
    t["stage"] = "准备"; t["log_tail"] = []
    def _elapsed():
        return int(time.time() - t["_started_ts"])
    def P(p, msg="", stage=None):
        if p > t.get("progress", 0):
            t["progress"] = p
        if stage:
            t["stage"] = stage
        if msg:
            t["message"] = f"{msg}（已用时 {_elapsed()}s）"
    async def _heartbeat():
        # 编剧/出图单步较久时也推进已用时与日志尾,不再假死在"准备中"
        while t.get("status") == "running":
            await asyncio.sleep(5)
            if t.get("status") != "running":
                break
            tail = (t.get("log_tail") or [""])[-1]
            base = f"漫画{t.get('stage') or '生成'}中…"
            t["message"] = (f"{base}（已用时 {_elapsed()}s）"
                            + (f" · {tail[:70]}" if tail else ""))
    hb = None
    try:
        t["status"] = "running"; P(3, "漫画准备中…", stage="准备")
        hb = asyncio.create_task(_heartbeat())
        cr = _resolver()
        profile = cr.resolve_character(req.character, root=PROJECT_ROOT)
        out = cr.output_dir(profile, "manga", root=PROJECT_ROOT)
        out.mkdir(parents=True, exist_ok=True)
        def _snap():
            snap = {}
            if out.is_dir():
                for p in out.glob("*.png"):
                    try:
                        snap[str(p)] = p.stat().st_mtime
                    except Exception:
                        pass
            return snap
        before = _snap()
        cmd = [sys.executable, "-u", str(PROJECT_ROOT / "scripts" / "heroine_manga.py"),
               "--pages", str(int(req.pages)),
               "--character", req.character,
               "--character2", req.character2]
        if req.theme:
            cmd += ["--theme", req.theme]
        if req.title:
            cmd += ["--title", req.title]
        logger.info("[manga] task %s cmd=%s", tid[:8], " ".join(cmd))
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(PROJECT_ROOT),
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        lines = []
        async def _read():
            assert proc.stdout is not None
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                lines.append(line)
                t["log_tail"] = lines[-8:]
                logger.info("[manga %s] %s", tid[:8], line)
                clean = re.sub(r"^\[manga-stage\]\s*\S+\s*", "", line)
                if "script:start" in line or "续写第" in line:
                    P(8, "编剧分镜中… " + clean[:60], stage="编剧")
                elif "script:llm" in line:
                    P(12, "编剧分镜中… " + clean[:60], stage="编剧")
                elif "script:fallback" in line or "script:llm-empty" in line \
                        or "script:llm-timeout" in line or "script:llm-error" in line:
                    P(14, "编剧回退本地分镜… " + clean[:60], stage="编剧回退")
                elif "script:done" in line or line.startswith("故事:"):
                    P(20, "分镜完成,开始出图… " + clean[:60], stage="出图")
                elif "page:" in line and "出图中" in line:
                    m = re.search(r"第(\d+)页出图", line)
                    n = int(m.group(1)) if m else 1
                    P(20 + int(60 * (n - 1) / max(1, int(req.pages))),
                      f"第{n}/{req.pages}页出图中…", stage=f"第{n}页出图")
                elif "bubble:" in line:
                    m = re.search(r"第(\d+)页加对白", line)
                    n = int(m.group(1)) if m else 1
                    P(20 + int(65 * n / max(1, int(req.pages))),
                      f"第{n}/{req.pages}页加对白气泡…", stage=f"第{n}页气泡")
                elif "格完成" in line:
                    m = re.search(r"第(\d+)格完成", line)
                    n = int(m.group(1)) if m else 1
                    P(20 + int(65 * n / max(1, int(req.pages))),
                      f"第{n}/{req.pages}页完成", stage=f"第{n}页完成")
                elif "layout:start" in line:
                    P(90, "排版拼图中…", stage="排版")
                elif "流水线完成" in line:
                    P(95, "排版完成,整理结果…", stage="整理结果")
        try:
            _timeout = float(os.getenv("MANGA_TASK_TIMEOUT", "1200"))
        except ValueError:
            _timeout = 1200.0
        _timeout = min(1800.0, max(300.0, _timeout))
        try:
            await asyncio.wait_for(_read(), timeout=_timeout)
            rc = await asyncio.wait_for(proc.wait(), timeout=60)
        except asyncio.TimeoutError:
            proc.kill()
            tail = "\n".join(lines[-12:])
            raise RuntimeError(
                f"漫画生成超时({int(_timeout)}秒,阶段={t.get('stage')},"
                f"已用时{_elapsed()}s)已终止。日志尾:\n{tail}")
        if rc != 0:
            tail = "\n".join(lines[-12:])
            raise RuntimeError(f"heroine_manga.py 退出码 {rc}: {tail}")
        after = _snap()
        changed = [Path(p) for p, mt in after.items()
                   if before.get(p) != mt]
        # 成品页 page_XX.png(不含 raw) + 拼图 sheet 优先,其余新图随后
        def _rank(p: Path):
            if re.fullmatch(r"page_\d+\.png", p.name):
                return (0, p.name)
            if "_raw" in p.name:
                return (2, p.name)
            return (1, p.name)
        changed.sort(key=_rank)
        pages = [p for p in changed if re.fullmatch(r"page_\d+\.png", p.name)]
        # 只回拼图+成品单页;raw 与 img2img 中间图不计入完成张数(旧版误报9/9)
        sheets = [p for p in changed if "_raw" not in p.name and p not in pages
                  and not p.name.startswith("img2img_")]
        ordered = sheets[:1] + pages
        if not ordered:
            # 同日重跑文件名相同且 mtime 未变等极端情况:退回目录现有成品
            ordered = sorted(out.glob("page_*.png"))
            ordered = [p for p in ordered if "_raw" not in p.name]
        if not ordered:
            raise RuntimeError("漫画流水线完成但未找到成品图: " + str(out)
                               + "\n" + "\n".join(lines[-8:]))
        script_info = {}
        sj = out / "script.json"
        if sj.exists():
            try:
                script_info = json.loads(sj.read_text(encoding="utf-8"))
            except Exception:
                script_info = {}
        images = []
        for i, p in enumerate(ordered):
            base = f"manga_{req.character}_{p.stem}"
            images.append({
                "path": str(p), "name": p.name,
                "kind": "sheet" if p in sheets else "page",
                "image_url": f"/api/manga/file/{tid}/{i}",
                "download_name": _download_name(base, p, tid, i),
            })
        t["result"] = {
            "character": req.character, "character2": req.character2,
            "engine": "agnes", "engine_requested": "agnes",
            "warnings": ["漫画编剧+人物锁脸图生图固定 Agnes"],
            "pages": int(req.pages),
            "theme": ((script_info.get("safety") or {}).get("display_theme")
                      or script_info.get("theme") or req.theme),
            "safety": {**_manga_safety_status(),
                       **(script_info.get("safety") or {}),
                       "character_chain": _character_chain(
                           req.character, req.character2)},
            "title": script_info.get("title") or req.title,
            "episode": script_info.get("episode"),
            "episode_title": script_info.get("episode_title"),
            "hook": script_info.get("hook"),
            "beats": [b.get("label") for b in (script_info.get("beats") or [])
                      if isinstance(b, dict)],
            "beat_coverage": script_info.get("beat_coverage") or [],
            "output_dir": str(out), "output_rel": _output_rel(out),
            "images": images, "log_tail": lines[-20:],
        }
        if hb: hb.cancel()
        t["status"] = "done"; t["progress"] = 100
        t["stage"] = "完成"; t["message"] = f"完成（已用时 {_elapsed()}s）"
    except Exception as e:
        if hb: hb.cancel()
        logger.error(f"manga 失败: {e}\n{traceback.format_exc()}")
        t["status"] = "error"; t["error"] = str(e)
        t["message"] = f"失败（阶段={t.get('stage')},已用时 {_elapsed()}s）"
        t["result"] = {"character": req.character, "character2": req.character2,
                       "images": [], "error": str(e)}

# ============================================================
# ---------- 视频页:复用 skills/video_generator Agnes 引擎 ----------
# ============================================================

_VIDEO_ASPECTS = {
    "9:16": (720, 1280), "16:9": (1280, 720), "1:1": (768, 768),
    "3:4": (768, 1024), "4:3": (1024, 768),
}

class VideoShot(BaseModel):
    duration: int = 5                # 本镜头时长秒 3-10
    action: str = ""                 # 人物动作
    camera: str = ""                 # 镜头运动
    scene: str = ""                  # 场景
    start_keyframe: str = ""         # 首帧 keyframe 描述
    end_keyframe: str = ""           # 尾帧 keyframe 描述

def _video_identity_prompt(two_people=False):
    who = "both reference people" if two_people else "the reference person"
    return ("IDENTITY ONLY from the reference image(s): extract only face, "
            f"hairstyle, age and body type of {who}. Ignore the reference "
            "pose, outfit, background, props and composition completely; "
            "do not copy the reference pose. Pose, outfit, scene and "
            "background must follow the storyboard/prompt below. "
            "参考图只提取身份:只保留脸型五官、发型、年龄感和体型;"
            "完全忽略参考图的姿态、服装、背景、道具和构图,不要复制参考姿态;"
            "姿态、服装、场景、背景严格按分镜/提示词生成。")

def _video_img_strength(req):
    """UI ref_strength=身份参考影响(低=少锁原图);图生图 strength 越高越按提示词。"""
    if getattr(req, "keep_pose", False):
        return 0.35
    ref = max(0.1, min(0.9, float(getattr(req, "ref_strength", 0.35))))
    # Agnes 对 strength 不敏感且参考图牵引强:身份模式最低0.75,
    # ref_strength越低越按分镜(0.2->0.9, 0.35->0.83, 0.9->0.75)
    return round(max(0.75, min(0.95, 1.0 - ref * 0.5)), 2)

class VideoRequest(BaseModel):
    prompt: str = ""                 # 提示词/动作描述
    scene: str = ""                  # 场景(可选,与 prompt 合并)
    character: str = "none"          # 主角 none/人物包名
    character2: str = "none"         # 第二人物 none/人物包名(双人视频)
    reference_image: Optional[str] = None  # 主角参考图 base64(手机上传)
    reference_image2: Optional[str] = None  # 第二人物参考图 base64(可选)
    ref_strength: float = 0.35  # 身份参考影响 0.1-0.9,越低越少锁参考姿态/背景
    keep_pose: bool = False     # 默认不保留参考姿态,只提取身份
    duration: int = 10               # 目标总时长秒 10/20/30/60;故事模式 0=自动
    segments: int = 1                # 段数 1-6,多段自动合并
    aspect: str = "9:16"
    mode: str = "manual"             # manual 手动 / story 故事自动分镜
    engine: str = "auto"             # auto/agent 多方案路由 / bigmodel/agnes/magichour/fal/replicate/ffmpeg
    keyframe_engine: str = "agnes"   # 无人物无参考的文生关键帧可选四引擎;有身份参考固定 Agnes
    strategy: str = "free_first"     # free_first 免费优先 / balanced / quality 质量优先
    allow_paid: bool = False         # fal/Replicate 付费方案须勾选才启用
    bgm: bool = True                 # 默认加 BGM:云端无声时自动混入 assets/music
    story: str = ""                  # 故事文本(故事模式)
    shots: Optional[List[VideoShot]] = None  # 已编辑分镜表;空=任务内自动拆
    client_request_id: Optional[str] = None

class StoryboardRequest(BaseModel):
    story: str = ""
    character: str = "none"
    character2: str = "none"
    aspect: str = "9:16"
    target_duration: int = 0         # 0=按故事自动,10/20/30/60=目标总时长

def _install_video_queue_hooks(t, P):
    """任务线程内注册 Agnes 视频队列满排队进度/取消钩子,返回 reset 函数。"""
    try:
        from api_engines.agnes import (reset_video_queue_hooks,
                                       set_video_queue_hooks)
    except Exception:
        return lambda: None
    def _cb(info):
        if t.get("skip_requested") or t.get("cancel_requested"):
            return  # 已跳过/取消,不再用旧排队文案覆盖状态
        t["queue"] = info
        t["stage"] = "video_queue"
        P(t.get("progress", 10),
          f"Agnes 视频队列满,排队等待中:第{info.get('retry')}次重试前等"
          f"{info.get('remaining_sec')}秒(已排队{info.get('elapsed_sec')}秒/"
          f"上限{info.get('max_wait_sec')}秒,可跳过此方案或取消整个任务)")
    tokens = set_video_queue_hooks(_cb, t.get("_skip_event") or t.get("_cancel_event"))
    return lambda: reset_video_queue_hooks(tokens)

def _resolve_video_character(name) -> str:
    name = str(name or "none").strip() or "none"
    if name == "none":
        return "none"
    try:
        return _resolver().resolve_character(name, root=PROJECT_ROOT).name
    except Exception as e:
        raise HTTPException(400, f"人物不存在: {name} ({e})")

@app.post("/api/video")
async def video(req: VideoRequest):
    if req.reference_image and len(req.reference_image) > 12_000_000:
        raise HTTPException(413, "参考图过大，请压缩后重试（前端应自动压缩到长边1280）")
    req.prompt = str(req.prompt or "").strip()[:500]
    req.scene = str(req.scene or "").strip()[:200]
    req.mode = str(req.mode or "manual").strip().lower()
    req.story = str(req.story or "").strip()[:3000]
    if req.mode not in ("manual", "story"):
        raise HTTPException(400, "mode 须为 manual/story")
    req.engine = str(req.engine or "auto").strip().lower()
    if req.engine not in ("auto", "agent", "bigmodel", "agnes", "magichour",
                          "fal", "replicate", "ffmpeg"):
        raise HTTPException(400, "engine 须为 auto/agent/bigmodel/agnes/magichour/fal/replicate/ffmpeg")
    try:
        req.keyframe_engine = _validate_text_engine(req.keyframe_engine)
    except ValueError as e:
        raise HTTPException(400, "keyframe_engine: " + str(e))
    req.strategy = str(req.strategy or "free_first").strip().lower()
    if req.strategy not in ("free_first", "balanced", "quality"):
        raise HTTPException(400, "strategy 须为 free_first/balanced/quality")
    req.allow_paid = bool(req.allow_paid)
    req.bgm = bool(req.bgm)
    if req.mode == "story":
        if not req.story and not req.shots:
            raise HTTPException(400, "请填写故事,或先生成分镜表")
        if req.duration not in (0, 10, 20, 30, 60):
            raise HTTPException(400, "目标时长须为 0(自动)/10/20/30/60 秒")
        if req.shots:
            req.shots = [VideoShot(**x) for x in
                         _normalize_shots([x.model_dump() for x in req.shots],
                                          req.duration)]
            req.segments = len(req.shots)
            req.duration = sum(x.duration for x in req.shots)
    else:
        if not req.prompt and not req.scene:
            raise HTTPException(400, "请填写提示词或场景")
        if req.duration not in (10, 20, 30, 60):
            raise HTTPException(400, "duration 须为 10/20/30/60 秒")
        if not (1 <= int(req.segments) <= 6):
            raise HTTPException(400, "segments 须为 1-6")
    if req.aspect not in _VIDEO_ASPECTS:
        raise HTTPException(400, "aspect 须为 " + "/".join(_VIDEO_ASPECTS))
    req.ref_strength = max(0.1, min(0.9, float(req.ref_strength or 0.35)))
    req.keep_pose = bool(req.keep_pose)
    req.character = _resolve_video_character(req.character)
    req.character2 = _resolve_video_character(req.character2)
    if req.character != "none" and req.character == req.character2:
        raise HTTPException(400, "主角与第二人物不能是同一人物")
    tid = _new_task(VIDEO_TASKS, "video")
    VIDEO_TASKS[tid]["_cancel_event"] = threading.Event()  # 取消整个任务
    VIDEO_TASKS[tid]["_skip_event"] = threading.Event()    # 只跳过当前方案
    VIDEO_TASKS[tid]["queue"] = None
    VIDEO_TASKS[tid]["engine"] = req.engine
    VIDEO_TASKS[tid]["fallback_reason"] = None
    try:
        from services.video_agent import plan_route
        VIDEO_TASKS[tid]["agent_plan"] = [
            {k: x.get(k) for k in ("id", "label", "cost", "enabled",
                                   "reason", "has_key", "model",
                                   "cooling_down")}
            for x in plan_route(PROJECT_ROOT, req.engine, req.strategy,
                                req.allow_paid)]
    except Exception as _e:
        VIDEO_TASKS[tid]["agent_plan"] = []
        logger.warning(f"video agent plan 失败: {_e}")
    VIDEO_TASKS[tid]["agent_decisions"] = []
    _task_log("video_accepted", task_id=tid,
              client_request_id=req.client_request_id,
              character=req.character, character2=req.character2,
              duration=req.duration,
              segments=req.segments, aspect=req.aspect, mode=req.mode,
              has_reference=bool(req.reference_image),
              has_reference2=bool(req.reference_image2),
              ref_strength=req.ref_strength, keep_pose=req.keep_pose,
              engine=req.engine, strategy=req.strategy,
              allow_paid=req.allow_paid, bgm=req.bgm)
    asyncio.create_task(_run_video(tid, req))
    out = _video_out_dir(req.character)
    return {"task_id": tid, "build": BUILD_ID, "status": "pending",
            "character": req.character, "character2": req.character2,
            "duration": req.duration,
            "segments": req.segments, "aspect": req.aspect,
            "output_dir": str(out),
            "agent_plan": VIDEO_TASKS[tid].get("agent_plan"),
            "safety": _safety_dict(),
            "client_request_id": req.client_request_id}

def _video_out_dir(character: str) -> Path:
    date = datetime.now().strftime("%Y%m%d")
    if character and character != "none":
        return (PROJECT_ROOT / "output" / "characters"
                / _safe_segment(character, "character") / "video" / date)
    return PROJECT_ROOT / "output" / "videos" / date

@app.get("/api/video/providers")
def video_providers():
    """Video Agent 方案状态(只报 Key 是否配置,绝不回显 Key)。"""
    from services.video_agent import provider_status
    return {"build": BUILD_ID, "providers": provider_status(PROJECT_ROOT)}

@app.get("/api/video/task/{task_id}")
async def video_status(task_id: str):
    # 状态查询走事件循环直接返回内存快照,不排队进同步线程池;
    # 云端轮询/ffmpeg 在工作线程时,手机隧道轮询也不应被拖到超时。
    return _task_response(VIDEO_TASKS, task_id)

def _video_task_or_404(task_id):
    t = VIDEO_TASKS.get(task_id)
    if not t:
        raise HTTPException(404, "task not found")
    return t

@app.post("/api/video/task/{task_id}/skip-provider")
def video_skip_provider(task_id: str):
    """取消排队=只跳过当前方案,Agent 自动切下一可用方案。"""
    t = _video_task_or_404(task_id)
    if t["status"] in ("done", "error"):
        return {"ok": False, "status": t["status"],
                "message": "任务已结束,无需跳过", "build": BUILD_ID}
    ev = t.get("_skip_event")
    if ev is None:
        ev = threading.Event(); t["_skip_event"] = ev
    ev.set()
    t["skip_requested"] = True
    t["queue"] = None
    t["stage"] = "skipping_provider"
    t["message"] = "已跳过当前方案,Agent 正在切下一可用方案…"
    _task_log("video_skip_provider_requested", task_id=task_id)
    return {"ok": True, "status": t["status"], "action": "skip_provider",
            "message": t["message"], "build": BUILD_ID}

@app.post("/api/video/task/{task_id}/cancel-task")
def video_cancel_task(task_id: str):
    """取消整个视频任务(同时唤醒排队等待)。"""
    t = _video_task_or_404(task_id)
    if t["status"] in ("done", "error"):
        return {"ok": False, "status": t["status"],
                "message": "任务已结束,无需取消", "build": BUILD_ID}
    for key in ("_cancel_event", "_skip_event"):
        ev = t.get(key)
        if ev is None:
            ev = threading.Event(); t[key] = ev
        ev.set()
    t["cancel_requested"] = True
    t["queue"] = None
    t["stage"] = "cancelling"
    t["message"] = "已请求取消整个视频任务…"
    _task_log("video_cancel_task_requested", task_id=task_id)
    return {"ok": True, "status": t["status"], "action": "cancel_task",
            "message": t["message"], "build": BUILD_ID}

@app.post("/api/video/task/{task_id}/cancel")
def video_cancel(task_id: str):
    # 兼容旧前端:旧「取消排队等待」语义=跳过当前方案,不再整任务失败
    return video_skip_provider(task_id)

@app.get("/api/video/file/{task_id}")
def video_file(task_id: str):
    t = VIDEO_TASKS.get(task_id)
    if not t or t["status"] != "done":
        raise HTTPException(404, "not ready")
    res = t.get("result") or {}
    path = Path(res.get("video_path") or "")
    if not path.exists() or path.stat().st_size == 0:
        raise HTTPException(404, "video file missing")
    return FileResponse(path, media_type="video/mp4",
                        filename=res.get("download_name") or _download_name(
                            "video", path, task_id),
                        content_disposition_type="inline")

@app.get("/api/video/keyframe/{task_id}/{idx}")
def video_keyframe(task_id: str, idx: int):
    t = VIDEO_TASKS.get(task_id)
    res = (t or {}).get("result") or {}
    paths = res.get("keyframe_paths") or []
    if not t or idx < 0 or idx >= len(paths):
        raise HTTPException(404, "keyframe not ready")
    path = Path(paths[idx])
    if not path.exists() or path.stat().st_size == 0:
        raise HTTPException(404, "keyframe file missing")
    return FileResponse(path, media_type="image/png",
                        filename=_download_name("keyframe", path, task_id, idx),
                        content_disposition_type="inline")

# ---------- 故事自动分镜:LLM 拆镜头 + keyframe + 逐段图生视频 ----------

def _safe_video_text(text, real_person=True):
    """故事/分镜敏感词改日常非露骨表达:走 core.safety 统一门。

    effective 时替换、硬黑名单恒拦截;过滤异常 fail-closed 明确抛错,
    不再异常时原样放行。需要命中数时用 _safe_video_text_info。"""
    out, _info = _safe_video_text_info(text, real_person=real_person)
    return out

def _safe_video_text_info(text, real_person=True):
    try:
        return _gate_text(str(text or ""), real_person=real_person)
    except Exception as e:
        # 已是拦截/ fail-closed 文案则原样抛;其余包装明确报错
        if "黑名单" in str(e) or "fail-closed" in str(e):
            raise
        raise RuntimeError(f"视频文本敏感过滤异常,已 fail-closed 拒绝生成: {e}") from e

def _normalize_shots(raw, target_duration: int = 0, real_person=True):
    """规范化分镜:每镜头 3-10 秒,最多 6 镜头,总时长<=60;目标时长按比例缩放。"""
    shots = []
    for x in (raw or [])[:6]:
        if not isinstance(x, dict):
            continue
        try:
            dur = int(round(float(x.get("duration") or 5)))
        except Exception:
            dur = 5
        _fields = {}
        _hits = 0
        for _k, _lim in (("action", 300), ("camera", 100), ("scene", 300),
                         ("start_keyframe", 400), ("end_keyframe", 400)):
            _raw = str(x.get(_k) or "").strip()
            if _k == "camera" and not _raw:
                _raw = "镜头平稳"
            _clean, _info = _safe_video_text_info(_raw, real_person=real_person)
            _fields[_k] = _clean[:_lim]
            _hits += int(_info.get("hit_count", 0) or 0)
        shots.append({
            "duration": max(3, min(10, dur)),
            **_fields,
            "safety_hits": _hits,
        })
    shots = [x for x in shots if x["action"] or x["start_keyframe"]]
    if not shots:
        raise ValueError("分镜为空:每镜头至少要有动作或首帧描述")
    for x in shots:
        x["action"] = x["action"] or "人物自然活动"
        x["start_keyframe"] = x["start_keyframe"] or x["action"]
        x["end_keyframe"] = x["end_keyframe"] or x["action"]
    total = sum(x["duration"] for x in shots)
    goal = int(target_duration or 0)
    if goal and total != goal:
        scale = goal / total
        for x in shots:
            x["duration"] = max(3, min(10, int(round(x["duration"] * scale))))
        # 微调到接近目标(单镜头上下限内)
        for _ in range(60):
            diff = goal - sum(x["duration"] for x in shots)
            if diff == 0:
                break
            moved = False
            for x in shots:
                if diff > 0 and x["duration"] < 10:
                    x["duration"] += 1; moved = True; break
                if diff < 0 and x["duration"] > 3:
                    x["duration"] -= 1; moved = True; break
            if not moved:
                break
    while sum(x["duration"] for x in shots) > 60 and len(shots) > 1:
        shots.pop()
    return shots

def _fallback_shots(story: str, target_duration: int = 0, real_person=True):
    """LLM 不可用时本地分镜:只取每段对应子句,不把整句原样传每镜头。

    子句先过敏感词改写(酒店->大堂喝茶、温泉->小镇休息区等),每镜头
    配不同阶段模板(出发/途中/到达休息/收尾),场景/首尾帧各不相同。
    """
    text = _safe_video_text(story, real_person=real_person).split("日常公共休闲场景")[0]
    # 先按句、再按子句拆,保证每镜头只拿到自己那一段
    clauses = [x.strip() for x in re.split(r"[。！？!?；;\n，,、]+", text)
               if x.strip() and "日常公共休闲场景" not in x]
    if not clauses:
        clauses = ["人物在明亮的公共休闲场所自然散步"]
    # 合并过短子句,最多 6 镜头;超出的并入最后一镜,不复制整句
    merged = []
    for part in clauses:
        if merged and (len(merged[-1]) < 4 or len(merged) >= 6):
            merged[-1] += "，" + part
        else:
            merged.append(part)
    beats = [("出发", "镜头缓慢推进", "人物整装出发,微笑看向镜头"),
             ("途中", "镜头平稳跟随", "人物沿路前行,欣赏沿途风景"),
             ("到达休息", "镜头缓慢横移", "人物到达目的地,在休息区坐下喝茶"),
             ("互动", "镜头固定中景", "人物自然交谈,笑容轻松"),
             ("收尾", "镜头缓慢拉远", "人物挥手告别,画面温馨收尾"),
             ("定格", "镜头固定", "人物微笑定格,阳光明亮")]
    raw = []
    for i, clause in enumerate(merged[:6]):
        beat, camera, tail = beats[min(i, len(beats) - 1)]
        scene = clause[:60]
        raw.append({
            "duration": 5,
            "action": f"{beat}:{clause[:100]}",
            "camera": camera,
            "scene": scene,
            "start_keyframe": f"{clause[:120]},动作开始的自然姿态",
            "end_keyframe": f"{tail},与上一动作自然衔接",
        })
    return _normalize_shots(raw, target_duration)

def _plan_storyboard(story: str, character: str, aspect: str,
                     target_duration: int = 0, character2: str = "none",
                     real_person=None):
    """Agnes text 拆分镜;失败回退按句拆分并带 warning。返回 (shots, source, warning)。"""
    if real_person is None:
        real_person = _character_real(character, character2)
    # 故事原文先过门;硬黑名单/fail-closed 在此抛错,不进 LLM 回退
    story = _safe_video_text(str(story or "").strip(),
                             real_person=real_person)[:3000]
    if not story:
        raise ValueError("故事为空")
    try:
        client = _llm_scene_client()
        goal = (f"总时长约 {target_duration} 秒" if target_duration
                else "总时长按故事内容自动决定(15-45 秒)")
        messages = [
            {"role": "system", "content":
             "你是短视频分镜导演。只输出 JSON,不要解释。"},
            {"role": "user", "content":
             f"把下面的故事拆成 2-6 个镜头,{goal},画幅 {aspect}。"
             "每镜头时长 3-10 秒,简单动作短、复杂动作长。"
             + ("双人出镜:exactly two people in every shot,no third person,no clones;"
              "两人身份全程不变,每镜头写清两人的动作与互动(对视/递物/并肩走/牵手等得体互动),"
              "服装场景连贯;相邻镜头首尾姿态衔接"
              if character2 != "none" else
              "人物全程同一人、单人出镜、服装场景连贯;相邻镜头首尾姿态衔接")
             + "(上一镜头尾帧≈下一镜头首帧,换场景时在 scene 写明)。"
             + ("只写日常公共休闲场景:酒店只写大堂入住/休息区喝茶,温泉只写小镇散步/足汤休息区,服装得体完整,温馨自然互动。"
              if real_person else
              "虚构人物:可写克制的艺术画氛围与场景,文字含蓄不露骨,温馨自然互动。")
             + "动作要具体可拍(肢体动作+方向+速度),镜头运动具体"
             "(推/拉/摇/跟/固定)。优雅得体、美而不色情,无文字字幕。"
             '输出格式:{"shots":[{"duration":5,"action":"...","camera":"...",'
             '"scene":"...","start_keyframe":"首帧画面描述",'
             '"end_keyframe":"尾帧画面描述"}]}\n故事:' + story},
        ]
        text = _call_llm_scene(client, messages, timeout=60)
        m = re.search(r"\{.*\}", text, re.S)
        data = json.loads(m.group(0)) if m else {}
        shots = _normalize_shots(data.get("shots"), target_duration, real_person=real_person)
        return shots, "llm", ""
    except Exception as e:
        if "黑名单" in str(e) or "fail-closed" in str(e):
            raise  # 安全拦截不回退本地分镜绕过
        logger.warning(f"故事分镜 LLM 失败,回退按句拆分: {e}")
        return (_fallback_shots(story, target_duration, real_person=real_person), "fallback",
                f"大模型分镜失败({e}),已按故事句子自动拆分,可在分镜表修改")

@app.post("/api/video/storyboard")
async def video_storyboard(req: StoryboardRequest):
    req.story = str(req.story or "").strip()[:3000]
    if not req.story:
        raise HTTPException(400, "请填写故事")
    if req.aspect not in _VIDEO_ASPECTS:
        raise HTTPException(400, "aspect 须为 " + "/".join(_VIDEO_ASPECTS))
    if req.target_duration not in (0, 10, 20, 30, 60):
        raise HTTPException(400, "target_duration 须为 0(自动)/10/20/30/60")
    character = _resolve_video_character(req.character)
    character2 = _resolve_video_character(req.character2)
    if character != "none" and character == character2:
        raise HTTPException(400, "主角与第二人物不能是同一人物")
    try:
        shots, source, warning = await asyncio.to_thread(
            _plan_storyboard, req.story, character, req.aspect,
            req.target_duration, character2)
    except Exception as e:
        if "黑名单" in str(e) or "fail-closed" in str(e):
            raise HTTPException(400, str(e))
        raise
    _task_log("storyboard_planned", character=character,
              character2=character2, source=source,
              shots=len(shots), total=sum(x["duration"] for x in shots))
    return {"build": BUILD_ID, "status": "ok", "character": character,
            "character2": character2,
            "aspect": req.aspect, "shots": shots, "source": source,
            "warning": warning,
            "safety": {**_safety_dict(hit_count=sum(
                int(x.get("safety_hits", 0) or 0) for x in shots)),
                       "character_chain": _character_chain(character, character2)},
            "total_duration": sum(x["duration"] for x in shots)}


def _pick_bgm():
    """assets/music 随机一首 BGM;无则 None。"""
    import random as _rnd
    music = PROJECT_ROOT / "assets" / "music"
    try:
        files = [x for x in music.glob("*.mp3") if x.stat().st_size > 0]
    except Exception:
        files = []
    return _rnd.choice(files) if files else None

def _ffmpeg_ken_burns(images, durations, out_path, width, height,
                      bgm_enabled=True):
    """ffmpeg Ken Burns 动态图片视频:推拉摇移+xfade转场+BGM可选。
    返回 (Path, bgm_name)。images 为图片路径列表。"""
    from services.image_to_video import ImageToVideo
    imgs = [Path(x) for x in images if x and Path(x).exists()]
    if not imgs:
        raise RuntimeError("ffmpeg 兜底没有可用图片(keyframe/参考图)")
    bgm = _pick_bgm() if bgm_enabled else None
    out_path = Path(out_path)
    ImageToVideo().build(
        imgs, out_path, per_image=float(durations[0]) if durations else 5.0,
        size=f"{width}x{height}", bgm=bgm, fade=0.5,
        durations=[float(x) for x in durations], ken_burns=True)
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise RuntimeError("ffmpeg 合成未产出 MP4")
    return out_path, (bgm.name if bgm else "")

def _mux_bgm(video_path, bgm_enabled=True):
    """给已合并 MP4 加 BGM(随机 assets/music);失败保留原片,返回 bgm 名。"""
    if not bgm_enabled:
        return "", Path(video_path)
    bgm = _pick_bgm()
    if not bgm:
        return "", Path(video_path)
    import subprocess
    import uuid as _uuid
    tmp = Path(video_path).with_suffix(f".bgm-{_uuid.uuid4().hex[:8]}.mp4")
    _dur = _probe_duration(video_path)
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", str(video_path),
         "-stream_loop", "-1", "-i", str(bgm),
         *(["-t", f"{_dur:.3f}"] if _dur else []), "-shortest",
         "-map", "0:v:0", "-map", "1:a:0",
         "-af", "volume=0.6,afade=t=in:st=0:d=1",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(tmp)],
        capture_output=True, timeout=300)
    if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
        # Windows 目标被播放器占用时 replace 报 WinError5,不能让整任务失败:
        # 重试几次,仍失败就保留 .bgm 文件作为最终交付路径返回。
        import time as _t
        for _ in range(5):
            try:
                tmp.replace(video_path); return bgm.name, Path(video_path)
            except OSError:
                _t.sleep(1)
        logger.warning(f"BGM 替换被占用,保留带BGM文件交付: {tmp}")
        return bgm.name, tmp
    logger.warning("BGM 混音失败: "
                   + r.stderr.decode("utf-8", "ignore")[-500:])
    try: tmp.unlink()
    except Exception: pass
    return "", Path(video_path)

def _probe_has_audio(path):
    """ffprobe 查是否有音频流;失败返回 False 并记日志。"""
    import subprocess, json as _json
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type", "-of", "json", str(path)],
            capture_output=True, timeout=30)
        data = _json.loads(r.stdout.decode("utf-8", "ignore") or "{}")
        return bool(data.get("streams"))
    except Exception as e:
        logger.warning(f"ffprobe 音频流校验失败 {path}: {e}")
        return False

def _ensure_audio(video_path, bgm_enabled=True):
    """交付前保证有音频流:已有音频保留;无音频且 BGM 开则混入随机 BGM;
    BGM 关/无音乐/混音失败则加静音 AAC 轨。返回 (bgm_name, path, status)。"""
    video_path = Path(video_path)
    if _probe_has_audio(video_path):
        return "", video_path, "已有音频流"
    if bgm_enabled:
        bgm_name, out = _mux_bgm(video_path, True)
        if bgm_name and _probe_has_audio(out):
            return bgm_name, out, f"已混入 BGM:{bgm_name}"
        logger.warning(f"BGM 未混入 {video_path.name},改加静音轨")
    import subprocess
    import uuid as _uuid
    tmp = video_path.with_suffix(f".silent-{_uuid.uuid4().hex[:8]}.mp4")
    dur = _probe_duration(video_path) or 5
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", str(video_path),
         "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
         "-t", f"{dur:.3f}", "-map", "0:v:0", "-map", "1:a:0",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", str(tmp)],
        capture_output=True, timeout=300)
    if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0 \
            and _probe_has_audio(tmp):
        import time as _t
        for _ in range(5):
            try:
                tmp.replace(video_path)
                return "", video_path, "无 BGM,已加静音音频轨"
            except OSError:
                _t.sleep(1)
        return "", tmp, "无 BGM,已加静音音频轨(原文件被占用,交付新文件)"
    logger.warning("静音轨添加失败: "
                   + r.stderr.decode("utf-8", "ignore")[-500:])
    try: tmp.unlink()
    except Exception: pass
    return "", video_path, "⚠️无音频流且补轨失败"

def _video_fallback_worthy(e) -> bool:
    """Agnes 队列满/超时/引擎不可用/503 等失败值得切 ffmpeg。"""
    msg = str(e)
    return any(k in msg for k in (
        "video_queue_full", "队列满", "排队等待超过上限", "503",
        "引擎不可用", "暂时失败", "暂时不可用", "超时", "timeout",
        "全部镜头视频生成失败", "Agnes 视频生成失败"))


def _probe_duration(path):
    """ffprobe 读 MP4 时长(秒);失败返回 None,不静默假装正常。"""
    import subprocess, json as _json
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=duration", "-of", "json", str(path)],
            capture_output=True, timeout=30)
        data = _json.loads(r.stdout.decode("utf-8", "ignore") or "{}")
        vals = []
        fmt = (data.get("format") or {}).get("duration")
        if fmt: vals.append(float(fmt))
        for st in data.get("streams") or []:
            if st.get("duration"): vals.append(float(st["duration"]))
        return max(vals) if vals else None
    except Exception as e:
        logger.warning(f"ffprobe 时长校验失败 {path}: {e}")
        return None

def _enforce_segment_duration(path, target):
    """每段下载/补段后校验时长,超目标自动裁剪到目标秒数。"""
    import subprocess
    path = Path(path); target = float(target or 0)
    if target <= 0 or not path.exists():
        return path
    actual = _probe_duration(path)
    if actual is None:
        logger.warning(f"段时长未知,保留原文件 {path} 目标{target}s")
        return path
    if actual <= target + 0.35:
        return path
    logger.warning(f"段时长异常 {path.name}: {actual:.1f}s > 目标{target}s,"
                   "自动裁剪")
    tmp = path.with_suffix(".trim.mp4")
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", str(path), "-t", f"{target:.3f}",
         "-map", "0:v:0", "-map", "0:a?",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
         "-c:a", "aac", "-shortest", str(tmp)],
        capture_output=True, timeout=300)
    if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
        tmp.replace(path)
        logger.info(f"段已裁剪 {path.name} -> {_probe_duration(path)}s")
    else:
        logger.warning("段裁剪失败,保留原文件: "
                       + r.stderr.decode("utf-8", "ignore")[-300:])
        try: tmp.unlink()
        except Exception: pass
    return path

def _merge_mp4_reencode(files, out_path, targets=None, width=720, height=1280) -> bool:
    """ffmpeg concat + 重编码合并(各段编码参数可能不同,copy 易失败)。"""
    import subprocess
    if targets:  # 合并前统一每段时长
        files = [str(_enforce_segment_duration(f, t))
                 for f, t in zip(files, targets)]
    if len(files) == 1:
        import shutil as _sh
        _sh.copyfile(files[0], out_path)
        return True
    # 各段规格可能不同(Magic Hour 640x640/24fps、ffmpeg补段720x1280/30fps、
    # BigModel 1080x1920):concat demuxer 不统一会丢帧/黑屏(实测第3段起空白
    # 只剩BGM)。逐段 scale+pad+fps+settb 统一后再 concat filter。
    inputs=[]; filt=[]
    for i,f in enumerate(files):
        inputs += ["-i", str(f)]
        filt.append(f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,"
                    f"settb=AVTB,format=yuv420p[v{i}]")
    filt.append("".join(f"[v{i}]" for i in range(len(files)))
                + f"concat=n={len(files)}:v=1:a=0[vout]")
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filt),
             "-map", "[vout]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-r", "30", "-an", str(out_path)],
            capture_output=True, timeout=600)
        ok = (r.returncode == 0 and Path(out_path).exists()
              and Path(out_path).stat().st_size > 0)
        if not ok:
            logger.warning("ffmpeg 合并失败: "
                           + r.stderr.decode("utf-8", "ignore")[-500:])
        return ok
    except Exception as e:
        logger.warning(f"ffmpeg 合并异常: {e}")
        return False
    finally:
        pass

async def _run_video_story(tid: str, req: VideoRequest, P):
    """故事模式:拆分镜(或用已编辑表)-> 生成 keyframe 链 -> 逐段图生视频 -> 合并。"""
    t = VIDEO_TASKS[tid]
    out = _video_out_dir(req.character)
    out.mkdir(parents=True, exist_ok=True)
    width, height = _VIDEO_ASPECTS[req.aspect]
    warnings = []

    def _do():
        _reset_queue_hooks = _install_video_queue_hooks(t, P)
        try:
            return _do_inner()
        finally:
            _reset_queue_hooks()

    def _do_inner():
        import shutil as _sh
        from PIL import Image as PILImage
        _video_real = bool(req.reference_image or req.reference_image2
                           or _character_real(req.character, req.character2))
        t["safety"] = {**_safety_dict(),
                       "character_chain": _character_chain(
                           req.character, req.character2)}
        if req.shots:
            shots = _normalize_shots([x.model_dump() for x in req.shots],
                                     0, real_person=_video_real)
            source = "edited"
        else:
            P(5, "大模型拆分镜中…")
            shots, source, warn = _plan_storyboard(
                req.story, req.character, req.aspect, req.duration,
                req.character2, real_person=_video_real)
            if warn:
                warnings.append(warn)
        total = sum(x["duration"] for x in shots)
        P(8, f"分镜 {len(shots)} 镜头/共{total}秒,生成关键帧…")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        work = out / f"story_{stamp}_{tid[:6]}"
        kf_dir = work / "keyframes"; seg_dir = work / "segments"
        kf_dir.mkdir(parents=True, exist_ok=True)
        seg_dir.mkdir(parents=True, exist_ok=True)
        # 人物/上传参考:每人只传 1 张;双人共 2 张锁脸
        def _save_upload(data, name):
            raw = base64.b64decode(data.split(",", 1)[-1])
            p = kf_dir / name
            PILImage.open(io.BytesIO(raw)).convert("RGB").save(p, quality=92)
            return str(p)
        base_refs = [None, None]
        if req.reference_image:
            up = _save_upload(req.reference_image, "_upload_ref.jpg")
            base_refs[0] = up if req.keep_pose else _video_face_crop_ref(up, kf_dir)
        if req.reference_image2:
            up2 = _save_upload(req.reference_image2, "_upload_ref2.jpg")
            base_refs[1] = up2 if req.keep_pose else _video_face_crop_ref(up2, kf_dir)
        profiles = [None, None]; identity = ""
        sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
        from character_resolver import (build_duo_prompt, build_solo_prompt,
                                        resolve_character, select_refs)
        for idx, cname in enumerate((req.character, req.character2)):
            if cname == "none":
                continue
            profiles[idx] = resolve_character(cname, root=PROJECT_ROOT)
            if base_refs[idx] is None:
                refs = select_refs(profiles[idx],
                                   scene=_safe_video_text(req.story, real_person=_video_real), outfit="",
                                   count=1)
                if not refs:
                    raise RuntimeError(f"人物 {cname} 没有可用参考图")
                base_refs[idx] = _video_face_crop_ref(refs[0], kf_dir)
        base_refs = [x for x in base_refs if x]
        two_people = len(base_refs) >= 2 or req.character2 != "none" \
            or bool(req.reference_image2)
        # 身份只取 identity/body/negative,不带 profile 默认场景/服装/视角,
        # 否则默认日常场景与分镜场景冲突,模型回退参考图室内姿态。
        _id_parts = []
        for _prof in profiles:
            if _prof is not None:
                _id_parts.append("。".join(x for x in (
                    getattr(_prof, "identity", ""),
                    getattr(_prof, "body", ""),
                    getattr(_prof, "negative", "")) if x))
        identity = "。".join(_id_parts)
        # 关键帧规则:有身份参考=图生图固定 Agnes;无参考文生关键帧可选
        kf_actual, kf_warn = _resolve_image_engine(
            req.keyframe_engine, bool(base_refs))
        if kf_warn:
            warnings.append(kf_warn)
            logger.warning(f"[keyframe] {kf_warn}")
        kf_engines_used = []
        from skills.image_generator.skill import ImageGenerator
        img_gen = ImageGenerator({"output_dir": str(kf_dir),
                                  "engine": kf_actual,
                                  "auto_fallback": False})
        solo = (("exactly two people in the frame, no third person, "
                 "no clones, no duplicated faces. 画面中恰好两个人:"
                 "第一张参考图是第一位、第二张参考图是第二位,"
                 "各自保持脸型五官与身份不变,两人自然互动,"
                 "优雅得体、美而不色情,无文字无水印。")
                if two_people else
                ("exactly one person in the frame, solo, no second person, "
                 "no clone. 画面中只能有一个人,保持参考图同一人的脸型五官"
                 "与身份不变,优雅得体、美而不色情,无文字无水印。"))

        def _expand_scene(scene, desc):
            text = f"{scene} {desc}"
            extra = []
            if "骑行" in text:
                extra.append("户外河边骑行道,完整自行车入镜,双手扶车把双脚踩踏板,河水树木远山,自然日光,运动休闲服装,全身动态抓拍")
            if "游泳" in text:
                extra.append("户外泳池边,蓝色池水和泳道线,日常泳池休闲服装,明亮日光,全身")
            if "温泉" in text or "足汤" in text:
                extra.append("温泉小镇休息区,木质长椅和茶杯,日常休闲服装,窗外小镇街道")
            if "酒店" in text:
                extra.append("酒店大堂和休息区窗边,沙发茶几,日常优雅服装")
            if "吃饭" in text or "喝酒" in text or "餐厅" in text:
                extra.append("餐厅餐桌,菜肴和酒杯,暖色灯光,日常优雅服装")
            return "。".join(extra)

        def make_keyframe(desc, scene, ref_path, label):
            # 场景/动作放最前面,身份约束在后;明确禁止参考图姿态场景
            prompt = (f"场景:{scene or '与故事一致'}。{_expand_scene(scene, desc)}。画面:{desc}。"
                      + solo + ("" if req.keep_pose else
                                _video_identity_prompt(two_people)
                                + "不要室内瑜伽姿态,不要复制参考图的"
                                  "室内背景和服装,除非分镜明确要求瑜伽。")
                      + identity)
            prompt, _ki = _gate_text(prompt, real_person=_video_real)
            t["safety"] = _merge_safety(t.get("safety"), _ki)
            logger.info(f"[keyframe {label}] strength="
                        f"{_video_img_strength(req)} prompt={prompt[:220]}")
            refs = ref_path if isinstance(ref_path, list) else \
                ([ref_path] if ref_path else [])
            try:
                if refs:
                    # 带参考图(含上一尾帧续接)=图生图,固定 Agnes
                    kf_engines_used.append("agnes")
                    r = img_gen.generate_from_image(
                        prompt, refs, strength=_video_img_strength(req),
                        width=width, height=height, engine="agnes")
                else:
                    kf_engines_used.append(kf_actual)
                    r = img_gen.generate(prompt, engine=kf_actual)
                path = (r.get("result") or {}).get("image_path") \
                    if isinstance(r, dict) else None
                if not path or not Path(path).exists():
                    raise RuntimeError(str((r or {}).get("error") or r)[:200])
                dst = kf_dir / f"{label}.png"
                PILImage.open(path).convert("RGB").save(dst)
                return str(dst)
            except Exception as e:
                if "黑名单" in str(e) or "fail-closed" in str(e):
                    raise
                warnings.append(f"关键帧 {label} 生成失败({e}),"
                                + ("已回退参考图" if req.keep_pose else
                                   "身份模式不回退整张参考图,改文生视频避免锁姿态"))
                logger.warning(f"keyframe {label} 失败: {e}")
                return refs[0] if (refs and req.keep_pose) else None

        # keyframe 链:镜头首帧 -> 尾帧;同场景下一镜头首帧复用上一尾帧
        kf_paths = []
        prev_end = None; prev_scene = None
        for i, shot in enumerate(shots):
            P(8 + int(22 * i / len(shots)),
              f"生成关键帧 镜头{i+1}/{len(shots)}…")
            if prev_end and shot["scene"] == prev_scene:
                start = prev_end
            else:
                start = make_keyframe(shot["start_keyframe"], shot["scene"],
                                      base_refs, f"shot{i+1:02d}_start")
            end_refs = (start or base_refs) if req.keep_pose else base_refs
            end = make_keyframe(shot["end_keyframe"], shot["scene"],
                                end_refs, f"shot{i+1:02d}_end")
            shot["start_keyframe_path"] = start or ""
            shot["end_keyframe_path"] = end or ""
            for pth in (start, end):
                if pth and pth not in kf_paths:
                    kf_paths.append(pth)
            prev_end, prev_scene = end, shot["scene"]
        (work / "storyboard.json").write_text(json.dumps(
            {"story": req.story, "character": req.character,
             "character2": req.character2, "ref_strength": req.ref_strength,
             "keep_pose": req.keep_pose,
             "aspect": req.aspect, "source": source, "shots": shots,
             "warnings": warnings}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        # 逐段图生视频:Video Agent 多方案自动路由
        from services.video_agent import VideoAgent, cloud_segment
        agent = VideoAgent(
            PROJECT_ROOT, req.engine, req.strategy, req.allow_paid,
            progress=lambda m: P(t.get("progress", 30), m),
            cancel_event=t.get("_cancel_event"),
            skip_event=t.get("_skip_event"))
        t["agent_plan"] = agent.plan_summary()
        t["agent_decisions"] = agent.decisions
        P(30, "Agent 路由:" + " → ".join(
            f"{x['label']}{'' if x['enabled'] else '(跳过:' + x['reason'] + ')'}"
            for x in agent.plan_summary()))
        # ffmpeg 手动引擎:直接用 keyframe 链做 Ken Burns,不碰云端
        if req.engine == "ffmpeg":
            P(40, "ffmpeg Ken Burns 动态图片视频合成中(免费本地)…")
            t["engine"] = "ffmpeg"
            imgs, durs = [], []
            for shot in shots:
                pair = [x for x in (shot["start_keyframe_path"],
                                    shot["end_keyframe_path"]) if x]
                if not pair:
                    pair = kf_paths[:1]
                for x in pair:
                    imgs.append(x); durs.append(shot["duration"] / len(pair))
            final = out / f"story_{stamp}_{tid[:6]}.mp4"
            final, bgm_name = _ffmpeg_ken_burns(
                imgs, durs, final, width, height, req.bgm)
            warnings.append("引擎:ffmpeg Ken Burns 动态图片视频(手动选择)"
                            + (f",BGM:{bgm_name}" if bgm_name else ",无BGM"))
            return shots, source, total, final, kf_paths, [], work
        from skills.video_generator.skill import VideoGenerator
        gen = VideoGenerator({"engine": "agnes", "output_dir": str(seg_dir),
                              "segment_duration": 10,
                              "video_width": width, "video_height": height})
        seg_files, seg_targets, failed = [], [], []
        engines_used = []
        for i, shot in enumerate(shots):
            P(32 + int(55 * i / len(shots)),
              f"生成视频 镜头{i+1}/{len(shots)}({shot['duration']}秒)…")
            _task_log("video_segment_started", task_id=tid,
                      segment=i + 1, segments=len(shots),
                      engine=req.engine)
            # 场景/动作放最前:BigModel prompt 上限1000字,身份长文本在前
            # 会把动作截掉导致内容不对。
            prompt = (f"场景:{shot['scene'] or '与故事一致'}"
                      + f"。动作:{shot['action']}"
                      + f"。镜头运动:{shot['camera']}"
                      + f"。从首帧画面「{shot['start_keyframe']}」自然运动到"
                      + f"尾帧画面「{shot['end_keyframe']}」,动作连贯完整,"
                      + solo + identity
                      + "画面连贯,无文字无水印无字幕。")
            prompt, _spi = _gate_text(prompt, real_person=_video_real)
            t["safety"] = _merge_safety(t.get("safety"), _spi)
            dst = seg_dir / f"segment_{i+1:02d}.mp4"
            pair = [x for x in (shot["start_keyframe_path"],
                                shot["end_keyframe_path"]) if x]

            def _agnes_shot(shot=shot, prompt=prompt, dst=dst):
                if not getattr(gen, "_video_engine", None):
                    raise RuntimeError(
                        "Agnes 视频引擎不可用:"
                        + (getattr(gen, "_video_engine_error", "")
                           or "未知初始化错误"))
                ref_img = None
                if shot["start_keyframe_path"]:
                    ref_img = PILImage.open(
                        shot["start_keyframe_path"]).convert("RGB")
                result = gen.generate(
                    prompt=prompt, duration=shot["duration"],
                    segment_duration=shot["duration"],
                    width=width, height=height, reference_image=ref_img)
                if not isinstance(result, dict) \
                        or result.get("status") != "success":
                    raise RuntimeError(str((result or {}).get("error") or result))
                path = Path((result.get("result") or {}).get("video_path")
                            or "")
                if not path.is_absolute():
                    path = (PROJECT_ROOT / path).resolve()
                if not path.exists() or path.stat().st_size == 0:
                    raise RuntimeError("返回成功但未找到 MP4: " + str(path))
                if path.resolve() != dst.resolve():
                    _sh.copyfile(path, dst)
                return str(dst)

            def _cloud_shot(provider, shot=shot, prompt=prompt, dst=dst):
                return str(cloud_segment(
                    provider, prompt, shot["duration"],
                    shot["start_keyframe_path"] or None,
                    shot["end_keyframe_path"] or None, dst,
                    progress=lambda m: P(t.get("progress", 30), m),
                    width=width, height=height))

            def _ffmpeg_shot(shot=shot, dst=dst, pair=pair):
                if not pair:
                    raise RuntimeError("ffmpeg 兜底没有可用 keyframe")
                _ffmpeg_ken_burns(
                    pair, [shot["duration"] / len(pair)] * len(pair),
                    dst, width, height, bgm_enabled=False)
                return str(dst)

            callbacks = {"agnes": _agnes_shot, "ffmpeg": _ffmpeg_shot}
            for _pid in ("bigmodel", "magichour", "fal", "replicate"):
                callbacks[_pid] = (lambda p=_pid: _cloud_shot(p))
            try:
                pid, seg_path = agent.attempt(
                    callbacks, label=f"镜头{i+1}")
                seg_path = str(_enforce_segment_duration(
                    seg_path, shot["duration"]))
                seg_files.append(seg_path); seg_targets.append(shot["duration"])
                _task_log("video_segment_completed", task_id=tid,
                          segment=i + 1, provider=pid,
                          path=str(seg_path))
                P(32 + int(55 * (i + 1) / len(shots)),
                  f"镜头{i+1}/{len(shots)}完成({pid}),"
                  + ("继续下一镜头…" if i < len(shots) - 1 else "准备合并…"))
                shot["segment_path"] = seg_path
                shot["engine"] = pid
                if pid not in engines_used:
                    engines_used.append(pid)
                t["engine"] = "+".join(engines_used)
            except Exception as e:
                if t.get("cancel_requested"):
                    raise RuntimeError("已取消整个视频任务") from e
                logger.warning(f"story 镜头{i+1} 全部方案失败: {e}")
                # 最后防线:ffmpeg 用 keyframe 补这一段,不整任务失败;
                # 已有段+补段一起合并交付。补段也失败才记 failed,
                # 后面仍用已有段合并部分成功。
                try:
                    seg_path = str(_enforce_segment_duration(
                        _ffmpeg_shot(), shot["duration"]))
                    seg_files.append(seg_path); seg_targets.append(shot["duration"])
                    shot["segment_path"] = seg_path
                    shot["engine"] = "ffmpeg"
                    if "ffmpeg" not in engines_used:
                        engines_used.append("ffmpeg")
                    t["engine"] = "+".join(engines_used)
                    warnings.append(
                        f"镜头{i+1} 云端失败,已用 ffmpeg keyframe 补段: {e}")
                    _task_log("video_segment_completed", task_id=tid,
                              segment=i + 1, provider="ffmpeg_fill",
                              path=str(seg_path))
                    P(32 + int(55 * (i + 1) / len(shots)),
                      f"镜头{i+1}/{len(shots)}已用 ffmpeg 补段完成…")
                    if i < len(shots) - 1:
                        import time as _t; _t.sleep(3)
                    continue
                except Exception as fe:
                    logger.warning(f"story 镜头{i+1} ffmpeg 补段也失败: {fe}")
                    warnings.append(f"镜头{i+1} ffmpeg 补段失败: {fe}")
                failed.append(i + 1)
                _task_log("video_segment_failed", task_id=tid,
                          segment=i + 1, error=str(e))
                warnings.append(f"镜头{i+1} 视频生成失败: {e}")
            if i < len(shots) - 1:
                import time as _t; _t.sleep(3)
        if engines_used and engines_used != ["agnes"]:
            t["fallback_reason"] = "Agent 路由实际使用:" + "+".join(engines_used)
        if not seg_files:
            raise RuntimeError("全部镜头视频生成失败: "
                               + "; ".join(warnings))
        if failed:
            warnings.append(
                f"部分成功:已生成{len(seg_files)}/{len(shots)}段,"
                f"失败镜头{failed},用已有段合并交付")
        P(90, "合并视频片段…" if not failed else
          f"部分成功合并已有{len(seg_files)}段…")
        final = out / f"story_{stamp}_{tid[:6]}.mp4"
        if not _merge_mp4_reencode(seg_files, final, seg_targets, width, height):
            warnings.append("合并失败,已交付第一段视频,各段在 segments 目录")
            _sh.copyfile(seg_files[0], final)
        # BigModel 默认 with_audio=0、合并 concat a=0:云端成片常无音频流。
        # 不再只 ffmpeg 兜底才加 BGM,所有引擎交付前统一补音频。
        P(95, "检查音频流并混入 BGM…")
        bgm_name, final, audio_status = _ensure_audio(final, req.bgm)
        warnings.append(audio_status)
        return (shots, source, total, final, kf_paths, failed, work,
                bgm_name, audio_status, kf_actual,
                sorted(set(kf_engines_used)))

    loop = asyncio.get_running_loop()
    try:
        (shots, source, total, final, kf_paths, failed, work,
         bgm_name, audio_status, kf_actual, kf_engines_used) = \
            await asyncio.wait_for(loop.run_in_executor(None, _do),
                                   timeout=29 * 60)
    except asyncio.TimeoutError:
        raise RuntimeError("故事视频超过29分钟未返回,已停止等待;"
                           "任务可能仍在后台运行,请稍后到输出目录查看: "
                           + str(out))
    base = (f"story_{req.character}" if req.character != "none"
            else "story")
    t["result"] = {
        "mode": "story", "engine": t.get("engine") or req.engine,
        "engine_requested": req.engine, "strategy": req.strategy,
        "keyframe_engine": kf_actual,
        "keyframe_engine_requested": req.keyframe_engine,
        "keyframe_engines_used": kf_engines_used,
        "allow_paid": req.allow_paid,
        "agent_plan": t.get("agent_plan"),
        "agent_decisions": t.get("agent_decisions") or [], "bgm": req.bgm,
        "bgm_name": bgm_name, "audio_status": audio_status,
        "fallback_reason": t.get("fallback_reason"),
        "ref_strength": req.ref_strength,
        "keep_pose": req.keep_pose, "character": req.character,
        "character2": req.character2,
        "story": _safe_video_text(req.story, real_person=bool(
            req.reference_image or req.reference_image2
            or _character_real(req.character, req.character2))),
        "character_chain": _character_chain(req.character, req.character2),
        "safety": _merge_safety(
            t.get("safety"),
            {"hit_count": sum(int(x.get("safety_hits", 0) or 0)
                              for x in shots)}),
        "aspect": req.aspect, "width": width, "height": height,
        "duration": total, "segments": len(shots) - len(failed),
        "segments_requested": len(shots), "partial": bool(failed),
        "failed_shots": failed, "storyboard_source": source,
        "shots": shots, "warnings": warnings,
        "keyframe_paths": kf_paths,
        "keyframes": [{"url": f"/api/video/keyframe/{tid}/{i}",
                       "name": Path(pth).name}
                      for i, pth in enumerate(kf_paths)],
        "video_path": str(final), "video_name": final.name,
        "video_url": f"/api/video/file/{tid}",
        "download_name": _download_name(base, final, tid),
        "size_bytes": final.stat().st_size,
        "output_dir": str(out), "output_rel": _output_rel(out),
        "work_dir": str(work),
    }
    t["status"] = "done"; t["progress"] = 100
    t["message"] = ("完成" if not failed else
                    f"完成(部分镜头失败:{failed})")


async def _run_video(tid: str, req: VideoRequest):
    """线程跑 VideoGenerator(Agnes 文生/图生视频,多段合并),日志映射进度。
    引擎不可用/生成失败明确报错,不假装成功。"""
    t = VIDEO_TASKS[tid]
    def P(p, msg=""):
        if p > t.get("progress", 0):
            t["progress"] = p
        if msg:
            t["message"] = msg
        t["updated_at"] = datetime.now().isoformat(timespec="seconds")
    try:
        t["status"] = "running"; P(3, "视频准备中…")
        if req.mode == "story":
            await _run_video_story(tid, req, P)
            return
        out = _video_out_dir(req.character)
        out.mkdir(parents=True, exist_ok=True)
        width, height = _VIDEO_ASPECTS[req.aspect]
        segments = int(req.segments)
        segment_duration = max(5, min(10, -(-int(req.duration) // segments)))
        total_duration = segment_duration * segments

        def _do():
            _reset_queue_hooks = _install_video_queue_hooks(t, P)
            try:
                return _do_inner()
            finally:
                _reset_queue_hooks()

        def _do_inner():
            from PIL import Image as PILImage
            ref_imgs = [None, None]
            ref_source = ""
            for idx, data in enumerate((req.reference_image,
                                        req.reference_image2)):
                if data:
                    raw = base64.b64decode(data.split(",", 1)[-1])
                    ref_imgs[idx] = PILImage.open(
                        io.BytesIO(raw)).convert("RGB")
                    ref_source = "upload"
            _video_real = bool(req.reference_image or req.reference_image2
                               or _character_real(req.character, req.character2))
            _scene_clean, _sci = _safe_video_text_info(
                req.scene, real_person=_video_real)
            _prompt_clean, _pri = _safe_video_text_info(
                req.prompt, real_person=_video_real)
            t["safety"] = _merge_safety(
                _merge_safety(t.get("safety"), _sci), _pri)
            prompt = "，".join(x for x in (_scene_clean, _prompt_clean) if x)
            profiles = [None, None]
            sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
            from character_resolver import (build_duo_prompt,
                                            build_solo_prompt,
                                            resolve_character, select_refs)
            for idx, cname in enumerate((req.character, req.character2)):
                if cname == "none":
                    continue
                profiles[idx] = resolve_character(cname, root=PROJECT_ROOT)
                if ref_imgs[idx] is None:
                    refs = select_refs(profiles[idx], scene=prompt,
                                       outfit="", count=1)
                    if not refs:
                        raise RuntimeError(f"人物 {cname} 没有可用参考图")
                    ref_imgs[idx] = PILImage.open(
                        str(refs[0])).convert("RGB")
                    ref_source = "character"
            ref_list = [x for x in ref_imgs if x is not None]
            two_people = len(ref_list) >= 2 or req.character2 != "none" \
                or bool(req.reference_image2)
            # 首帧规则:有人物/参考图=图生图固定 Agnes;无参考文生首帧可选
            kf_actual, kf_warn = _resolve_image_engine(
                req.keyframe_engine, bool(ref_list))
            kf_warnings = [kf_warn] if kf_warn else []
            if kf_warn:
                logger.warning(f"[keyframe] {kf_warn}")
            kf_info = {"keyframe_engine": kf_actual,
                       "keyframe_engine_requested": req.keyframe_engine,
                       "keyframe_warnings": kf_warnings}
            if ref_list and not req.keep_pose:
                # 身份模式:脸部裁剪 -> 按提示词生成首帧 keyframe -> 图生视频
                if profiles[0] is not None and profiles[1] is not None:
                    identity = build_duo_prompt(profiles[0], profiles[1],
                                                scene=_scene_clean)
                elif profiles[0] is not None or profiles[1] is not None:
                    only = profiles[0] or profiles[1]
                    try:
                        identity = build_solo_prompt(only, scene=prompt,
                                                     outfit="")
                    except Exception:
                        identity = f"人物:{only.label}"
                else:
                    identity = ("第一张参考图是第一位,第二张是第二位"
                                if two_people else "参考图中的同一位人物")
                people = ("exactly two people, no third person, no clones. "
                          "画面恰好两个人,各自保持身份,自然互动。"
                          if two_people else
                          "exactly one person, solo, no second person, "
                          "no clone. 画面只能一个人。")
                import tempfile
                from skills.image_generator.skill import ImageGenerator
                with tempfile.TemporaryDirectory() as td:
                    paths = []
                    for i, im in enumerate(ref_list[:2]):
                        pth = Path(td) / f"ref{i+1}.jpg"
                        im.save(pth, quality=92)
                        paths.append(_face_crop_ref(str(pth), td))
                    r = ImageGenerator(
                        {"output_dir": td, "engine": "agnes",
                         "auto_fallback": False}).generate_from_image(
                        _gate_text(people + _video_identity_prompt(two_people)
                                   + identity
                                   + "。场景:" + (_scene_clean or "与视频一致")
                                   + "。画面:" + prompt,
                                   real_person=_video_real)[0], paths,
                        strength=_video_img_strength(req), engine="agnes")
                    kp = (r.get("result") or {}).get("image_path") \
                        if isinstance(r, dict) else None
                    if not kp or not Path(kp).exists():
                        raise RuntimeError("身份首帧 keyframe 生成失败: "
                                           + str((r or {}).get("error") or r)[:200])
                    ref_img = PILImage.open(kp).convert("RGB"); ref_img.load()
                prompt = (people + _video_identity_prompt(two_people)
                          + identity + "。以已生成的首帧为准,保持身份不变。"
                          "视频内容:" + prompt)
            elif two_people and len(ref_list) >= 2:
                # 双人首帧:两张参考(每人1张)生成同框 keyframe 再图生视频
                if profiles[0] is not None and profiles[1] is not None:
                    identity = build_duo_prompt(profiles[0], profiles[1],
                                                scene=_scene_clean)
                else:
                    identity = "第一张参考图是第一位,第二张参考图是第二位"
                duo = ("exactly two people in the frame, no third person, "
                       "no clones, no duplicated faces. 画面中恰好两个人,"
                       "各自保持参考图脸型五官与身份不变,两人自然互动,"
                       "优雅得体、美而不色情,无文字无水印。")
                try:
                    import tempfile
                    from skills.image_generator.skill import ImageGenerator
                    with tempfile.TemporaryDirectory() as td:
                        paths = []
                        for i, im in enumerate(ref_list[:2]):
                            p = Path(td) / f"ref{i+1}.jpg"
                            im.save(p, quality=92); paths.append(str(p))
                        r = ImageGenerator(
                            {"output_dir": td, "engine": "agnes",
                             "auto_fallback": False}).\
                            generate_from_image(
                                _gate_text(duo + identity + "。场景:"
                                           + (_scene_clean or "与视频一致")
                                           + "。画面:" + prompt,
                                           real_person=_video_real)[0], paths,
                                strength=_video_img_strength(req),
                                engine="agnes")
                        kp = (r.get("result") or {}).get("image_path") \
                            if isinstance(r, dict) else None
                        if not kp or not Path(kp).exists():
                            raise RuntimeError("双人首帧生成失败")
                        ref_img = PILImage.open(kp).convert("RGB")
                        ref_img.load()
                except Exception as e:
                    if "黑名单" in str(e) or "fail-closed" in str(e):
                        raise
                    logger.warning(f"双人首帧生成失败,回退左右拼图: {e}")
                    w = min(x.width for x in ref_list[:2])
                    h = min(x.height for x in ref_list[:2])
                    ref_img = PILImage.new("RGB", (w * 2, h))
                    ref_img.paste(ref_list[0].resize((w, h)), (0, 0))
                    ref_img.paste(ref_list[1].resize((w, h)), (w, 0))
                prompt = (duo + identity + "。以参考图为首帧,两人保持身份"
                          "不变自然互动。视频内容:" + prompt)
            elif profiles[0] is not None or profiles[1] is not None:
                only = profiles[0] or profiles[1]
                ref_img = ref_list[0] if ref_list else None
                try:
                    identity = build_solo_prompt(only, scene=prompt, outfit="")
                except Exception:
                    identity = f"人物:{only.label}"
                prompt = ("参考图中的同一位人物,保持脸型五官与身份不变,单人出镜,"
                          "不要出现第二个人或克隆人。" + identity
                          + "。视频内容:" + prompt)
            elif ref_list:
                ref_img = ref_list[0]
                prompt = ("以参考图为首帧,保持人物/主体与构图连贯自然运动。"
                          "视频内容:" + prompt)
            else:
                ref_img = None
            prompt += "。画面连贯,镜头运动平稳,无文字无水印无字幕。"
            prompt, _fpi = _gate_text(prompt, real_person=_video_real)
            t["safety"] = _merge_safety(t.get("safety"), _fpi)
            # ffmpeg 手动引擎:参考图/keyframe 推拉摇移;无图先文生图一张
            def _ffmpeg_manual(reason=""):
                import tempfile
                imgs = []
                srcs = ref_list[:2] if ref_list else \
                    ([ref_img] if ref_img is not None else [])
                td = Path(tempfile.mkdtemp(prefix="af_vff_"))
                for i, im in enumerate(srcs):
                    pp = td / f"img{i+1}.jpg"
                    im.save(pp, quality=92); imgs.append(str(pp))
                if not imgs:
                    # 无参考图先文生图一张:用所选关键帧文生图引擎
                    from skills.image_generator.skill import ImageGenerator
                    r = ImageGenerator(
                        {"output_dir": str(td), "engine": kf_actual,
                         "auto_fallback": False}).generate(
                        prompt, engine=kf_actual)
                    kp = (r.get("result") or {}).get("image_path") \
                        if isinstance(r, dict) else None
                    if not kp or not Path(kp).exists():
                        raise RuntimeError("ffmpeg 兜底无参考图且文生图失败: "
                                           + str((r or {}).get("error") or r)[:200])
                    imgs = [str(kp)]
                # 段数>1 时图片轮换复用,每段一种运镜
                seq = [imgs[i % len(imgs)] for i in range(max(segments, len(imgs)))]
                durs = [total_duration / len(seq)] * len(seq)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                final = out / f"video_ffmpeg_{stamp}_{tid[:6]}.mp4"
                P(50, "ffmpeg Ken Burns 动态图片视频合成中(免费本地)…")
                final, bgm_name = _ffmpeg_ken_burns(
                    seq, durs, final, width, height, req.bgm)
                t["engine"] = "ffmpeg"
                if reason:
                    t["fallback_reason"] = reason[:200]
                return {"status": "success", "result": {
                    "video_path": str(final), "duration": total_duration,
                    "segments": len(seq), "engine": "ffmpeg",
                    "fallback_reason": reason, "bgm": bgm_name}}
            if req.engine == "ffmpeg":
                return _ffmpeg_manual(), prompt, ref_source, kf_info
            # Video Agent 多方案自动路由(整任务级切换)
            from services.video_agent import VideoAgent, cloud_segment
            agent = VideoAgent(
                PROJECT_ROOT, req.engine, req.strategy, req.allow_paid,
                progress=lambda m: P(t.get("progress", 8), m),
                cancel_event=t.get("_cancel_event"),
                skip_event=t.get("_skip_event"))
            t["agent_plan"] = agent.plan_summary()
            t["agent_decisions"] = agent.decisions
            P(8, "Agent 路由:" + " → ".join(
                f"{x['label']}{'' if x['enabled'] else '(跳过:' + x['reason'] + ')'}"
                for x in agent.plan_summary()))

            def _agnes_job():
                t["engine"] = "agnes"
                P(10, "连接 Agnes 视频引擎…")
                from skills.video_generator.skill import VideoGenerator
                gen = VideoGenerator({
                    "engine": "agnes", "output_dir": str(out),
                    "segment_duration": segment_duration,
                    "video_width": width, "video_height": height})
                if not getattr(gen, "_video_engine", None):
                    raise RuntimeError(
                        "Agnes 视频引擎不可用:"
                        + (getattr(gen, "_video_engine_error", "")
                           or "未知初始化错误"))
                class _H(logging.Handler):
                    _local = threading.local()
                    def emit(self, record):
                        if getattr(self._local, "in_emit", False):
                            return
                        self._local.in_emit = True
                        try:
                            line = record.getMessage()
                            if line.startswith("[video "):
                                return
                            m = re.search(r"第\s*(\d+)\s*/\s*(\d+)\s*段", line)
                            if m:
                                n, tot = int(m.group(1)), max(1, int(m.group(2)))
                                P(10 + int(70 * (n - 1) / tot),
                                  f"生成第{n}/{tot}段…")
                            elif "冷却" in line or "段完成" in line:
                                P(t.get("progress", 0), line[:80])
                            elif "合并" in line:
                                P(88, "合并视频片段…")
                            elif "等待完成" in line or "任务已提交" in line:
                                P(15, "Agnes 已受理,等待生成…")
                        except Exception:
                            pass
                        finally:
                            self._local.in_emit = False
                handler = _H()
                root_logger = logging.getLogger()
                for _old in list(root_logger.handlers):
                    if type(_old).__name__ == "_H":
                        root_logger.removeHandler(_old)
                root_logger.addHandler(handler)
                try:
                    P(10, f"提交 Agnes 视频任务({total_duration}秒/{segments}段)…")
                    result = gen.generate(
                        prompt=prompt, duration=total_duration,
                        segment_duration=segment_duration,
                        width=width, height=height, reference_image=ref_img)
                finally:
                    if handler in root_logger.handlers:
                        root_logger.removeHandler(handler)
                if not isinstance(result, dict) \
                        or result.get("status") != "success":
                    raise RuntimeError(str((result or {}).get("error") or result))
                data = result.get("result") or {}
                data.setdefault("engine", "agnes")
                return {"status": "success", "result": data}

            def _cloud_job(provider):
                import tempfile
                if ref_img is None and provider != "bigmodel":
                    raise RuntimeError(
                        f"{provider} 图生视频需要参考图或人物")
                td = Path(tempfile.mkdtemp(prefix="af_vcloud_"))
                ref_path = td / "ref.jpg"
                if ref_img is not None:
                    ref_img.save(ref_path, quality=92)
                seg_files = []
                for i in range(segments):
                    P(10 + int(75 * i / segments),
                      f"{provider} 生成第{i+1}/{segments}段…")
                    dst = td / f"segment_{i+1:02d}.mp4"
                    cloud_segment(
                        provider, prompt, segment_duration,
                        str(ref_path) if ref_img is not None else None,
                        None, dst,
                        progress=lambda m: P(t.get("progress", 10), m),
                        width=width, height=height)
                    _enforce_segment_duration(dst, segment_duration)
                    seg_files.append(str(dst))
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                final = out / f"video_{provider}_{stamp}_{tid[:6]}.mp4"
                if not _merge_mp4_reencode(seg_files, final, [segment_duration]*len(seg_files), width, height):
                    import shutil as _sh2
                    _sh2.copyfile(seg_files[0], final)
                t["engine"] = provider
                return {"status": "success", "result": {
                    "video_path": str(final), "duration": total_duration,
                    "segments": segments, "engine": provider}}

            callbacks = {"agnes": _agnes_job,
                         "ffmpeg": lambda: _ffmpeg_manual(
                             "Agent 路由切 ffmpeg 兜底")}
            for _pid in ("bigmodel", "magichour", "fal", "replicate"):
                callbacks[_pid] = (lambda p=_pid: _cloud_job(p))
            pid, result = agent.attempt(callbacks, label="手动视频")
            t["engine"] = pid
            if pid != "agnes":
                t["fallback_reason"] = f"Agent 路由实际使用:{pid}"
            return result, prompt, ref_source, kf_info

        loop = asyncio.get_running_loop()
        try:
            result, prompt, ref_source, kf_info = await asyncio.wait_for(
                loop.run_in_executor(None, _do), timeout=29 * 60)
        except asyncio.TimeoutError:
            raise RuntimeError(
                "视频生成超过29分钟未返回,已停止等待;任务可能仍在后台运行,"
                "请稍后到输出目录查看: " + str(out))
        if not isinstance(result, dict) or result.get("status") != "success":
            err = (result or {}).get("error") or result
            raise RuntimeError(f"Agnes 视频生成失败: {err}")
        # (auto 兜底在 _do_inner 内处理 generate 异常/失败状态)
        data = result.get("result") or {}
        path = Path(data.get("video_path") or "")
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        if not path.exists() or path.stat().st_size == 0:
            raise RuntimeError("视频生成返回成功但未找到 MP4 文件: " + str(path))
        bgm_name, path, audio_status = _ensure_audio(path, req.bgm)
        if not bgm_name:
            bgm_name = data.get("bgm") or ""
        actual_segments = int(data.get("segments") or segments)
        base = f"video_{req.character}" if req.character != "none" else "video"
        t["result"] = {
            "character": req.character, "character2": req.character2,
            "prompt": prompt,
            "scene": _safe_video_text(req.scene, real_person=bool(
                req.reference_image or req.reference_image2
                or _character_real(req.character, req.character2))),
            "character_chain": _character_chain(req.character, req.character2),
            "aspect": req.aspect,
            "safety": t.get("safety") or _safety_dict(),
            "width": width, "height": height,
            "duration": data.get("duration", total_duration),
            "segments": actual_segments, "segments_requested": segments,
            "partial": actual_segments < segments,
            "engine": data.get("engine") or t.get("engine") or "agnes",
            "engine_requested": req.engine, "strategy": req.strategy,
            "keyframe_engine": kf_info["keyframe_engine"],
            "keyframe_engine_requested":
                kf_info["keyframe_engine_requested"],
        "allow_paid": req.allow_paid,
        "agent_plan": t.get("agent_plan"),
        "agent_decisions": t.get("agent_decisions") or [], "bgm": req.bgm,
            "bgm_name": bgm_name, "audio_status": audio_status,
            "fallback_reason": data.get("fallback_reason")
                               or t.get("fallback_reason"),
            "warnings": kf_info["keyframe_warnings"]
                        + ([f"Agnes 失败已切 ffmpeg Ken Burns 兜底: "
                            f"{data.get('fallback_reason')}"]
                           if data.get("fallback_reason") else [])
                        + [audio_status],
            "ref_source": ref_source, "ref_strength": req.ref_strength,
            "keep_pose": req.keep_pose,
            "video_path": str(path), "video_name": path.name,
            "video_url": f"/api/video/file/{tid}",
            "download_name": _download_name(base, path, tid),
            "size_bytes": path.stat().st_size,
            "elapsed": data.get("elapsed"),
            "output_dir": str(out), "output_rel": _output_rel(out),
        }
        t["status"] = "done"; t["progress"] = 100
        t["message"] = ("完成" if actual_segments >= segments else
                        f"完成(部分段失败:{actual_segments}/{segments}段)")
    except Exception as e:
        logger.error(f"video 失败: {e}\n{traceback.format_exc()}")
        t["status"] = "error"; t["error"] = str(e); t["message"] = "失败"
        t["result"] = {"character": req.character, "error": str(e)}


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
            # 有人物=参考图锁脸图生图固定 Agnes;none=无参考文生图可选
            actual_engine, warn = _resolve_image_engine(
                req.engine, not profile.is_none)
            warnings = [warn] if warn else []
            if warn:
                logger.warning(f"[heroine] {warn}")
            t["engine"] = actual_engine
            gen = ImageGenerator({"output_dir": str(out),
                                  "engine": actual_engine,
                                  "auto_fallback": False})
            # 与 CLI 同步:每次随机种子(可指定复现)+ 近期历史去重
            seed = req.seed or (_time.time_ns() % 2_000_000_000)
            rng = random.Random(seed)
            logger.info(f"heroine seed={seed} character={profile.name} mode={mode}")
            history_path = out.parent / ".scene_history.json"
            history = load_history(history_path)
            new_keys = []
            count = max(1, min(req.count, 12))
            # 用户 scene/outfit 先过统一门(submit37:按人物 origin,
            # heroine/male/linxiaoman 真人,虚构人物/none 虚构);
            # LLM 场景词过滤(_forbidden_reason 等)在规划内保留
            _hero_real = bool(getattr(profile, "real_person", True))
            logger.info(f"[heroine] {getattr(profile, 'chain_label', profile.name)}")
            custom_scene, _hsi = _gate_text(
                (req.scene or "").strip(), real_person=_hero_real)
            custom_outfit, _hoi = _gate_text(
                (req.outfit or "").strip(), real_person=_hero_real)
            _hsi["character_chain"] = _character_chain(profile.name)
            safety = _merge_safety(_merge_safety(None, _hsi), _hoi)
            t["safety"] = safety
            is_custom = bool(custom_scene or custom_outfit)
            expanded_scene = _expand_custom_scene(custom_scene)
            if custom_scene:
                # 自定义智能规划:先大模型实时生成场景/姿态/环境/
                # 光线/机位/表情组合(人物不变,见 _LLM_IDENTITY_LOCK),
                # 与 .scene_history.json 近期组合语义去重;失败/超时/
                # 解析失败明确打日志并回退预设姿态池
                # (见 _plan_custom_picks_smart)
                P(4, "大模型实时生成场景组合…")
                picks, custom_keys, expanded_scene = \
                    _plan_custom_picks_smart(
                        custom_scene, custom_outfit, count, rng, history)
                logger.info(f"自定义场景规划来源:{expanded_scene}")
                new_keys += custom_keys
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
                # 重复 key 移到末尾刷新新近度,否则去重排序会把刚用过的
                # 姿态误判为最久未用
                _nk = set(new_keys)
                save_history(history_path,
                             [k for k in history if k not in _nk] + new_keys)
            images = []
            errors = []
            for i, (cat, scene, outfit) in enumerate(picks):
              try:
                scene, _psi = _gate_text(scene or "", real_person=_hero_real)
                outfit, _poi = _gate_text(outfit or "", real_person=_hero_real)
                safety = _merge_safety(
                    _merge_safety(safety, _psi), _poi)
                t["safety"] = safety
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
                                f"场景是「{scene}」,"
                                f"服装是「{outfit_text}」。"
                                f"参考图只用于锁定她的脸,不要复制参考图的"
                                f"姿态、椅子、服装和背景。"
                                f"不要改成其他场景或服装,不要泳池泳装。")
                    prompt = (solo + priority
                              + build_solo_prompt(profile, scene=scene,
                                                  outfit=outfit_text)
                              + priority + solo)
                    prompt, _fhi = _gate_text(prompt, real_person=_hero_real)
                    safety = _merge_safety(safety, _fhi); t["safety"] = safety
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
                    prompt, _thi = _gate_text(prompt, real_person=_hero_real)
                    safety = _merge_safety(safety, _thi); t["safety"] = safety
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
                                   "scene": scene, "outfit": outfit,
                                   "engine": actual_engine,
                                    "download_name": _download_name(
                                        f"{profile.name}_{mode}_{cat}", path, tid, i),
                                    "safety": _safety_dict(
                                        hit_count=safety["hit_count"])})
                elif isinstance(r, dict) and r.get("error"):
                    errors.append(f"第{i+1}张: {r.get('error')}")
              except Exception as e:
                # 逐项失败(含安全拦截)逐项报错,不拖垮整批
                logger.warning(f"[heroine] 第{i+1}张失败: {e}")
                errors.append(f"第{i+1}张: {e}")
                continue
            if not images and errors:
                raise RuntimeError("女主生成全部失败: " + "; ".join(errors))
            return {"images": images, "output_dir": str(out),
                    "character": profile.name, "mode": mode, "seed": seed,
                    "origin": getattr(profile, "origin", "real"),
                    "character_chain": _character_chain(profile.name),
                    "engine": actual_engine,
                    "engine_requested": req.engine,
                    "warnings": warnings,
                    "errors": errors,
                    "safety": safety,
                    "scene_source": expanded_scene}
        t["result"] = await asyncio.to_thread(_do)
        t["status"] = "done"
        _hs = (t["result"] or {}).get("safety") or {}
        P(100, f"完成 {len(t['result']['images'])} 张"
          + (f" · {_hs.get('status','')} · 命中{_hs.get('hit_count',0)}"
             if _hs else ""))
    except Exception as e:
        logger.error(f"heroine 失败: {e}\n{traceback.format_exc()}")
        t["status"] = "error"
        t["error"] = str(e)

# ============================================================
# 静态文件（放最后！）
# ============================================================

STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index_page():
    # 前端版本由服务端 BUILD_ID 注入,避免只升 api.py 时 index.html 版本落后。
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"20261231-submit\d+", BUILD_ID, html)
    return Response(html, media_type="text/html", headers={
        "Cache-Control": "no-store, no-cache, must-revalidate"})


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")