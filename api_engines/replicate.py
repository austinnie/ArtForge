# api_engines/replicate.py - 新建文件

import os
import requests
from PIL import Image
import io
import time
from typing import Optional

class ReplicateEngine:
    """Replicate API 图像生成引擎（支持图生图）"""
    
    def __init__(self, api_token: str, model: str = "stability-ai/stable-diffusion"):
        self.api_token = api_token
        self.api_token = api_token or os.environ.get("REPLICATE_API_TOKEN")
        self.model = model or os.environ.get("REPLICATE_MODEL") or "stability-ai/stable-diffusion"
        self.base_url = "https://api.replicate.com/v1"
    
    def image_to_image(
        self,
        prompt: str,
        image: Image.Image,
        strength: float = 0.5,
        width: int = 1024,
        height: int = 1024,
        steps: int = 20,
        cfg: float = 7.5,
        seed: int = None,
    ) -> Image.Image:
        """图生图 - 真正的 img2img"""
        self._require_token()
        # 将图片转为 base64
        import base64
        img_bytes = io.BytesIO()
        image.save(img_bytes, format='PNG')
        img_base64 = base64.b64encode(img_bytes.getvalue()).decode('utf-8')
        
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        
        data = {
            "version": "stability-ai/stable-diffusion:db21e45d3f7023abc2a46ee38a23973f6dce16bb082a930b0c49861f96d1e5bf",
            "input": {
                "prompt": prompt,
                "image": f"data:image/png;base64,{img_base64}",
                "strength": strength,
                "num_outputs": 1,
                "num_inference_steps": steps,
                "guidance_scale": cfg,
                "seed": seed,
            }
        }
        
        # 创建预测
        response = requests.post(
            f"{self.base_url}/predictions",
            headers=headers,
            json=data,
            timeout=30
        )
        
        if response.status_code != 201:
            raise Exception(f"Replicate 创建预测失败: {response.text}")
        
        result = response.json()
        prediction_url = result.get("urls", {}).get("get")
        
        # 轮询结果
        for _ in range(60):  # 最多等待 60 秒
            time.sleep(2)
            status_response = requests.get(prediction_url, headers=headers)
            status = status_response.json()
            
            if status.get("status") == "succeeded":
                image_url = status.get("output")[0]
                img_response = requests.get(image_url)
                return Image.open(io.BytesIO(img_response.content))
            elif status.get("status") == "failed":
                raise Exception(f"Replicate 生成失败: {status.get('error')}")
        
        raise Exception("Replicate 生成超时")

    def _headers(self):
        return {"Authorization": f"Bearer {self.api_token}",
                "Content-Type": "application/json"}

    def _require_token(self):
        if not self.api_token:
            raise ValueError("未配置 REPLICATE_API_TOKEN:在 .env 设置 REPLICATE_API_TOKEN(https://replicate.com)")

    def _run_prediction(self, input_data):
        """创建 prediction 并有界轮询,返回输出 URL 列表。"""
        self._require_token()
        if ":" in str(self.model):
            url = f"{self.base_url}/predictions"
            data = {"version": str(self.model).split(":", 1)[1], "input": input_data}
        else:
            url = f"{self.base_url}/models/{self.model}/predictions"
            data = {"input": input_data}
        response = requests.post(url, headers=self._headers(), json=data, timeout=30)
        if response.status_code not in (200, 201):
            raise Exception(f"Replicate 创建预测失败 (HTTP {response.status_code}): {response.text[:300]}")
        result = response.json()
        prediction_url = (result.get("urls") or {}).get("get")
        for _ in range(90):  # 最多约 3 分钟
            status = result.get("status")
            if status == "succeeded":
                out = result.get("output")
                return out if isinstance(out, list) else [out]
            if status in ("failed", "canceled"):
                raise Exception(f"Replicate 生成失败: {result.get('error') or status}")
            if not prediction_url:
                break
            time.sleep(2)
            sr = requests.get(prediction_url, headers=self._headers(), timeout=30)
            if sr.status_code != 200:
                raise Exception(f"Replicate 查询预测失败 (HTTP {sr.status_code}): {sr.text[:200]}")
            result = sr.json()
        raise Exception("Replicate 生成超时(约3分钟)")

    def generate_single(self, prompt: str, negative: str = "", width: int = 1024,
                        height: int = 1024, steps: int = 20, cfg: float = 7.5,
                        seed: int = None) -> Image.Image:
        """文生图。"""
        urls = self._run_prediction({
            "prompt": prompt,
            "negative_prompt": negative or "worst quality, low quality",
            "width": width, "height": height,
            "num_outputs": 1, "num_inference_steps": steps,
            "guidance_scale": cfg, "seed": seed,
        })
        if not urls or not urls[0]:
            raise Exception("Replicate 未返回图片 URL")
        img = requests.get(urls[0], timeout=60)
        img.raise_for_status()
        return Image.open(io.BytesIO(img.content))

    def health_check(self, probe: bool = False):
        """健康检查:probe=False 只报配置;probe=True 查模型(不生成)。"""
        st = {"ready": bool(self.api_token), "configured": bool(self.api_token),
              "message": "已配置" if self.api_token else
              "未配置 REPLICATE_API_TOKEN:在 .env 设置(https://replicate.com)",
              "model": self.model, "base_url": self.base_url}
        if not probe or not self.api_token:
            return st
        try:
            name = str(self.model).split(":", 1)[0]
            resp = requests.get(f"{self.base_url}/models/{name}",
                                headers=self._headers(), timeout=8)
            st["probe_status"] = resp.status_code
            st["ready"] = resp.status_code < 500
            st["message"] = f"探活 HTTP {resp.status_code}"
        except Exception as e:
            st["ready"] = False
            st["message"] = f"Replicate 探活失败: {e}"
        return st

    def get_usage(self):
        return {"info": "Replicate 按量付费,见 https://replicate.com/account/billing",
                "model": self.model}

    def get_name(self) -> str:
        return f"Replicate ({self.model})"

