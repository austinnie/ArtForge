
"""
image_generator - 图像生成 Skill

功能：
  - 文生图（text-to-image）
  - 图生图（image-to-image）
  - 多 API 提供商切换
  - 自动回退（API 失败时切换）
"""

import os
import time
import json
import logging
import random
from pathlib import Path
from typing import Dict, Any, Optional, List
from datetime import datetime

from PIL import Image

logger = logging.getLogger(__name__)

# ==================== 常量配置 ====================
DEFAULT_IMAGE_WIDTH = 1024
DEFAULT_IMAGE_HEIGHT = 1024
DEFAULT_STEPS = 25
DEFAULT_CFG = 7.5
DEFAULT_ENGINE = "agnes"


class ImageGenerator:
    """图像生成 Skill（文生图 / 图生图）"""

    # 可用的图像引擎
    AVAILABLE_ENGINES = [
        "agnes", "pollinations", "bigmodel", "cloudflare",
        "huggingface", "freeapi", "stability", "replicate",
    ]

    # 文生图可选引擎(2026-12-31 规则:文生图可选 API,图生图固定 Agnes)
    TEXT_ENGINES = ("agnes", "pollinations", "bigmodel", "cloudflare")
    _ENGINE_ALIASES = {"zhipu": "bigmodel", "glm": "bigmodel",
                       "cogview": "bigmodel", "cf": "cloudflare",
                       "workers_ai": "cloudflare", "flux": "cloudflare"}

    @classmethod
    def normalize_engine(cls, name):
        n = str(name or "").strip().lower()
        return cls._ENGINE_ALIASES.get(n, n)

    # 引擎自动回退顺序
    FALLBACK_ORDER = ["agnes", "pollinations", "freeapi", "huggingface"]

    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}
        self.name = "image_generator"
        self.version = "1.0.0"
        self._setup_logging()
        self._setup_config()

        # ✅ 初始化图像引擎
        self._image_engine = None
        self._image_engine_provider = None
        self._init_image_engine()

        logger.info("ImageGenerator 初始化完成")

    def _setup_logging(self):
        log_level = self.config.get("log_level", "INFO")
        logging.basicConfig(
            level=getattr(logging, log_level.upper()),
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

    def _setup_config(self):
        defaults = {
            "output_dir": "./output/images",
            "image_width": DEFAULT_IMAGE_WIDTH,
            "image_height": DEFAULT_IMAGE_HEIGHT,
            "steps": DEFAULT_STEPS,
            "cfg": DEFAULT_CFG,
            "engine": DEFAULT_ENGINE,
            "negative_prompt": "text, watermark, signature, low quality, blurry, ugly, deformed",
            "auto_fallback": True,   # API 失败时自动切换引擎
            "engine_priority": self.FALLBACK_ORDER,  # 回退顺序
        }
        for key, value in defaults.items():
            if key not in self.config:
                self.config[key] = value

        Path(self.config["output_dir"]).mkdir(parents=True, exist_ok=True)

    # ==================== 引擎初始化 ====================

    def _init_image_engine(self):
        """初始化图像引擎（支持多个提供商）"""
        try:
            import sys
            project_root = Path(__file__).parents[2]
            if str(project_root) not in sys.path:
                sys.path.insert(0, str(project_root))

            from api_engines import create_engine
            from config.settings import settings

            engine_name = self.config.get("engine", DEFAULT_ENGINE)
            self._image_engine = self._create_engine_by_name(engine_name, settings)
            if self._image_engine:
                self._image_engine_provider = engine_name
                logger.info(f"✅ 图像引擎已加载: {engine_name} ({self._image_engine.get_name()})")
            else:
                logger.warning(f"⚠️ 图像引擎初始化失败: {engine_name}")

        except Exception as e:
            logger.warning(f"⚠️ 图像引擎初始化异常: {e}")
            self._image_engine = None

    def _create_engine_by_name(self, engine_name: str, settings) -> Optional[Any]:
        """根据引擎名称创建引擎实例(统一走 settings.get_engine_config,
        含 bigmodel/cloudflare 文生图分支)。"""
        try:
            from api_engines import create_engine
            engine_name = self.normalize_engine(engine_name)
            if engine_name not in self.AVAILABLE_ENGINES:
                logger.warning(f"⚠️ 未知图像引擎: {engine_name}")
                return None
            config = {}
            if hasattr(settings, "get_engine_config"):
                config = settings.get_engine_config(engine_name) or {}
            return create_engine(engine_name, config)
        except Exception as e:
            logger.warning(f"⚠️ 创建引擎 {engine_name} 失败: {e}")
            return None

    def _switch_engine(self, engine_name: str) -> bool:
        """切换到指定的引擎"""
        try:
            from config.settings import settings
            engine = self._create_engine_by_name(engine_name, settings)
            if engine:
                self._image_engine = engine
                self._image_engine_provider = engine_name
                logger.info(f"🔄 已切换到引擎: {engine_name}")
                return True
            return False
        except Exception as e:
            logger.warning(f"⚠️ 切换引擎失败: {e}")
            return False

    # ==================== 统一安全门 ====================

    def _safety_gate(self, prompt: str, real_person: bool = False,
                     style: str = "", subject: str = ""):
        """过 core.safety 统一门,返回 (处理后 prompt, info)。

        effective(SAFE_MODE and ENABLE_SAFETY_CHECK)时替换+黑名单拦截;
        任一开关关不做普通替换/拦截(结果 info.status 显示「过滤未生效」);
        硬黑名单任何设置都拦截。命中抛 SafetyBlockedError,由调用方按
        既有口径返回 {"status": "error", ...},不静默成功、不回退换引擎。
        过滤模块不可用时 fail-closed 明确报错。
        """
        import sys
        project_root = Path(__file__).resolve().parents[2]
        if str(project_root) not in sys.path:
            sys.path.insert(0, str(project_root))
        try:
            from core.safety import gate_prompt
        except Exception as exc:
            raise RuntimeError(
                "统一安全过滤(core.safety)不可用,已 fail-closed "
                f"拒绝生成: {exc}") from exc
        gated, info = gate_prompt(prompt, style=style, subject=subject,
                                  real_person=real_person)
        if info["hit_count"] or not info["effective"]:
            logger.info("[safety] %s 命中替换 %d 处",
                        info["status"], info["hit_count"])
        return gated, info

    @staticmethod
    def _safety_info(info) -> Dict[str, Any]:
        return {"status": info["status"], "effective": info["effective"],
                "hit_count": info["hit_count"], "hits": info["hits"]}

    # ==================== 文生图 ====================

    def generate(self, prompt: str, **kwargs) -> Dict[str, Any]:
        """
        文生图

        Args:
            prompt: 提示词
            width: 宽度
            height: 高度
            steps: 推理步数
            cfg: 引导强度
            seed: 随机种子
            negative: 负面提示词
            engine: 指定引擎（覆盖默认）

        Returns:
            {
                "status": "success",
                "result": {
                    "image_path": "...",
                    "width": 1024,
                    "height": 1024,
                    "engine": "agnes",
                    "seed": 12345,
                    "prompt": "...",
                    "generated_at": "..."
                }
            }
        """
        start_time = time.time()
        logger.info(f"执行技能: {self.name} (v{self.version})")

        try:
            if not prompt:
                return {"status": "error", "error": "prompt 不能为空"}

            # 统一安全门(拦截抛错 -> 下方 except 返回 error,不换引擎回退)
            prompt, safety_info = self._safety_gate(
                prompt,
                real_person=bool(kwargs.get("real_person")),
                style=str(kwargs.get("style", "") or ""),
                subject=str(kwargs.get("subject", "") or ""))

            width = kwargs.get("width", self.config["image_width"])
            height = kwargs.get("height", self.config["image_height"])
            steps = kwargs.get("steps", self.config["steps"])
            cfg = kwargs.get("cfg", self.config["cfg"])
            seed = kwargs.get("seed", random.randint(1, 2**32 - 1))
            negative = kwargs.get("negative", self.config["negative_prompt"])
            explicit_engine = kwargs.get("engine")
            engine_name = self.normalize_engine(
                explicit_engine or self.config.get("engine"))
            # 显式指定引擎(kwargs 或 config auto_fallback=False)时不静默回退
            no_fallback = bool(explicit_engine) or \
                self.config.get("auto_fallback") is False

            if engine_name and engine_name != self._image_engine_provider:
                if not self._switch_engine(engine_name):
                    return {"status": "error",
                            "error": f"文生图引擎 {engine_name} 初始化失败"
                                     "(未配置 Key 或引擎不可用),未静默切换"}
            if not self._image_engine:
                return {"status": "error",
                        "error": f"文生图引擎 {engine_name} 不可用"}

            image = self._generate_with_fallback(
                prompt=prompt,
                negative=negative,
                width=width,
                height=height,
                steps=steps,
                cfg=cfg,
                seed=seed,
                allow_fallback=not no_fallback,
            )

            if image is None:
                return {"status": "error",
                        "error": f"图像生成失败(引擎 {engine_name} 不可用"
                                 + (",未静默回退)" if no_fallback
                                    else ",所有引擎均不可用)")}

            # ✅ 保存图片
            image_path = self._save_image(image, prompt, "text2img")

            return {
                "status": "success",
                "result": {
                    "image_path": image_path,
                    "width": image.size[0],
                    "height": image.size[1],
                    "engine": self._image_engine_provider,
                    "engine_requested": engine_name,
                    "seed": seed,
                    "prompt": prompt,
                    "safety": self._safety_info(safety_info),
                    "generated_at": datetime.now().isoformat(),
                    "elapsed": f"{time.time() - start_time:.2f}s",
                },
                "metadata": {
                    "skill": self.name,
                    "version": self.version,
                }
            }

        except Exception as e:
            logger.error(f"执行失败: {e}")
            import traceback
            traceback.print_exc()
            return {"status": "error", "error": str(e), "skill": self.name}

    def _generate_with_fallback(self, prompt, negative, width, height, steps, cfg, seed, allow_fallback=True) -> Optional[Image.Image]:
        """带自动回退的图像生成(allow_fallback=False 时只用当前引擎)"""
        auto_fallback = allow_fallback and self.config.get("auto_fallback", True)
        priority = self.config.get("engine_priority", self.FALLBACK_ORDER)

        # 首先尝试当前引擎
        engines_to_try = [self._image_engine_provider]
        if auto_fallback:
            for eng in priority:
                if eng not in engines_to_try:
                    engines_to_try.append(eng)

        for engine_name in engines_to_try:
            if not engine_name:
                continue

            # 切换引擎（如果与当前不同）
            if engine_name != self._image_engine_provider:
                if not self._switch_engine(engine_name):
                    continue

            if not self._image_engine:
                continue

            try:
                logger.info(f"🎨 使用引擎 {engine_name} 生成图片...")
                image = self._image_engine.generate_single(
                    prompt=prompt,
                    negative=negative,
                    width=width,
                    height=height,
                    steps=steps,
                    cfg=cfg,
                    seed=seed,
                )
                return image
            except Exception as e:
                # 安全拦截不回退换引擎重试,直接上抛明确报错
                if type(e).__name__ == "SafetyBlockedError":
                    raise
                logger.warning(f"⚠️ 引擎 {engine_name} 生成失败: {e}")
                continue

        return None

    # ==================== 图生图 ====================

    def generate_from_image(self, prompt: str, image: Image.Image, **kwargs) -> Dict[str, Any]:
        """
        图生图

        Args:
            prompt: 提示词
            image: 参考图（PIL Image）
            strength: 修改强度（0-1）
            width/height: 输出尺寸
            engine: 指定引擎

        Returns:
            {
                "status": "success",
                "result": {
                    "image_path": "...",
                    "engine": "agnes",
                    ...
                }
            }
        """
        start_time = time.time()
        logger.info(f"执行技能: {self.name} (v{self.version}) - 图生图")

        try:
            if not prompt:
                return {"status": "error", "error": "prompt 不能为空"}
            if image is None:
                return {"status": "error", "error": "image 不能为空"}

            # 统一安全门:带参考图/人物锁脸按真人链路,艺术豁免不适用
            prompt, safety_info = self._safety_gate(
                prompt, real_person=True,
                style=str(kwargs.get("style", "") or ""),
                subject=str(kwargs.get("subject", "") or ""))

            engine_name = self.normalize_engine(
                kwargs.get("engine") or self.config.get("engine"))
            # 规则:图生图固定 Agnes。传入其他引擎明确报错,不静默切换/忽略参考图
            if engine_name != "agnes":
                return {
                    "status": "error",
                    "error": f"图生图固定 Agnes:收到 engine={engine_name},"
                             "已拒绝(文生图才可选其他 API)",
                }

            # 参考图归一化: 支持 PIL Image / 路径 / 两者的列表
            def _to_img(x):
                if isinstance(x, (str, Path)):
                    return Image.open(x).convert("RGB")
                return x
            if isinstance(image, (list, tuple)):
                image = [_to_img(x) for x in image]
                first = image[0]
            else:
                image = _to_img(image)
                first = image

            width = kwargs.get("width", first.size[0])
            height = kwargs.get("height", first.size[1])
            steps = kwargs.get("steps", self.config["steps"])
            cfg = kwargs.get("cfg", self.config["cfg"])
            strength = kwargs.get("strength", 0.7)
            seed = kwargs.get("seed", random.randint(1, 2**32 - 1))
            if self._image_engine_provider != "agnes":
                if not self._switch_engine("agnes"):
                    return {"status": "error",
                            "error": "图生图引擎 Agnes 初始化失败"}
            if not hasattr(self._image_engine, "image_to_image"):
                return {
                    "status": "error",
                    "error": f"{self._image_engine_provider} 不支持图生图",
                }

            logger.info(f"🎨 使用引擎 {self._image_engine_provider} 图生图...")

            result_image = self._image_engine.image_to_image(
                prompt=prompt,
                image=image,
                strength=strength,
                width=width,
                height=height,
                steps=steps,
                cfg=cfg,
                seed=seed,
            )

            image_path = self._save_image(result_image, prompt, "img2img")

            return {
                "status": "success",
                "result": {
                    "image_path": image_path,
                    "width": result_image.size[0],
                    "height": result_image.size[1],
                    "engine": self._image_engine_provider,
                    "engine_requested": engine_name,
                    "strength": strength,
                    "seed": seed,
                    "prompt": prompt,
                    "safety": self._safety_info(safety_info),
                    "generated_at": datetime.now().isoformat(),
                    "elapsed": f"{time.time() - start_time:.2f}s",
                },
                "metadata": {
                    "skill": self.name,
                    "version": self.version,
                }
            }

        except Exception as e:
            logger.error(f"执行失败: {e}")
            import traceback
            traceback.print_exc()
            return {"status": "error", "error": str(e), "skill": self.name}

    # ==================== 工具方法 ====================


    def generate_portrait(self, scene: str, outfit: str = "", angle: str = "",
                          strength: float = 0.6, refs_count: int = 1,
                          character: str = "heroine",
                          **kwargs) -> Dict[str, Any]:
        """单人出图: character 可选(默认 heroine),默认只传1张参考图。

        character="none" 时不锁人物、0 张参考图,走文生图。
        refs_count=2 需调用方显式指定,最多2张。
        """
        import sys
        root = Path(__file__).resolve().parents[2]
        if str(root / "scripts") not in sys.path:
            sys.path.insert(0, str(root / "scripts"))
        from portrait_reference import refs, build_prompt
        prompt = build_prompt(scene, outfit, angle=angle, character=character)
        ref_list = refs(angle, count=refs_count, character=character,
                        scene=scene, outfit=outfit)
        # 统一安全门:有参考图锁脸按真人链路;none 不锁人物按普通文生图。
        # 下游 generate/generate_from_image 还会过门,gate 幂等不叠加后缀。
        try:
            prompt, _safety_info = self._safety_gate(
                prompt, real_person=bool(ref_list))
        except Exception as e:
            logger.error(f"安全过滤拦截: {e}")
            return {"status": "error", "error": str(e), "skill": self.name}
        if not ref_list:  # none: 不锁人物,文生图
            return self.generate(prompt, **kwargs)
        return self.generate_from_image(
            prompt, ref_list, strength=strength, **kwargs)

    def _save_image(self, image: Image.Image, prompt: str, prefix: str = "img") -> str:
        """保存图片。

        命名规则：{prefix}_{序号:02d}_{时间戳}.png
        不再把 prompt 拼进文件名（避免 AI 痕迹 + 中文乱码）。
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_dir = Path(self.config["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)

        # 找下一个可用序号
        existing = sorted(output_dir.glob(f"{prefix}_*.png"))
        next_idx = len(existing) + 1

        filename = f"{prefix}_{next_idx:02d}_{timestamp}.png"
        filepath = output_dir / filename

        image.save(filepath)
        logger.info(f"✅ 图片已保存: {filepath}")
        return str(filepath)

    def get_engine(self) -> str:
        return self._image_engine_provider

    def get_name(self) -> str:
        return f"ImageGenerator ({self._image_engine_provider})"

    def __repr__(self):
        return f"<ImageGenerator(engine={self._image_engine_provider})>"

