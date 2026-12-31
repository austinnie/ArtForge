# core/api_engines/agnes.py
"""
Agnes AI 图像生成引擎 - 无限期免费，需注册获取 API Key
支持：文生图、图生图、推理、视频生成
"""

import os
import requests
from PIL import Image
import io
import json
import time
import base64
import contextvars
import logging
from typing import Optional, Dict, Any, List
from enum import Enum


class AgnesMode(Enum):
    """Agnes AI 支持的模式"""
    TEXT_TO_IMAGE = "text-to-image"
    IMAGE_TO_IMAGE = "image-to-image"
    CHAT = "chat"           # 推理/对话
    VIDEO = "video"         # 视频生成


logger = logging.getLogger(__name__)

# 视频队列满排队等待:进度回调与取消事件(按线程/context 隔离,多任务互不干扰)
_video_queue_progress = contextvars.ContextVar("agnes_video_queue_progress", default=None)
_video_queue_cancel = contextvars.ContextVar("agnes_video_queue_cancel", default=None)

class VideoQueueCancelled(Exception):
    """用户取消了视频队列满的排队等待。"""

def set_video_queue_hooks(progress_callback=None, cancel_event=None):
    """PWA 任务线程调用:注册排队进度回调与取消事件。返回 token,结束时 reset。"""
    return (_video_queue_progress.set(progress_callback),
            _video_queue_cancel.set(cancel_event))

def reset_video_queue_hooks(tokens):
    if not tokens:
        return
    _video_queue_progress.reset(tokens[0])
    _video_queue_cancel.reset(tokens[1])

def _queue_max_wait() -> float:
    try:
        return max(0.0, float(os.getenv("AGNES_VIDEO_QUEUE_MAX_WAIT_SEC", "900")))
    except Exception:
        return 900.0

