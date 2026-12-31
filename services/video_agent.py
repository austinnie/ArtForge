"""Video Agent router: multiple providers, free-first/quality routing.

Providers:
  bigmodel   CogVideoX-Flash free, first in free-first routing,
             enabled only with BIGMODEL_API_KEY or ZHIPU_API_KEY
  agnes      free promo, overseas main route only, queue wait in agnes.py
  magichour  free credits (480p), enabled only with MAGIC_HOUR_API_KEY
  fal        paid, enabled only with FAL_KEY and allow_paid
  replicate  paid/free runs, enabled only with REPLICATE_API_TOKEN and allow_paid
  ffmpeg     local free Ken Burns fallback, always available

Keys are read from environment (.env loaded by pwa/api.py) and never returned.
Health (success/failure/queue cooldown) persists to output/video_agent_health.json.
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from pathlib import Path

import requests

PROVIDERS = {
    "bigmodel": {"label": "BigModel CogVideoX-Flash 免费", "cost": "free",
                 "quality": 60, "env_key": "BIGMODEL_API_KEY",
                 "env_keys": ["BIGMODEL_API_KEY", "ZHIPU_API_KEY"],
                 "paid": False, "model_env": "BIGMODEL_VIDEO_MODEL",
                 "model_default": "cogvideox-flash",
                 "note": "免费文生/图生视频,需 BIGMODEL_API_KEY 或 ZHIPU_API_KEY,无 Key 跳过"},
    "agnes": {"label": "Agnes 主路由", "cost": "free", "quality": 70,
              "env_key": "AGNES_API_KEY", "paid": False,
              "model_env": "AGNES_VIDEO_MODEL",
              "model_default": "agnes-video-2.5-flash",
              "note": "限时免费,共享队列,队列满自动排队"},
    "magichour": {"label": "Magic Hour 免费额度", "cost": "free_credits",
                  "quality": 65, "env_key": "MAGIC_HOUR_API_KEY",
                  "paid": False, "model_env": "MAGIC_HOUR_VIDEO_MODEL",
                  "model_default": "ltx-2.5",
                  "note": "注册免费 credits,LTX 2.5 480p 24 credits/秒,支持尾帧,需 Key"},
    "fal": {"label": "fal.ai Wan", "cost": "paid", "quality": 90,
            "env_key": "FAL_KEY", "paid": True,
            "model_env": "FAL_VIDEO_MODEL",
            "model_default": "fal-ai/wan-25-preview/image-to-video",
            "note": "付费按秒,需 Key 且勾选允许付费"},
    "replicate": {"label": "Replicate MiniMax", "cost": "paid",
                  "quality": 80, "env_key": "REPLICATE_API_TOKEN",
                  "paid": True, "model_env": "REPLICATE_VIDEO_MODEL",
                  "model_default": "minimax/video-01",
                  "note": "付费/有限免费 runs,需 Key 且勾选允许付费"},
    "ffmpeg": {"label": "ffmpeg 本地兜底", "cost": "free_local",
               "quality": 30, "env_key": None, "paid": False,
               "model_env": None, "model_default": "ken-burns",
               "note": "无限免费,动态图片视频,无真实人物动作"},
}

STRATEGY_ORDER = {
    # free first: free/credits before paid, ffmpeg last resort
    "free_first": ["bigmodel", "agnes", "magichour", "fal", "replicate", "ffmpeg"],
    # balanced: free first but paid before long queue when allowed
    "balanced": ["bigmodel", "agnes", "magichour", "fal", "replicate", "ffmpeg"],
    # quality: paid high quality first (still gated by allow_paid)
    "quality": ["fal", "replicate", "agnes", "bigmodel", "magichour", "ffmpeg"],
}

_LOCK = threading.Lock()

# ---------- content-filter safe prompt rewriting ----------
# BigModel 1301 / Magic Hour moderation often trigger on hotel/onsen/bed/
# swimwear wording even for tasteful daily stories. Rewrite to public,
# everyday, non-explicit scenes BEFORE sending; positive wording only
# (negative lists containing sensitive words can themselves trigger filters).
_SAFE_REPLACEMENTS = [
    (r"一起住酒店|一起入住酒店|住酒店|入住酒店|酒店房间|酒店客房|宾馆房间",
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

def sanitize_video_prompt(text, real_person: bool = True) -> str:
    """视频 prompt 过 core.safety 统一门(submit34)。

    effective=SAFE_MODE and ENABLE_SAFETY_CHECK 时替换敏感表达;
    任一关不做普通替换;硬黑名单恒拦截;过滤异常 fail-closed 抛错,
    不再异常时原样放行。视频多为真人锁脸,默认 real_person=True
    不享艺术豁免,不接 ALLOW_ART_NUDE。"""
    try:
        from core.safety import gate_prompt
    except Exception as e:
        raise RuntimeError(
            f"敏感过滤入口不可用,已 fail-closed 拒绝生成: {e}") from e
    try:
        out, _info = gate_prompt(str(text or ""),
                                 real_person=bool(real_person))
    except Exception as e:
        if "黑名单" in str(e) or "fail-closed" in str(e):
            raise
        raise RuntimeError(
            f"视频文本敏感过滤异常,已 fail-closed 拒绝生成: {e}") from e
    return out

_GENERIC_SAFE_PROMPT = ("成年人物在明亮的公共休闲场所自然散步、微笑交谈,"
                        "日常得体服装,镜头平稳推进" + _SAFE_SUFFIX)

def _is_content_filter(msg) -> bool:
    m = str(msg or "").lower()
    return any(k in m for k in ("1301", "内容过滤", "content filter",
                                "content_filter", "moderation", "审核",
                                "敏感", "sensitive", "policy", "违规"))

def _redact(msg) -> str:
    """Full error text, but never echo keys/tokens."""
    out = str(msg or "")
    out = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+", r"\1***", out)
    out = re.sub(r'(?i)(api[_-]?key["\'=:\s]+)[A-Za-z0-9._\-]+', r'\1***', out)
    out = re.sub(r"\bsk-[A-Za-z0-9._\-]{8,}", "sk-***", out)
    return out



def _health_path(root) -> Path:
    return Path(root) / "output" / "video_agent_health.json"


def load_health(root) -> dict:
    try:
        return json.loads(_health_path(root).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_health(root, health):
    try:
        p = _health_path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(health, ensure_ascii=False, indent=2),
                     encoding="utf-8")
    except Exception:
        pass


def provider_status(root) -> list:
    health = load_health(root)
    now = time.time()
    out = []
    for pid, meta in PROVIDERS.items():
        key_env = meta["env_key"]
        key_envs = meta.get("env_keys") or ([key_env] if key_env else [])
        has_key = True if not key_envs else any(os.getenv(k) for k in key_envs)
        key_env = "/".join(key_envs) if key_envs else None
        h = health.get(pid) or {}
        cooldown = float(h.get("cooldown_until") or 0)
        out.append({
            "id": pid, "label": meta["label"], "cost": meta["cost"],
            "quality": meta["quality"], "paid": meta["paid"],
            "has_key": has_key, "key_env": key_env,
            "model": (os.getenv(meta["model_env"]) or meta["model_default"])
                     if meta["model_env"] else meta["model_default"],
            "note": meta["note"],
            "cooling_down": cooldown > now,
            "cooldown_sec": max(0, int(cooldown - now)),
            "last_status": h.get("last_status") or "unknown",
            "last_error": _redact(h.get("last_error") or ""),
            "success": int(h.get("success") or 0),
            "failure": int(h.get("failure") or 0),
        })
    return out


def plan_route(root, engine="auto", strategy="free_first",
               allow_paid=False) -> list:
    """Ordered candidate list with enabled/skip reasons. Never includes keys."""
    engine = str(engine or "auto").strip().lower()
    strategy = str(strategy or "free_first").strip().lower()
    if strategy not in STRATEGY_ORDER:
        strategy = "free_first"
    status = {x["id"]: x for x in provider_status(root)}
    if engine in PROVIDERS:
        order = [engine]
    else:  # auto / agent
        order = list(STRATEGY_ORDER[strategy])
        # queue health: cooling providers go after healthy ones, ffmpeg stays last
        healthy = [p for p in order if p != "ffmpeg"
                   and not status[p]["cooling_down"]]
        cooling = [p for p in order if p != "ffmpeg"
                   and status[p]["cooling_down"]]
        order = healthy + cooling + (["ffmpeg"] if "ffmpeg" in order else [])
    plan = []
    for pid in order:
        st = status[pid]
        enabled, reason = True, "可用"
        if not st["has_key"]:
            enabled, reason = False, f"未配置 {st['key_env']},跳过"
        elif st["paid"] and not allow_paid and engine not in (pid,):
            enabled, reason = False, "付费方案未勾选允许付费,跳过"
        elif st["cooling_down"]:
            reason = f"冷却中({st['cooldown_sec']}秒,上次:{st['last_error'] or st['last_status']}),排后重试"
        plan.append({**st, "enabled": enabled, "reason": reason,
                     "strategy": strategy})
    return plan


def record_result(root, pid, ok, error=""):
    with _LOCK:
        health = load_health(root)
        h = health.setdefault(pid, {})
        now = time.time()
        h["last_at"] = now
        if ok:
            h["success"] = int(h.get("success") or 0) + 1
            h["last_status"] = "ok"; h["last_error"] = ""
            h["cooldown_until"] = 0
        else:
            msg = _redact(error or "")
            h["failure"] = int(h.get("failure") or 0) + 1
            h["last_status"] = "error"; h["last_error"] = msg
            if _is_content_filter(msg):
                h["cooldown_until"] = now + 60
            elif any(k in msg for k in ("video_queue_full", "队列满",
                                      "排队等待超过上限")):
                h["cooldown_until"] = now + 600
            elif any(k in msg for k in ("401", "403", "无效的令牌",
                                        "unauthorized", "Unauthorized")):
                h["cooldown_until"] = now + 3600
            elif any(k in msg for k in ("503", "502", "504", "超时",
                                        "timeout", "暂时")):
                h["cooldown_until"] = now + 300
            else:
                h["cooldown_until"] = now + 120
        _save_health(root, health)


class VideoAgent:
    """Per-task router: tries candidates in plan order, switches on failure."""

    def __init__(self, root, engine="auto", strategy="free_first",
                 allow_paid=False, progress=None, cancel_event=None,
                 skip_event=None):
        self.root = Path(root)
        self.plan = plan_route(root, engine, strategy, allow_paid)
        self.decisions = []
        self.dead = set()
        self.progress = progress or (lambda msg: None)
        self.cancel_event = cancel_event  # 取消整个任务
        self.skip_event = skip_event      # 只跳过当前方案

    def plan_summary(self):
        return [{"id": p["id"], "label": p["label"], "cost": p["cost"],
                 "enabled": p["enabled"], "reason": p["reason"],
                 "has_key": p["has_key"], "model": p["model"],
                 "cooling_down": p["cooling_down"]}
                for p in self.plan]

    def attempt(self, callbacks: dict, label=""):
        """callbacks: {provider_id: callable()->result}. Returns (pid, result)."""
        errors = []
        for cand in self.plan:
            pid = cand["id"]
            if pid in self.dead or pid not in callbacks:
                continue
            if not cand["enabled"]:
                self.decisions.append(
                    {"provider": pid, "label": label, "status": "skipped",
                     "reason": cand["reason"]})
                continue
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise RuntimeError("已取消整个视频任务")
            if self.skip_event is not None:
                self.skip_event.clear()  # 每方案开始前清旧跳过信号
            self.progress(f"Agent 路由:{cand['label']}({cand['reason']})…")
            started = time.time()
            # Agnes 队列满时不要傻等 15 分钟:后面还有 Magic Hour/ffmpeg
            # 可用方案时,排队超过上限自动跳过切下一方案。
            _watchdog = None
            if pid == "agnes" and self.skip_event is not None:
                _later = [c["id"] for c in self.plan
                          if c["enabled"] and c["id"] not in self.dead
                          and c["id"] in callbacks
                          and self.plan.index(c) > self.plan.index(cand)]
                if _later:
                    _limit = float(os.getenv(
                        "AGNES_QUEUE_SKIP_SEC", "60") or 60)
                    _done = threading.Event()
                    _watchdog = _done
                    def _skip_later(limit=_limit, later=_later, done=_done):
                        if not done.wait(limit):
                            self.progress(
                                f"Agnes 排队超过{int(limit)}秒,"
                                f"自动跳过切下一方案({'/'.join(later)})…")
                            self.skip_event.set()
                    threading.Thread(
                        target=_skip_later, daemon=True).start()
            try:
                result = callbacks[pid]()
            except Exception as e:
                if _watchdog is not None:
                    _watchdog.set()
                msg = _redact(e)
                record_result(self.root, pid, False, msg)
                self.decisions.append(
                    {"provider": pid, "label": label, "status": "failed",
                     "reason": msg,
                     "elapsed_sec": round(time.time() - started, 1)})
                errors.append(f"{pid}: {msg}")
                if _is_content_filter(msg) or any(
                        k in msg for k in ("video_queue_full", "队列满",
                                           "排队等待超过上限", "401", "403", "429", "1305", "访问量过大",
                                           "引擎不可用", "未配置")):
                    self.dead.add(pid)
                if "已取消" in msg:
                    if self.cancel_event is not None and \
                            self.cancel_event.is_set():
                        raise RuntimeError("已取消整个视频任务") from e
                    # 取消排队=只跳过当前方案,自动切下一可用方案
                    self.dead.add(pid)
                    if self.skip_event is not None:
                        self.skip_event.clear()
                    self.decisions[-1]["status"] = "skipped_by_user"
                    self.decisions[-1]["reason"] = "用户取消排队,跳过此方案"
                    errors[-1] = f"{pid}: 用户取消排队已跳过"
                    self.progress(f"已跳过 {cand['label']},"
                                  "Agent 自动切下一可用方案…")
                    continue
                continue
            if _watchdog is not None:
                _watchdog.set()
            if self.skip_event is not None:
                self.skip_event.clear()
            record_result(self.root, pid, True)
            self.decisions.append(
                {"provider": pid, "label": label, "status": "ok",
                 "reason": cand["reason"],
                 "elapsed_sec": round(time.time() - started, 1)})
            return pid, result
        raise RuntimeError("Agent 全部方案失败: " + "; ".join(errors))


# ---------- cloud provider segment clients (key from env only) ----------

def _data_uri(path) -> str:
    raw = Path(path).read_bytes()
    ext = Path(path).suffix.lower().lstrip(".") or "jpg"
    mime = "png" if ext == "png" else "jpeg"
    return f"data:image/{mime};base64," + base64.b64encode(raw).decode()


def _download(url, out_path):
    last_error = None
    for attempt in range(3):
        try:
            r = requests.get(url, timeout=300)
            r.raise_for_status()
            break
        except Exception as e:
            last_error = e
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    Path(out_path).write_bytes(r.content)
    if not Path(out_path).exists() or Path(out_path).stat().st_size == 0:
        raise RuntimeError("下载视频为空")
    return Path(out_path)


def _poll(get_fn, ok_states, fail_states, timeout=1200, interval=10,
          progress=None, label=""):
    started = time.time()
    last_error = None
    while time.time() - started < timeout:
        try:
            data = get_fn()
        except Exception as e:
            # 云端状态查询是幂等 GET:单次网络/隧道抖动不能判整段失败,
            # 记录后继续轮询到总超时;提交 POST 不在此重试,避免重复建任务。
            last_error = e
            if progress:
                progress(f"{label} 状态查询暂时失败,继续轮询"
                         f"({int(time.time()-started)}秒): {e}")
            time.sleep(interval)
            continue
        state = str(data.get("status") or data.get("state") or "").lower()
        if progress:
            progress(f"{label} 状态:{state or 'processing'}"
                     f"({int(time.time()-started)}秒)")
        if state in ok_states:
            return data
        if state in fail_states:
            raise RuntimeError(f"{label} 生成失败: {_redact(data)}")
        time.sleep(interval)
    raise RuntimeError(f"{label} 超时({timeout}秒)"
                       + (f",最后查询错误:{last_error}" if last_error else ""))


def _magichour_segment(prompt, duration, ref_path, end_ref_path, out_path,
                       progress=None):
    key = os.getenv("MAGIC_HOUR_API_KEY")
    if not key:
        raise RuntimeError("未配置 MAGIC_HOUR_API_KEY")
    if not ref_path:
        raise RuntimeError("Magic Hour 图生视频需要参考图/keyframe")
    headers = {"Authorization": f"Bearer {key}",
               "Content-Type": "application/json"}
    base = "https://api.magichour.ai/v1"

    def upload(path):
        ext = Path(path).suffix.lower().lstrip(".") or "jpg"
        supported = {"png", "jpg", "jpeg", "jpe", "jfif", "heic", "heif",
                     "webp", "avif", "jp2", "tiff", "tif", "bmp"}
        if ext not in supported:
            raise RuntimeError(f"Magic Hour 不支持参考图扩展名 .{ext}")
        r = requests.post(f"{base}/files/upload-urls", headers=headers,
                          json={"items": [{"type": "image",
                                           "extension": ext}]}, timeout=60)
        if r.status_code >= 400:
            raise RuntimeError(
                f"Magic Hour 上传签名 HTTP {r.status_code}: {_redact(r.text)}")
        item = (r.json().get("items") or [{}])[0]
        if not item.get("upload_url") or not item.get("file_path"):
            raise RuntimeError(f"Magic Hour 上传签名响应不完整: {_redact(item)}")
        # Presigned PUT: URL itself authorizes; do not send API key.
        put = requests.put(item["upload_url"],
                           data=Path(path).read_bytes(), timeout=300)
        if put.status_code >= 400:
            raise RuntimeError(f"Magic Hour 素材上传 HTTP {put.status_code}")
        return item["file_path"]

    # ltx-2.5 and wan-2.2 both cost 24 credits/sec at 480p on Free.
    # LTX wins as default: end-frame support, any integer duration, and
    # optional audio at no extra credit cost. Wan remains selectable for
    # stronger physical motion/camera movement via MAGIC_HOUR_VIDEO_MODEL.
    model = (os.getenv("MAGIC_HOUR_VIDEO_MODEL") or "ltx-2.5").strip().lower()
    if model in ("", "default"):
        model = "ltx-2.5"
    assets = {"image_file_path": upload(ref_path)}
    # Official schema: ltx-2.5 supports an end frame; wan-2.2 does not.
    if end_ref_path and model != "wan-2.2":
        assets["end_image_file_path"] = upload(end_ref_path)
    if model == "wan-2.2":
        allowed = [3, 4, 5, 6, 7, 8, 9, 10, 15]
        end_seconds = min(allowed, key=lambda x: abs(x - float(duration or 5)))
        # Free tier cap is 10s; 15s needs qualifying purchase/auto-reload.
        end_seconds = min(end_seconds, 10)
    else:
        # ltx-2.5: any integer 1-60; Free cap is 10s.
        end_seconds = max(1, min(10, round(float(duration or 5))))
    # LTX audio costs no extra credits, but generated sound can clash with
    # BGM/story audio, so default off; MAGIC_HOUR_AUDIO=1 enables it.
    # Wan-2.2 has no native audio support.
    audio = model != "wan-2.2" and os.getenv(
        "MAGIC_HOUR_AUDIO", "").strip().lower() in ("1", "true", "yes", "on")
    body = {"assets": assets,
            "end_seconds": end_seconds,
            "style": {"prompt": prompt[:10000]},
            "resolution": os.getenv("MAGIC_HOUR_RESOLUTION", "480p"),
            "audio": audio,
            "model": model,
            "name": "ArtForge Magic Hour video"}
    r = requests.post(f"{base}/image-to-video", headers=headers,
                      json=body, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"Magic Hour HTTP {r.status_code}: {_redact(r.text)}")
    pid = r.json().get("id")
    if not pid:
        raise RuntimeError(f"Magic Hour 未返回任务 id: {_redact(r.text)}")
    def fetch_project():
        resp = requests.get(f"{base}/video-projects/{pid}",
                            headers=headers, timeout=60)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Magic Hour 查询 HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    data = _poll(fetch_project, {"complete"},
                 {"error", "canceled"},
                 progress=progress, label="Magic Hour")
    downloads = data.get("downloads") or []
    url = (downloads[0].get("url") if downloads else None)
    if not url:
        raise RuntimeError(f"Magic Hour 完成但无下载地址: {_redact(data)}")
    return _download(url, out_path)


def _fal_segment(prompt, duration, ref_path, end_ref_path, out_path,
                 progress=None):
    key = os.getenv("FAL_KEY")
    if not key:
        raise RuntimeError("未配置 FAL_KEY")
    if not ref_path:
        raise RuntimeError("fal.ai 图生视频需要参考图/keyframe")
    model = os.getenv("FAL_VIDEO_MODEL",
                      "fal-ai/wan-25-preview/image-to-video")
    headers = {"Authorization": f"Key {key}",
               "Content-Type": "application/json"}
    body = {"prompt": prompt[:1500], "image_url": _data_uri(ref_path),
            "duration": "5" if duration <= 5 else "10"}
    if end_ref_path:
        body["end_image_url"] = _data_uri(end_ref_path)
    r = requests.post(f"https://queue.fal.run/{model}", headers=headers,
                      json=body, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"fal.ai HTTP {r.status_code}: {_redact(r.text)}")
    sub = r.json()
    status_url, response_url = sub.get("status_url"), sub.get("response_url")
    if not status_url or not response_url:
        raise RuntimeError(f"fal.ai 未返回队列地址: {_redact(sub)}")
    _poll(lambda: requests.get(status_url, headers=headers,
                               timeout=60).json(),
          {"completed", "complete", "succeeded"},
          {"failed", "error", "cancelled"},
          progress=progress, label="fal.ai")
    r = requests.get(response_url, headers=headers, timeout=120)
    r.raise_for_status()
    video = r.json().get("video") or {}
    url = video.get("url") if isinstance(video, dict) else None
    if not url:
        raise RuntimeError(f"fal.ai 完成但无视频地址: {_redact(r.text)}")
    return _download(url, out_path)


def _replicate_segment(prompt, duration, ref_path, end_ref_path, out_path,
                       progress=None):
    key = os.getenv("REPLICATE_API_TOKEN")
    if not key:
        raise RuntimeError("未配置 REPLICATE_API_TOKEN")
    model = os.getenv("REPLICATE_VIDEO_MODEL", "minimax/video-01")
    headers = {"Authorization": f"Bearer {key}",
               "Content-Type": "application/json"}
    inp = {"prompt": prompt[:1500], "prompt_optimizer": True}
    if ref_path:
        inp["first_frame_image"] = _data_uri(ref_path)
    r = requests.post(
        f"https://api.replicate.com/v1/models/{model}/predictions",
        headers=headers, json={"input": inp}, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"Replicate HTTP {r.status_code}: {_redact(r.text)}")
    pred = r.json()
    get_url = ((pred.get("urls") or {}).get("get")
               or f"https://api.replicate.com/v1/predictions/{pred.get('id')}")
    data = _poll(lambda: requests.get(get_url, headers=headers,
                                      timeout=60).json(),
                 {"succeeded", "completed"},
                 {"failed", "canceled", "cancelled", "error"},
                 progress=progress, label="Replicate")
    output = data.get("output")
    url = output[0] if isinstance(output, list) and output else output
    if not isinstance(url, str) or not url.startswith("http"):
        raise RuntimeError(f"Replicate 完成但无视频地址: {_redact(data)}")
    return _download(url, out_path)



def _bigmodel_size(width, height):
    sizes = [(720, 480), (1024, 1024), (1280, 960), (960, 1280),
             (1920, 1080), (1080, 1920), (2048, 1080)]
    if not width or not height:
        return "1080x1920"
    ratio = width / height
    w, h = min(sizes, key=lambda x: abs(x[0] / x[1] - ratio))
    return f"{w}x{h}"


def _bigmodel_segment(prompt, duration, ref_path, end_ref_path, out_path,
                      progress=None, width=None, height=None):
    """BigModel CogVideoX-Flash: free text/image-to-video, async polling.

    Official: POST https://open.bigmodel.cn/api/paas/v4/videos/generations
    then GET /async-result/{id}; SUCCESS -> video_result[0].url.
    Key from BIGMODEL_API_KEY or ZHIPU_API_KEY only, never returned.
    """
    key = os.getenv("BIGMODEL_API_KEY") or os.getenv("ZHIPU_API_KEY")
    if not key:
        raise RuntimeError("未配置 BIGMODEL_API_KEY/ZHIPU_API_KEY,跳过 BigModel")
    headers = {"Authorization": f"Bearer {key}",
               "Content-Type": "application/json"}
    base = os.getenv("BIGMODEL_BASE_URL",
                     "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
    body = {"model": os.getenv("BIGMODEL_VIDEO_MODEL", "cogvideox-flash"),
            "prompt": prompt[:1000],
            "quality": os.getenv("BIGMODEL_VIDEO_QUALITY", "quality"),
            "with_audio": os.getenv("BIGMODEL_VIDEO_AUDIO", "0") == "1",
            "size": _bigmodel_size(width, height),
            "fps": int(os.getenv("BIGMODEL_VIDEO_FPS", "30")),
            "duration": 5 if duration <= 5 else 10}
    if ref_path:
        body["image_url"] = _data_uri(ref_path)
    r = requests.post(f"{base}/videos/generations", headers=headers,
                      json=body, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(
            f"BigModel HTTP {r.status_code}: {_redact(r.text)}")
    task_id = r.json().get("id")
    if not task_id:
        raise RuntimeError(f"BigModel 未返回任务 id: {_redact(r.text)}")
    if progress:
        progress("BigModel CogVideoX-Flash 已受理,轮询生成结果…")

    def _get():
        resp = requests.get(f"{base}/async-result/{task_id}",
                            headers=headers, timeout=60)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"BigModel 查询 HTTP {resp.status_code}: {resp.text[:240]}")
        data = resp.json()
        data["status"] = data.get("task_status") or data.get("status") or ""
        return data

    data = _poll(_get, {"success"}, {"fail", "failed", "error"},
                 progress=progress, label="BigModel")
    results = data.get("video_result") or []
    url = results[0].get("url") if results and isinstance(results[0], dict) else None
    if not url:
        raise RuntimeError(f"BigModel 完成但无视频地址: {_redact(data)}")
    return _download(url, out_path)


CLOUD_SEGMENT = {"bigmodel": _bigmodel_segment,
                 "magichour": _magichour_segment, "fal": _fal_segment,
                 "replicate": _replicate_segment}


def cloud_segment(provider, prompt, duration, ref_path, end_ref_path,
                  out_path, progress=None, width=None, height=None):
    fn = CLOUD_SEGMENT.get(provider)
    if not fn:
        raise RuntimeError(f"未知云端视频方案: {provider}")
    safe_prompt = sanitize_video_prompt(prompt)

    def _call(p):
        if provider == "bigmodel":
            return fn(p, duration, ref_path, end_ref_path, out_path,
                      progress, width=width, height=height)
        return fn(p, duration, ref_path, end_ref_path, out_path, progress)

    try:
        return _call(safe_prompt)
    except Exception as e:
        if not _is_content_filter(e):
            raise
        try:
            from core.safety import safety_effective
            _effective = safety_effective()
        except Exception:
            _effective = True
        if not _effective:
            raise  # 过滤未生效时不做安全改写重试,原错误原样抛出
        if progress:
            progress(f"{provider} 内容审核未通过,已改日常非露骨表达重试一次…")
        try:
            return _call(_GENERIC_SAFE_PROMPT)
        except Exception as e2:
            raise RuntimeError(
                f"{provider} 内容审核失败(已安全改写重试仍未通过): "
                f"首次:{_redact(e)}; 重试:{_redact(e2)}") from e2
