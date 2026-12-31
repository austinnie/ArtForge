# api_engines/bigmodel.py
"""BigModel(智谱)免费文生图引擎:cogview-3-flash。

端点 POST https://open.bigmodel.cn/api/paas/v4/images/generations
Bearer BIGMODEL_API_KEY / ZHIPU_API_KEY(与视频共用同一把标准 API Key)。
敏感词经 core.safety 统一门日常化改写(开关生效时);内容过滤
(1301 等)仅开关生效时自动用通用安全提示词重试一次,未生效原样抛错;
错误完整保留但脱敏,绝不回显 Key。
"""

import base64
import io
import os
import re

import requests
from PIL import Image

from .base import BaseEngine

DEFAULT_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
DEFAULT_MODEL = "cogview-3-flash"

# CogView 支持的尺寸(按宽高比就近映射)
_SUPPORTED_SIZES = [
    (1024, 1024), (768, 1344), (864, 1152), (1344, 768),
    (1152, 864), (1440, 720), (720, 1440),
]

_SAFE_SUFFIX = "。日常公共休闲场景,服装得体完整,温馨自然互动,画面明亮清新。"
_GENERIC_SAFE_PROMPT = ("成年人物在明亮的公共休闲场所自然散步、微笑交谈,"
                        "日常得体服装,画面明亮清新" + _SAFE_SUFFIX)


def sanitize_image_prompt(text, real_person: bool = False) -> str:
    """敏感词改日常非露骨表达:委托 core.safety 统一入口。

    effective(SAFE_MODE and ENABLE_SAFETY_CHECK)时才替换;任一开关关
    原样返回(硬黑名单仍拦截并抛 SafetyBlockedError)。
    保留函数名兼容 cloudflare 共用。
    """
    try:
        from core.safety import sanitize_prompt
    except Exception as exc:
        raise RuntimeError(
            "统一安全过滤(core.safety)不可用,已 fail-closed "
            f"拒绝生成: {exc}") from exc
    return sanitize_prompt(text, real_person=real_person)


def _gate_image_prompt(text, real_person: bool = False) -> str:
    """生成前过统一门:effective 时替换+普通黑名单拦截,硬黑名单恒拦截。"""
    try:
        from core.safety import gate_prompt
    except Exception as exc:
        raise RuntimeError(
            "统一安全过滤(core.safety)不可用,已 fail-closed "
            f"拒绝生成: {exc}") from exc
    gated, _info = gate_prompt(text, real_person=real_person)
    return gated


def _safety_effective() -> bool:
    """过滤是否生效;读不到时按未生效处理(不自动改写重试,原错误抛出)。"""
    try:
        from core.safety import safety_effective
        return bool(safety_effective())
    except Exception:
        return False


def _is_content_filter(msg) -> bool:
    m = str(msg or "").lower()
    return any(k in m for k in ("1301", "内容过滤", "content filter",
                                "content_filter", "moderation", "审核",
                                "敏感", "sensitive", "policy", "违规"))


def _redact(msg) -> str:
    """完整错误文本,但绝不回显 Key/token。"""
    out = str(msg or "")
    out = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+", r"\1***", out)
    out = re.sub(r'(?i)(api[_-]?key["\'=:\s]+)[A-Za-z0-9._\-]+', r"\1***", out)
    out = re.sub(r"\bsk-[A-Za-z0-9._\-]{8,}", "sk-***", out)
    # 智谱 Key 形如 {id}.{secret},一并打码
    out = re.sub(r"\b[A-Za-z0-9]{6,}\.[A-Za-z0-9]{6,}\b", "***", out)
    return out


def _nearest_size(width: int, height: int) -> str:
    try:
        ratio = max(1, int(width)) / max(1, int(height))
    except Exception:
        ratio = 1.0
    w, h = min(_SUPPORTED_SIZES, key=lambda s: abs(s[0] / s[1] - ratio))
    return f"{w}x{h}"


