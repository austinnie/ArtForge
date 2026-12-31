# api_engines/cloudflare.py
"""Cloudflare Workers AI 免费文生图:FLUX.1 schnell。

REST: POST https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell
Bearer CLOUDFLARE_API_TOKEN,Account ID 用 CLOUDFLARE_ACCOUNT_ID。
免费档每天 10,000 neurons。敏感词经 core.safety 统一门日常化改写
(开关生效时);内容过滤仅开关生效时自动安全重试,未生效原样抛错;
错误完整保留但脱敏,绝不回显 Token/Account ID。
"""

import base64
import io
import os
import re

import requests
from PIL import Image

from .base import BaseEngine
from .bigmodel import (_gate_image_prompt, _is_content_filter,
                       _safety_effective, sanitize_image_prompt)  # noqa: F401 保留共用入口

DEFAULT_MODEL = "@cf/black-forest-labs/flux-1-schnell"
_GENERIC_SAFE_PROMPT = ("An adult person walking naturally in a bright public "
                        "leisure place, smiling and chatting, elegant casual "
                        "outfit, bright fresh scene.")


def _redact(msg, secrets=()) -> str:
    out = str(msg or "")
    for s in secrets:
        if s:
            out = out.replace(str(s), "***")
    out = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+", r"\1***", out)
    out = re.sub(r'(?i)((?:api[_-]?token|api[_-]?key|account[_-]?id)["\'=:\s]+)[A-Za-z0-9._\-]+',
                 r"\1***", out)
    out = re.sub(r"\bcfut_[A-Za-z0-9._\-]{8,}", "cfut_***", out)
    out = re.sub(r"\bsk-[A-Za-z0-9._\-]{8,}", "sk-***", out)
    out = re.sub(r"(accounts/)[A-Za-z0-9]{16,}", r"\1***", out)
    return out


class CloudflareEngine(BaseEngine):
    """Cloudflare Workers AI FLUX.1 schnell(仅文生图,固定方形输出)。"""

    def __init__(self, api_token: str = None, account_id: str = None,
                 model: str = None):
        self.api_token = api_token or os.environ.get("CLOUDFLARE_API_TOKEN")
        self.account_id = account_id or os.environ.get("CLOUDFLARE_ACCOUNT_ID")
        self.model = model or os.environ.get("CLOUDFLARE_IMAGE_MODEL",
                                             DEFAULT_MODEL)
        self.base_url = "https://api.cloudflare.com/client/v4"

    def _secrets(self):
        return (self.api_token, self.account_id)

    def _generate_once(self, prompt: str, steps: int) -> Image.Image:
        url = (f"{self.base_url}/accounts/{self.account_id}"
               f"/ai/run/{self.model}")
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {self.api_token}",
                     "Content-Type": "application/json"},
            json={"prompt": prompt[:2048], "steps": steps},
            timeout=180)
        if resp.status_code != 200:
            raise RuntimeError(_redact(
                f"Cloudflare 生图失败 HTTP {resp.status_code}: {resp.text}",
                self._secrets()))
        # REST 返回 JSON {success, result:{image: base64}};个别模型直返图片字节
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype.startswith("image/"):
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
        try:
            data = resp.json()
        except Exception:
            raise RuntimeError(_redact(
                f"Cloudflare 生图响应非 JSON: {resp.text}", self._secrets()))
        if data.get("success") is False:
            raise RuntimeError(_redact(
                f"Cloudflare 生图失败: {data.get('errors') or data}",
                self._secrets()))
        b64 = ((data.get("result") or {}).get("image")
               or data.get("image"))
        if not b64:
            raise RuntimeError(_redact(
                f"Cloudflare 生图返回无 result.image: {data}",
                self._secrets()))
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")

    def generate_single(self, prompt: str, negative: str = "",
                        width: int = 1024, height: int = 1024,
                        steps: int = 4, cfg: float = 7.5,
                        seed=None) -> Image.Image:
        if not self.account_id or not self.api_token:
            raise ValueError(
                "未配置 Cloudflare:在 .env 设置 CLOUDFLARE_ACCOUNT_ID 与 "
                "CLOUDFLARE_API_TOKEN(https://dash.cloudflare.com → AI → "
                "Workers AI → Use REST API)")
        # FLUX schnell 步数上限 8,默认 4;调用方 steps 多为 20+,钳制避免超额/报错
        try:
            n_steps = int(steps)
        except Exception:
            n_steps = 4
        if n_steps <= 0 or n_steps > 8:
            n_steps = 4
        safe_prompt = _gate_image_prompt(prompt)
        try:
            return self._generate_once(safe_prompt, n_steps)
        except Exception as e:
            # 内容过滤自动改写重试仅过滤生效时做;未生效原样抛出显示
            if not _is_content_filter(e) or not _safety_effective():
                raise
            try:
                return self._generate_once(_GENERIC_SAFE_PROMPT, n_steps)
            except Exception as e2:
                raise RuntimeError(_redact(
                    f"Cloudflare 内容过滤,安全重试仍失败。首次: {e} | "
                    f"重试: {e2}", self._secrets())) from e2

    def health_check(self, probe: bool = False):
        configured = bool(self.account_id and self.api_token)
        st = {"ready": configured, "configured": configured,
              "message": "已配置" if configured else
              "未配置 CLOUDFLARE_ACCOUNT_ID/CLOUDFLARE_API_TOKEN",
              "model": self.model, "base_url": self.base_url}
        if not probe or not configured:
            return st
        try:
            resp = requests.get(
                f"{self.base_url}/accounts/{self.account_id}/ai/models/search",
                headers={"Authorization": f"Bearer {self.api_token}"},
                timeout=8)
            st["probe_status"] = resp.status_code
            st["ready"] = resp.status_code < 500
            st["message"] = (f"探活 HTTP {resp.status_code}" if st["ready"]
                             else _redact(
                                 f"探活失败 HTTP {resp.status_code}: "
                                 f"{resp.text}", self._secrets()))
        except Exception as e:
            st["ready"] = False
            st["message"] = _redact(f"Cloudflare 探活失败: {e}",
                                    self._secrets())
        return st

    def get_usage(self):
        return {"info": "Cloudflare Workers AI FLUX.1 schnell,"
                        "免费档每天 10,000 neurons",
                "model": self.model}

    def get_name(self) -> str:
        return f"Cloudflare ({self.model})"
