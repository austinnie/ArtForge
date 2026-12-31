# core/api_engines/huggingface.py
"""HuggingFace Inference API 图像生成引擎"""

import requests
from PIL import Image
import io
import time
import random
import os

class HuggingFaceEngine:
    """HuggingFace Inference API 引擎"""
    
    AVAILABLE_MODELS = {
        "sdxl": "stabilityai/stable-diffusion-xl-base-1.0",
        "sd3": "stabilityai/stable-diffusion-3.5-large",
        "flux": "black-forest-labs/FLUX.1-dev",
        "sd15": "runwayml/stable-diffusion-v1-5",
    }
    
    def __init__(self, api_token: str, model: str = "sdxl"):
        self.api_token = api_token or os.environ.get("HF_API_TOKEN")
        self.model = self.AVAILABLE_MODELS.get(model, model)
        self.base_url = "https://router.huggingface.co/hf-inference"
        self.url = f"{self.base_url}/models/{self.model}"
        self.last_request_time = 0
        self.min_interval = 2
    
    def generate_single(
        self,
        prompt: str,
        negative: str = "",
        width: int = 1024,
        height: int = 1024,
        steps: int = 20,
        cfg: float = 7.5,
        seed: int = None,
    ) -> Image.Image:

        if seed is None:
            seed = random.randint(1, 2**32 - 1)
    
        if not self.api_token:
            raise ValueError("未配置 HF_API_TOKEN:在 .env 设置 HF_API_TOKEN(https://huggingface.co/settings/tokens)")
        
        elapsed = time.time() - self.last_request_time
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        
        headers = {"Authorization": f"Bearer {self.api_token}"}
        
        payload = {
            "inputs": prompt,
            "parameters": {
                "negative_prompt": negative or "worst quality, low quality",
                "num_inference_steps": steps,
                "guidance_scale": cfg,
                "width": width,
                "height": height,
            }
        }
        
        if seed:
            payload["parameters"]["seed"] = seed
        
        response = requests.post(self.url, headers=headers, json=payload, timeout=120)
        self.last_request_time = time.time()
        
        if response.status_code == 503:
            # 模型加载中:有界重试,避免无限递归
            for _ in range(3):
                time.sleep(5)
                response = requests.post(self.url, headers=headers, json=payload, timeout=120)
                self.last_request_time = time.time()
                if response.status_code != 503:
                    break
        
        if response.status_code != 200:
            raise Exception(f"HuggingFace API 调用失败 (HTTP {response.status_code}): {response.text[:300]}")
        
        return Image.open(io.BytesIO(response.content))
    def health_check(self, probe: bool = False):
        """健康检查:probe=False 只报配置;probe=True 发轻量请求(不生成)。"""
        st = {"ready": True, "configured": True,
              "message": "已配置", "model": getattr(self, "model", None),
              "base_url": getattr(self, "base_url", None)}
        if not probe:
            return st
        try:
            resp = requests.get(f"{self.base_url}/models/{self.model}", headers={"Authorization": f"Bearer {self.api_token}"} if self.api_token else {}, timeout=8)
            st["probe_status"] = resp.status_code
            st["ready"] = resp.status_code < 500
            st["message"] = (f"探活 HTTP {resp.status_code}" if st["ready"]
                             else f"探活失败 HTTP {resp.status_code}: {resp.text[:160]}")
        except Exception as e:
            st["ready"] = False
            st["message"] = "HuggingFace 探活失败" + f": {e}"
        return st

    def get_usage(self):
        return {"info": "HuggingFace 免费限速额度,见 https://huggingface.co/settings/billing",
                "model": self.model}

    def get_name(self) -> str:
        return f"HuggingFace ({self.model})"