class BigModelEngine(BaseEngine):
    """BigModel CogView 免费文生图(仅文生图,无图生图)。"""

    def __init__(self, api_key: str = None, model: str = None,
                 base_url: str = None):
        self.api_key = (api_key or os.environ.get("BIGMODEL_API_KEY")
                        or os.environ.get("ZHIPU_API_KEY"))
        self.model = model or os.environ.get(
            "BIGMODEL_IMAGE_MODEL", DEFAULT_MODEL)
        self.base_url = (base_url or os.environ.get(
            "BIGMODEL_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")

    def _headers(self):
        return {"Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"}

    def _generate_once(self, prompt: str, size: str) -> Image.Image:
        resp = requests.post(
            f"{self.base_url}/images/generations",
            headers=self._headers(),
            json={"model": self.model, "prompt": prompt, "size": size},
            timeout=180)
        if resp.status_code != 200:
            raise RuntimeError(_redact(
                f"BigModel 生图失败 HTTP {resp.status_code}: {resp.text}"))
        try:
            data = resp.json()
        except Exception:
            raise RuntimeError(_redact(
                f"BigModel 生图响应非 JSON: {resp.text}"))
        items = data.get("data") or []
        if not items:
            raise RuntimeError(_redact(
                f"BigModel 生图无 data 返回: {data}"))
        item = items[0] or {}
        b64 = item.get("b64_json")
        if b64:
            return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        url = item.get("url")
        if not url:
            raise RuntimeError(_redact(
                f"BigModel 生图返回无 url/b64_json: {data}"))
        img_resp = requests.get(url, timeout=120)
        if img_resp.status_code != 200:
            raise RuntimeError(_redact(
                f"BigModel 图片下载失败 HTTP {img_resp.status_code}: "
                f"{img_resp.text}"))
        return Image.open(io.BytesIO(img_resp.content)).convert("RGB")

    def generate_single(self, prompt: str, negative: str = "",
                        width: int = 1024, height: int = 1024,
                        steps: int = 20, cfg: float = 7.5,
                        seed=None) -> Image.Image:
        if not self.api_key:
            raise ValueError(
                "未配置 BigModel Key:在 .env 设置 BIGMODEL_API_KEY 或 "
                "ZHIPU_API_KEY(https://bigmodel.cn/usercenter/proj-mgmt/apikeys)")
        safe_prompt = _gate_image_prompt(prompt)
        size = _nearest_size(width, height)
        try:
            return self._generate_once(safe_prompt, size)
        except Exception as e:
            # 内容过滤自动改写重试仅过滤生效时做;未生效原样抛出显示
            if not _is_content_filter(e) or not _safety_effective():
                raise
            # 内容过滤:通用安全提示词重试一次,仍失败保留两次完整原因
            try:
                return self._generate_once(_GENERIC_SAFE_PROMPT, size)
            except Exception as e2:
                raise RuntimeError(_redact(
                    f"BigModel 内容过滤,安全重试仍失败。首次: {e} | "
                    f"重试: {e2}")) from e2

    def health_check(self, probe: bool = False):
        st = {"ready": bool(self.api_key),
              "configured": bool(self.api_key),
              "message": "已配置" if self.api_key else
              "未配置 BIGMODEL_API_KEY/ZHIPU_API_KEY",
              "model": self.model, "base_url": self.base_url}
        if not probe or not self.api_key:
            return st
        try:
            resp = requests.get(f"{self.base_url}/models",
                                headers=self._headers(), timeout=8)
            st["probe_status"] = resp.status_code
            st["ready"] = resp.status_code < 500
            st["message"] = (f"探活 HTTP {resp.status_code}" if st["ready"]
                             else _redact(
                                 f"探活失败 HTTP {resp.status_code}: "
                                 f"{resp.text}"))
        except Exception as e:
            st["ready"] = False
            st["message"] = _redact(f"BigModel 探活失败: {e}")
        return st

    def get_usage(self):
        return {"info": "BigModel cogview-3-flash 免费文生图,"
                        "见 https://open.bigmodel.cn",
                "model": self.model}

    def get_name(self) -> str:
        return f"BigModel ({self.model})"