class AgnesEngine:
    """Agnes AI 多模态引擎"""
    
    # ✅ 根据官方文档更新模型名称
    DEFAULT_MODELS = {
        "text-to-image": "agnes-image-2.1-flash",  # ✅ 官方文档确认
        "image-to-image": "agnes-image-2.1-flash", # ✅ 官方文档确认
        "chat": "agnes-2.5-flash",                 # ✅ 官方文档：agnes-2.5-flash
        "video": "agnes-video-2.5-flash",               # ✅ 官方文档：agnes-video-2.5-flash
        "vision": "agnes-2.5-flash",               # ✅ 官方文档：agnes-2.5-flash 支持视觉
    }
    
    # ✅ 只用主路由，不使用中国/备用路由
    ROUTES = [
        "https://apihub.agnes-ai.com/v1",   # 国际服务（主，唯一）
    ]
    
    def __init__(
        self,
        api_key: str,
        base_url: str = None,
        model: str = None,
        image_model: str = None,
        text_model: str = None,
        video_model: str = None,
        vision_model: str = None,
    ):
        """
        初始化 Agnes AI 引擎
        
        Args:
            api_key: Agnes AI API Key
            base_url: API 地址（如果不指定，将使用主路由）
            model: 默认模型（不指定时使用各能力默认模型）
            image_model: 图像生成模型
            text_model: 文本模型
            video_model: 视频模型
            vision_model: 视觉模型
        """
        self.api_key = api_key
        
        # ✅ 只用主路由：外部传入的其它 base_url 一律忽略
        if base_url and base_url.rstrip("/") != self.ROUTES[0]:
            print(f"⚠️ 忽略非主路由 base_url={base_url}，只用主路由 {self.ROUTES[0]}")
        self.base_url = self.ROUTES[0]
        
        # ✅ 记录当前使用的路由索引
        self._current_route_index = 0
        self._failed_routes = set()
        self._route_cooldown_until = {}
        self._auth_incompatible_routes = set()
        # 成功路由记忆（进程内跨引擎实例共享；重启后仍从主路由开始）
        if getattr(AgnesEngine, "_last_good_route", None) in self.ROUTES:
            self._current_route_index = self.ROUTES.index(AgnesEngine._last_good_route)
            self.base_url = AgnesEngine._last_good_route
        
        # 各能力模型配置
        self.image_model = image_model or model or self.DEFAULT_MODELS["text-to-image"]
        self.text_model = text_model or model or self.DEFAULT_MODELS["chat"]
        self.video_model = video_model or model or self.DEFAULT_MODELS["video"]
        self.vision_model = vision_model or model or self.DEFAULT_MODELS["vision"]
        
        # 支持的尺寸
        self.supported_sizes = [
            "512x512", "768x768", "1024x1024",
            "1024x768", "768x1024",
            "1280x720", "720x1280",
        ]
        
        # 限速
        self.last_request_time = 0
        self.min_interval = 0.5
        
        # ✅ 重试配置
        self.max_retries = 3
        self.retry_delay = 2
        
        if not self.api_key:
            print("⚠️ 未设置 AGNES_API_KEY，请从 https://platform.agnes-ai.com/ 注册获取")
        
        print(f"🔍 Agnes AI 引擎初始化")
        print(f"🔍 API 地址: {self.base_url}")
        print(f"🔍 路由: 只用主路由（无备用/中国路由）")
        print(f"🔍 图像模型: {self.image_model}")
        print(f"🔍 文本模型: {self.text_model}")
        print(f"🔍 视频模型: {self.video_model}")
    
    _last_good_route = None

    def _route_order(self):
        routes=list(self.ROUTES)
        good=getattr(AgnesEngine,"_last_good_route",None)
        if good in routes:
            routes.remove(good); routes.insert(0,good)
        elif self.base_url in routes:
            routes.remove(self.base_url); routes.insert(0,self.base_url)
        return routes

    def _get_working_route(self) -> str:
        now=time.time()
        for route in self._route_order():
            if route in self._auth_incompatible_routes: continue
            if self._route_cooldown_until.get(route,0) <= now:
                self._current_route_index=self.ROUTES.index(route); self.base_url=route
                return route
        route=self._route_order()[0]
        self._current_route_index=self.ROUTES.index(route); self.base_url=route
        return route

    def _mark_route_failed(self, route: str, cooldown: float = 30):
        self._failed_routes.add(route)
        self._route_cooldown_until[route]=time.time()+cooldown
        print(f"⚠️ 路由 {route} 暂时不可用，冷却 {cooldown:g}s")

    def _mark_route_success(self, route: str):
        AgnesEngine._last_good_route=route
        self.base_url=route
        self._current_route_index=self.ROUTES.index(route)
        self._failed_routes.discard(route)
        self._route_cooldown_until.pop(route,None)

    def _get_size(self, width: int, height: int) -> str:
        """获取支持的尺寸"""
        size = f"{width}x{height}"
        if size in self.supported_sizes:
            return size
        
        aspect = width / height
        best_match = "1024x1024"
        best_diff = float('inf')
        for s in self.supported_sizes:
            w, h = map(int, s.split('x'))
            diff = abs(aspect - w/h)
            if diff < best_diff:
                best_diff = diff
                best_match = s
        
        return best_match
    
    def _queue_wait(self, retry: int, wait: float, elapsed: float, max_wait: float):
        """队列满排队等待:1 秒粒度可取消,每 5 秒回报进度。"""
        cancel = _video_queue_cancel.get()
        cb = _video_queue_progress.get()
        deadline = time.time() + wait
        while True:
            if cancel is not None and cancel.is_set():
                raise VideoQueueCancelled("已取消视频排队等待")
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            info = {"retry": retry, "wait_sec": int(wait),
                    "remaining_sec": int(remaining + 0.999),
                    "elapsed_sec": int(elapsed + (wait - remaining)),
                    "max_wait_sec": int(max_wait)}
            msg = (f"Agnes 视频队列满,排队等待中:第{retry}次重试前等"
                   f"{info['remaining_sec']}秒(已排队{info['elapsed_sec']}秒/"
                   f"上限{info['max_wait_sec']}秒,可取消)")
            print("⏳ " + msg)
            logger.warning("[video-queue] " + msg)
            if cb:
                try:
                    cb(info)
                except Exception:
                    pass
            # Event.wait 立即被 skip/cancel 唤醒,不等 sleep 周期
            if cancel is not None:
                if cancel.wait(min(5.0, remaining)):
                    raise VideoQueueCancelled("已取消视频排队等待")
            else:
                time.sleep(min(5.0, remaining))
        if cancel is not None and cancel.is_set():
            raise VideoQueueCancelled("已取消视频排队等待")

    def _request(
        self,
        endpoint: str,
        data: Dict[str, Any],
        timeout: int = 120,
    ) -> Dict[str, Any]:
        """发送请求:只走主路由。视频队列满(video_queue_full)按
        30/60/120/180 秒指数退避排队重试(上限
        AGNES_VIDEO_QUEUE_MAX_WAIT_SEC,默认 900 秒,可取消);
        其它 503/502/504 退避重试一次,失败提示稍后重试。"""
        if not self.api_key:
            raise ValueError("请设置 AGNES_API_KEY")
        elapsed = time.time() - self.last_request_time
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        headers={"Authorization":f"Bearer {self.api_key}","Content-Type":"application/json"}
        errors=[]
        is_video = endpoint.lstrip("/").startswith("videos")
        queue_backoffs=[30,60,120,180]
        queue_retry=0
        queue_elapsed=0.0
        queue_max=_queue_max_wait()
        generic_attempt=0
        route=self._route_order()[0]
        url=f"{route}/{endpoint.lstrip('/')}"
        while True:
            cancel=_video_queue_cancel.get()
            if is_video and cancel is not None and cancel.is_set():
                raise VideoQueueCancelled("已取消视频排队等待")
            try:
                response=requests.post(url,headers=headers,json=data,timeout=timeout)
                self.last_request_time=time.time()
                if response.status_code==200:
                    self._mark_route_success(route)
                    if queue_retry:
                        print(f"✅ Agnes 视频队列已受理(排队重试{queue_retry}次,"
                              f"共等{int(queue_elapsed)}秒)")
                    return response.json()
                try: detail=response.json()
                except Exception: detail={}
                if not isinstance(detail,dict): detail={}
                err_obj=detail.get('error') if isinstance(detail.get('error'),dict) else {}
                code=str(detail.get('code') or err_obj.get('code') or '')
                msg=str(detail.get('message') or err_obj.get('message') or detail or response.text[:200])
                if is_video and response.status_code==503 and \
                        (code=='video_queue_full' or 'queue is full' in msg.lower()):
                    queue_retry+=1
                    wait=queue_backoffs[min(queue_retry-1,len(queue_backoffs)-1)]
                    if queue_elapsed+wait>queue_max:
                        raise Exception(
                            f"Agnes 视频队列满,排队等待超过上限{int(queue_max)}秒"
                            f"(已重试{queue_retry-1}次),请稍后重新提交;"
                            "不代表 Key 无效")
                    print(f"⚠️ Agnes 视频队列满(video_queue_full),"
                          f"第{queue_retry}次排队重试前等{wait}秒"
                          f"(已排队{int(queue_elapsed)}秒/上限{int(queue_max)}秒)")
                    self._queue_wait(queue_retry,wait,queue_elapsed,queue_max)
                    queue_elapsed+=wait
                    continue
                if response.status_code in (502,503,504):
                    errors.append(f"{route}: HTTP {response.status_code} {msg}")
                    print(f"⚠️ 路由 {route} 返回 {response.status_code}（服务暂时不可用）")
                    if generic_attempt==0:
                        generic_attempt+=1
                        print("⏳ 5s 后重试同一路由...")
                        time.sleep(5); continue
                    self._mark_route_failed(route,cooldown=30); break
                if response.status_code==429:
                    wait=float(response.headers.get('Retry-After') or (5 if generic_attempt==0 else 15))
                    errors.append(f"{route}: HTTP 429 限流")
                    print(f"⚠️ 请求限流 (429)，{wait:g}s 后重试...")
                    if generic_attempt==0:
                        generic_attempt+=1; time.sleep(wait); continue
                    break
                if response.status_code in (401,403):
                    raise Exception(f"Agnes 主路由鉴权失败 (HTTP {response.status_code}): {msg}。请检查 AGNES_API_KEY 是否有效/过期")
                raise Exception(f"Agnes AI API 调用失败 (路由 {route}，状态码 {response.status_code}): {msg}")
            except VideoQueueCancelled:
                raise
            except (requests.exceptions.ConnectionError,requests.exceptions.Timeout) as e:
                errors.append(f"{route}: {type(e).__name__}")
                print(f"⚠️ 路由 {route} 连接/超时失败: {type(e).__name__}")
                if generic_attempt==0:
                    generic_attempt+=1; time.sleep(5); continue
                self._mark_route_failed(route,cooldown=30); break
        raise Exception("Agnes 主路由暂时失败（多为 503 服务暂时不可用；不代表 Key 无效），请稍后重试。详情: "+"；".join(errors))

    def _download_image(self, image_url: str) -> Image.Image:
        """下载图片"""
        if image_url.startswith("data:image"):
            import re
            base64_data = re.sub(r"^data:image/.+;base64,", "", image_url)
            image_bytes = base64.b64decode(base64_data)
            return Image.open(io.BytesIO(image_bytes))
        
        img_response = requests.get(image_url, timeout=30)
        if img_response.status_code != 200:
            raise Exception(f"下载图片失败: {img_response.status_code}")
        return Image.open(io.BytesIO(img_response.content))
    
    def _image_to_base64(self, image: Image.Image) -> str:
        """将 PIL Image 转为 base64"""
        buffered = io.BytesIO()
        image.save(buffered, format="PNG")
        return base64.b64encode(buffered.getvalue()).decode('utf-8')

    def _resize_for_api(self, image: Image.Image, max_size: int = 1024) -> Image.Image:
        """
        缩放图片到 API 支持的最大尺寸
        
        Args:
            image: PIL Image
            max_size: 最大边长（默认 1024）
        
        Returns:
            缩放后的 PIL Image
        """
        w, h = image.size
        if max(w, h) > max_size:
            scale = max_size / max(w, h)
            new_w = int(w * scale)
            new_h = int(h * scale)
            # 确保尺寸是 8 的倍数（SD 模型要求）
            new_w = ((new_w + 7) // 8) * 8
            new_h = ((new_h + 7) // 8) * 8
            image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
            print(f"🔍 图片已缩放: {w}x{h} → {new_w}x{new_h}")
        return image
    
    # ==================== 文生图 ====================
    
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
        """生成单张图片（文生图）"""
        return self.text_to_image(prompt, negative, width, height, steps, cfg, seed)
    
    def text_to_image(
        self,
        prompt: str,
        negative: str = "",
        width: int = 1024,
        height: int = 1024,
        steps: int = 20,
        cfg: float = 7.5,
        seed: int = None,
    ) -> Image.Image:
        """文生图"""
        size = self._to_size_tier(width, height)
        
        # ✅ Agnes 的 seed 范围：-1 到 999
        if seed is not None:
            if seed > 999:
                seed = seed % 1000
            elif seed < -1:
                seed = -1
        
        data = {
            "model": self.image_model,
            "prompt": prompt,
            "n": 1,
            "size": size,
            "response_format": "url",
        }
        
        if seed is not None:
            data["seed"] = seed
        
        # ✅ 支持 steps 参数（如果模型支持）
        #if steps and steps > 0:
        #    data["steps"] = steps
        
        # guidance_scale 不被 Agnes 图像模型支持，已移除
        # ✅ 支持 guidance_scale
        #if cfg and cfg > 0:
        #    data["guidance_scale"] = cfg
        
        print(f"🔍 Agnes AI 文生图")
        print(f"🔍 模型: {self.image_model}, 尺寸: {size}, 步数: {steps}")
        
        result = self._request("images/generations", data)
        
        # 解析图片
        image_url = None
        if 'data' in result and result['data']:
            image_url = result['data'][0].get('url')
        
        if not image_url and 'output' in result:
            output = result['output']
            if 'results' in output and output['results']:
                image_url = output['results'][0].get('url')
            elif 'image_url' in output:
                image_url = output['image_url']
        
        if not image_url:
            raise Exception(f"无法解析图片URL，响应: {json.dumps(result)[:300]}")
        
        return self._download_image(image_url)
    
    # ==================== 图生图 ====================

    def _to_size_tier(self, width: int, height: int) -> str:
        """将具体宽高转换为 Agnes 官方推荐的尺寸档位。

        官方推荐档位：1K / 2K / 3K / 4K。
        旧版精确尺寸（如 1024x768）虽然兼容，但会被标准化处理，
        这里直接按长边映射到对应档位。
        """
        max_edge = max(width, height)
        if max_edge <= 1024:
            return "1K"
        elif max_edge <= 2048:
            return "2K"
        elif max_edge <= 3072:
            return "3K"
        else:
            return "4K"
            
    # api_engines/agnes.py - 完整的 image_to_image 方法
    def image_to_image(
        self,
        prompt: str,
        image,  # ✅ 支持 Image.Image 或 List[Image.Image]
        strength: float = 0.7,
        width: int = None,
        height: int = None,
        steps: int = 20,
        cfg: float = 7.5,
        seed: int = None,
    ) -> Image.Image:
        """
        图生图 - 支持单张或多张图片（Agnes 多图合成）

        Args:
            image: 单张图片 (Image.Image) 或多张图片 (List[Image.Image])

        官方参数说明（https://wiki.agnes-ai.com）：
            - image: string[] 类型，图生图必填
            - 需要放在 extra_body.image 中，以数组形式传递
            - 支持公网 URL 或 Data URI Base64
        """
        # ✅ 统一处理为列表
        if isinstance(image, list):
            images = image
        else:
            images = [image]

        # ✅ 缩放每张图片（关键！）
        images = [self._resize_for_api(img, max_size=1024) for img in images]

        # 用第一张图确定尺寸（如果没有指定）
        first_image = images[0]
        if width is None or height is None:
            width, height = first_image.size

        # 限制最大尺寸
        max_size = 1024
        if width > max_size or height > max_size:
            scale = max_size / max(width, height)
            width = int(width * scale)
            height = int(height * scale)
            width = ((width + 7) // 8) * 8
            height = ((height + 7) // 8) * 8

        # ✅ 使用官方推荐的档位制尺寸
        size = self._to_size_tier(width, height)

        # Agnes 的 seed 范围：-1 到 999
        if seed is not None:
            if seed > 999:
                seed = seed % 1000
            elif seed < -1:
                seed = -1

        # ✅ 关键：所有图片编码为 base64 Data URI 数组
        image_list = [
            f"data:image/png;base64,{self._image_to_base64(img)}"
            for img in images
        ]

        # ✅ 构建请求数据（image 放在 extra_body 内，以数组形式传递）
        data = {
            "model": self.image_model,
            "prompt": prompt,
            "n": 1,
            "size": size,
            "extra_body": {
                "image": image_list,              # ✅ string[] 数组
                "response_format": "url",         # ✅ 放在 extra_body 内
            },
        }

        if seed is not None:
            data["seed"] = seed

        if strength and 0 < strength < 1:
            data["strength"] = strength

        print(f"🔍 Agnes AI 图生图")
        print(f"🔍 模型: {self.image_model}, 尺寸: {size}, 强度: {strength}")
        print(f"🔍 图片数量: {len(images)}")
        print(f"🔍 请求参数: {list(data.keys())}")
        print(f"🔍 extra_body keys: {list(data['extra_body'].keys())}")

        # 发送请求
        result = self._request("images/generations", data)

        # 解析图片 URL（保持原有逻辑）
        image_url = None
        if 'data' in result and result['data']:
            image_url = result['data'][0].get('url')

        if not image_url and 'output' in result:
            output = result['output']
            if 'results' in output and output['results']:
                image_url = output['results'][0].get('url')
            elif 'image_url' in output:
                image_url = output['image_url']

        if not image_url:
            raise Exception(f"无法解析图片URL，响应: {json.dumps(result)[:300]}")

        return self._download_image(image_url)
    
    # ==================== 推理/对话 ====================
    
    def chat(
        self,
        messages: List[Dict[str, str]],
        model: str = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        stream: bool = False,
    ) -> str:
        """
        推理/对话
        
        Args:
            messages: 消息列表 [{"role": "user", "content": "..."}]
            model: 模型名称（默认使用 text_model）
            temperature: 温度参数
            max_tokens: 最大 token 数
            stream: 是否流式输出
        
        Returns:
            模型响应文本
        """
        model = model or self.text_model
        
        data = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        
        print(f"🔍 Agnes AI 推理/对话")
        print(f"🔍 模型: {model}")
        
        if stream:
            # 流式响应
            response = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json"
                },
                json=data,
                stream=True,
                timeout=120
            )
            
            if response.status_code != 200:
                raise Exception(f"Agnes AI 推理失败: {response.text}")
            
            result_text = ""
            for line in response.iter_lines():
                if line:
                    line = line.decode('utf-8')
                    if line.startswith('data: '):
                        line = line[6:]
                        if line == '[DONE]':
                            break
                        try:
                            chunk = json.loads(line)
                            if 'choices' in chunk and chunk['choices']:
                                delta = chunk['choices'][0].get('delta', {})
                                content = delta.get('content', '')
                                if content:
                                    print(content, end='', flush=True)
                                    result_text += content
                        except:
                            pass
            
            print()
            return result_text
        
        # 非流式
        result = self._request("chat/completions", data)
        
        if 'choices' in result and result['choices']:
            return result['choices'][0].get('message', {}).get('content', '')
        
        raise Exception(f"无法解析推理结果: {json.dumps(result)[:300]}")
    
    def chat_simple(self, prompt: str, system_prompt: str = None) -> str:
        """简化版推理"""
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages)
    
    # ==================== 视频生成 ====================
        
    # api_engines/agnes.py

    def video_generation(
        self,
        prompt: str,
        image: Optional[Image.Image] = None,
        duration: int = 10,
        width: int = 768,
        height: int = 768,
        model: str = None,
        callback_url: str = None,
    ) -> Dict[str, Any]:
        """
        视频生成（POST /v1/videos）
        严格按照官方文档：https://apihub.agnes-ai.com/v1
        使用 agnes-video-2.5-flash 模型
        """
        # 1. 默认值处理
        if duration is None:
            duration = 10
            print(f"ℹ️ duration 未指定，使用默认值: {duration} 秒")

        # 2. 钳制（官方支持 4-12 秒）
        original = duration
        if duration < 4:
            duration = 5
            print(f"⚠️ 视频时长 {original} 秒小于 4，已调整为 {duration} 秒")
        elif duration > 12:
            duration = 12
            print(f"⚠️ 视频时长 {original} 秒大于 12，已调整为 {duration} 秒")

        print(f"🔍 [Agnes API] 最终使用 duration: {duration} 秒")

        model = model or self.video_model
        if "2.5-flash" not in model:
            print(f"⚠️ 建议使用 agnes-video-2.5-flash 模型，当前为: {model}")

        # 3. 根据是否有图片决定模式
        if image:
            mode = "reference"
            images_data = [f"data:image/png;base64,{self._image_to_base64(image)}"]
            print(f"🔍 [Agnes API] 使用 reference 模式，1 张参考图")
        else:
            mode = "text"
            images_data = None

        # 4. 根据宽高比选择 aspect_ratio
        if width == height:
            aspect_ratio = "1:1"
        elif width > height:
            aspect_ratio = "16:9"
        else:
            aspect_ratio = "9:16"

        # 5. 构建官方格式参数
        data = {
            "model": model,
            "prompt": prompt,
            "seconds": str(duration),
            "mode": mode,
            "size": "720P",
            "aspect_ratio": aspect_ratio,
        }

        if mode == "reference" and images_data:
            data["images"] = images_data

        if callback_url:
            data["callback_url"] = callback_url

        
        _disp = dict(data)
        if isinstance(_disp.get("images"), list):
            _disp["images"] = [f"<base64:{len(s)}chars>" for s in _disp["images"]]
        print(f"🔍 [Agnes API] 发送数据: {_disp}")        

        # 6. 发送请求
        result = self._request("videos", data, timeout=300)
        return result
    

    # api_engines/agnes.py

    def video_status(self, video_id: str) -> Dict[str, Any]:
        """
        查询视频生成状态
        使用 GET /agnesapi?video_id=<VIDEO_ID>
        ✅ 内置 429 重试（因为不走 _request，需要自己处理）
        """
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        url = f"{self.base_url}/agnesapi?video_id={video_id}&model_name={self.video_model}"

        max_retries = 6
        wait = 15  # 起始等待 15s
        for attempt in range(max_retries):
            response = requests.get(url, headers=headers, timeout=30)

            if response.status_code == 200:
                return response.json()

            # ✅ 429 限流：指数退避
            if response.status_code == 429:
                print(f"⚠️ 状态查询被限流 (429)，{wait}s 后重试 ({attempt+1}/{max_retries})...")
                time.sleep(wait)
                wait = min(wait * 2, 90)  # 15 → 30 → 60 → 90 封顶
                continue

            # 其他错误直接抛
            raise Exception(f"查询视频状态失败 (HTTP {response.status_code}): {response.text[:200]}")

        raise Exception(f"状态查询连续 {max_retries} 次被限流，放弃")
        
    
    # api_engines/agnes.py

    def wait_for_video(self, video_id: str, max_wait: int = 900, poll_interval: int = 10) -> str:
        """
        等待视频生成完成（抗限流版）

        参数：
            video_id:      任务ID
            max_wait:      最大等待时间（默认 900s，5s视频约50s，12s视频可能120s+，留足余量）
            poll_interval: 基础轮询间隔（默认 10s，不要低于 8s，否则会触发 status queries 限流）

        策略：
            - 基础轮询 10s
            - 单次状态查询失败由 video_status 内部重试
            - 若 video_status 最终仍失败，这里再做一层 15→30→60 退避
        """
        start_time = time.time()
        consecutive_fail = 0
        backoff = 15

        while time.time() - start_time < max_wait:
            try:
                status = self.video_status(video_id)
                consecutive_fail = 0
                backoff = 15
            except Exception as e:
                consecutive_fail += 1
                print(f"⚠️ 状态查询失败 ({consecutive_fail}): {str(e)[:120]}")
                if consecutive_fail >= 5:
                    raise Exception(f"状态查询连续失败 {consecutive_fail} 次，放弃")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue

            state = status.get('status', '')
            progress = status.get('progress', 0)
            print(f"📊 状态: {state}, 进度: {progress}%")

            if state == 'completed':
                url = status.get('video_url', status.get('url', ''))
                if url:
                    return url
                # 偶发：completed 但 url 还没写好，等一轮
                time.sleep(poll_interval)
                continue

            if state in ('failed', 'error'):
                error = status.get('error', '未知错误')
                raise Exception(f"视频生成失败: {error}")

            # 进度快了可以适当缩短间隔（但不要低于 8s）
            sleep_time = poll_interval
            if progress and progress >= 90:
                sleep_time = 8
            time.sleep(sleep_time)

        raise Exception(f"视频生成超时 ({max_wait}s)")
    
    def wait_for_video_new(self, video_id: str, max_wait: int = 600) -> str:
        """等待视频生成完成（改进版：避免限流）"""
        start_time = time.time()
        last_progress = -1
        # 初始轮询间隔（秒）
        poll_interval = 3
        # 遇到 429 时的退避间隔
        backoff_interval = 10
        
        while time.time() - start_time < max_wait:
            try:
                status = self.video_status(video_id)
                state = status.get('status', '')
                progress = status.get('progress', 0)
                
                # 打印进度
                if progress != last_progress:
                    print(f"⏳ 视频生成进度: {progress}%")
                    last_progress = progress
                
                if state in ('completed', 'succeeded'):
                    video_url = status.get('video_url', status.get('url', ''))
                    if video_url:
                        return video_url
                    else:
                        time.sleep(2)
                        continue
                
                if state in ('failed', 'error'):
                    error = status.get('error', '未知错误')
                    raise Exception(f"视频生成失败: {error}")
                
                # 动态轮询间隔：前120秒每3秒查一次，之后每5秒
                elapsed = time.time() - start_time
                if elapsed < 120:
                    time.sleep(poll_interval)
                else:
                    time.sleep(5)
                    
            except Exception as e:
                # 检查是否为限流错误
                if "429" in str(e) or "rate limit" in str(e).lower():
                    print(f"⚠️ 状态查询限流，等待 {backoff_interval} 秒后重试...")
                    time.sleep(backoff_interval)
                    # 增加退避间隔（逐步增加到 15 秒）
                    backoff_interval = min(backoff_interval + 5, 15)
                    continue
                else:
                    raise
        
        raise Exception(f"视频生成超时 ({max_wait}s)")
    
    # ==================== 图片反推 ====================
    
    def image_to_text(
        self,
        image: Image.Image,
        prompt: str = "请描述这张图片的内容",
        model: str = None,
    ) -> str:
        """
        图片反推（多模态理解）
        
        Args:
            image: 图片
            prompt: 提示词（默认：请描述这张图片的内容）
            model: 模型名称（默认使用 vision_model）
        
        Returns:
            图片描述文本
        """
        model = model or self.vision_model
        
        image_base64 = self._image_to_base64(image)
        
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_base64}"}}
                ]
            }
        ]
        
        data = {
            "model": model,
            "messages": messages,
            "max_tokens": 512,
            "temperature": 0.7,
        }
        
        print(f"🔍 Agnes AI 图片反推")
        print(f"🔍 模型: {model}")
        
        result = self._request("chat/completions", data)
        
        if 'choices' in result and result['choices']:
            return result['choices'][0].get('message', {}).get('content', '')
        
        raise Exception(f"无法解析图片反推结果: {json.dumps(result)[:300]}")
    
    # ==================== 工具方法 ====================
    
    def get_usage(self) -> Dict[str, Any]:
        """获取使用量信息"""
        return {"info": "请登录 https://platform.agnes-ai.com/ 查看使用量"}
    
    def get_name(self) -> str:
        return f"Agnes AI (图像: {self.image_model}, 文本: {self.text_model})"
    
    def get_model(self) -> str:
        return self.image_model