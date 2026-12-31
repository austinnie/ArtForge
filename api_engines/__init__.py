# api_engines/__init__.py
"""API 图像生成引擎工厂(懒加载)。

非中国路由骨架已接线:pollinations / huggingface / freeapi / openrouter /
replicate / stability / free_multimodal_proxy / freellmapi(+ agnes 主路由)。
BigModel(智谱 cogview-3-flash 免费文生图 + cogvideox-flash 免费视频)
为用户明确选用的免费方案,单独启用。中国路由 siliconflow/tongyi/yige/
hunyuan 按用户要求不启用,create_engine 明确报错,不导入其模块。
Agnes 只用主路由 apihub.agnes-ai.com,海外与中国不是同一个 Key,
不切中国路由。
"""

import functools
import importlib
import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

from .base import BaseEngine

# provider -> 元数据(key_env=None 表示无需 Key;local=True 表示本地代理)
ENGINE_SPECS: Dict[str, Dict[str, Any]] = {
    "agnes": {
        "name": "Agnes AI(主路由)", "module": "agnes", "cls": "AgnesEngine",
        "key_env": "AGNES_API_KEY", "cost": "限时免费", "local": False,
        "key_hint": "在 .env 设置 AGNES_API_KEY(海外主路由 Key,勿用中国路由 Key)",
        "capabilities": ["text", "image", "video", "vision"],
    },
    "bigmodel": {
        "name": "BigModel 智谱 CogView 免费生图", "module": "bigmodel",
        "cls": "BigModelEngine",
        "key_env": "BIGMODEL_API_KEY",
        "key_envs": ["BIGMODEL_API_KEY", "ZHIPU_API_KEY"],
        "cost": "cogview-3-flash 免费文生图", "local": False,
        "key_hint": "在 .env 设置 BIGMODEL_API_KEY 或 ZHIPU_API_KEY"
                    "(https://bigmodel.cn/usercenter/proj-mgmt/apikeys)",
        "capabilities": ["image", "video"],
    },
    "cloudflare": {
        "name": "Cloudflare Workers AI FLUX 免费生图", "module": "cloudflare",
        "cls": "CloudflareEngine",
        "key_env": "CLOUDFLARE_API_TOKEN",
        "key_envs": ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"],
        "required_envs": ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"],
        "cost": "免费档每天 10,000 neurons", "local": False,
        "key_hint": "在 .env 设置 CLOUDFLARE_ACCOUNT_ID 与 CLOUDFLARE_API_TOKEN"
                    "(https://dash.cloudflare.com → AI → Workers AI → Use REST API)",
        "capabilities": ["image"],
    },
    "pollinations": {
        "name": "Pollinations", "module": "pollinations", "cls": "PollinationsEngine",
        "key_env": "POLLINATIONS_API_KEY", "cost": "图片/文本免费模型,视频付费余额",
        "local": False,
        "key_hint": "在 .env 设置 POLLINATIONS_API_KEY(https://enter.pollinations.ai/keys)",
        "capabilities": ["image", "audio", "text", "video(付费)"],
    },
    "huggingface": {
        "name": "HuggingFace", "module": "huggingface", "cls": "HuggingFaceEngine",
        "key_env": "HF_API_TOKEN", "cost": "免费限速额度", "local": False,
        "key_hint": "在 .env 设置 HF_API_TOKEN(https://huggingface.co/settings/tokens)",
        "capabilities": ["image"],
    },
    "freeapi": {
        "name": "FreeAPI(社区免费代理)", "module": "freeapi", "cls": "FreeAPIEngine",
        "key_env": None, "cost": "免费,IP 限流,可靠性低", "local": False,
        "key_hint": "无需 Key;可在 .env 设置 FREEAPI_MODEL / FREEAPI_BASE_URL",
        "capabilities": ["image"],
    },
    "openrouter": {
        "name": "OpenRouter", "module": "openrouter", "cls": "OpenRouterEngine",
        "key_env": "OPENROUTER_API_KEY", "cost": "付费聚合", "local": False,
        "key_hint": "在 .env 设置 OPENROUTER_API_KEY(https://openrouter.ai)",
        "capabilities": ["image"],
    },
    "replicate": {
        "name": "Replicate", "module": "replicate", "cls": "ReplicateEngine",
        "key_env": "REPLICATE_API_TOKEN", "cost": "付费,有限免费 runs", "local": False,
        "key_hint": "在 .env 设置 REPLICATE_API_TOKEN(https://replicate.com)",
        "capabilities": ["image", "image-to-image"],
    },
    "stability": {
        "name": "Stability AI", "module": "stability", "cls": "StabilityEngine",
        "key_env": "STABILITY_API_KEY", "cost": "付费", "local": False,
        "key_hint": "在 .env 设置 STABILITY_API_KEY(https://platform.stability.ai/account/keys)",
        "capabilities": ["image", "image-to-image"],
    },
    "free_multimodal_proxy": {
        "name": "Free Multimodal Proxy(本地)", "module": "free_multimodal_proxy",
        "cls": "FreeMultimodalProxyEngine",
        "key_env": None, "cost": "免费,需本地部署代理", "local": True,
        "key_hint": "先本地启动代理(默认 http://localhost:8080/v1),或在 .env 设置 FREE_MULTIMODAL_PROXY_URL",
        "capabilities": ["image"],
    },
    "freellmapi": {
        "name": "FreeLLMAPI(本地)", "module": "freellmapi", "cls": "FreeLLMAPIEngine",
        "key_env": None, "cost": "免费聚合 LLM,需本地部署", "local": True,
        "key_hint": "先本地启动 FreeLLMAPI(默认 http://localhost:3000/v1),或在 .env 设置 FREELLMAPI_URL",
        "capabilities": ["text", "image(后端有图像模型时)"],
    },
}

ALIASES = {
    "zhipu": "bigmodel", "glm": "bigmodel", "cogview": "bigmodel",
    "cf": "cloudflare", "workers_ai": "cloudflare", "flux": "cloudflare",
    "hf": "huggingface", "hugging_face": "huggingface",
    "free_api": "freeapi", "free-multimodal-proxy": "free_multimodal_proxy",
    "free_llm_api": "freellmapi", "free-llm-api": "freellmapi",
}

# 中国路由:用户未确认启用,明确禁用(不导入、不调用)。
DISABLED_CHINA_PROVIDERS = {"siliconflow", "tongyi", "yige", "hunyuan"}


def normalize_provider(provider: str) -> str:
    p = str(provider or "").strip().lower()
    return ALIASES.get(p, p)


def _cfg(config: Optional[Dict[str, Any]], key: str, default=None):
    if config and config.get(key) not in (None, ""):
        return config.get(key)
    return os.environ.get(key) or default


def _load_cls(spec: Dict[str, Any]):
    mod = importlib.import_module(f".{spec['module']}", __package__)
    return getattr(mod, spec["cls"])


def _gate_engine(engine, provider: str):
    """给引擎实例的生成入口套统一安全门(core.safety.gate_prompt)。

    门放在 create_engine 这一层:所有经工厂拿到的引擎(包含 PWA 文生图
    绕过 ImageGenerator 直接调 engine.generate_single 的一路)都过门;
    image_to_image 带参考图按真人链路(real_person=True)过门。
    与 ImageGenerator 层重复过门时 gate 幂等(替换后无命中词、后缀不叠加),
    且只在 hit_count>0 或过滤未生效时打日志,命中数不重复计。
    过滤模块不可用时 fail-closed:明确报错,不放行生成。
    """
    if getattr(engine, "_safety_gated", False):
        return engine

    def _wrap(method_name: str, real_person_default: bool):
        original = getattr(engine, method_name, None)
        if not callable(original):
            return

        @functools.wraps(original)
        def _gated(*args, **kwargs):
            # image_to_image 带参考图恒按真人链路,不接受调用方降级
            real_person = (bool(kwargs.pop("real_person", False))
                           or real_person_default)
            if args:
                prompt = args[0]
            else:
                prompt = kwargs.get("prompt", "")
            try:
                from core.safety import gate_prompt
            except Exception as exc:
                raise RuntimeError(
                    "统一安全过滤(core.safety)不可用,已 fail-closed "
                    f"拒绝生成: {exc}") from exc
            gated, info = gate_prompt(
                prompt,
                style=str(kwargs.get("style", "") or ""),
                subject=str(kwargs.get("subject", "") or ""),
                real_person=real_person)
            if info["hit_count"] or not info["effective"]:
                logger.info(
                    "[safety] %s.%s %s 命中替换 %d 处",
                    provider, method_name, info["status"],
                    info["hit_count"])
            if args:
                args = (gated,) + args[1:]
            else:
                kwargs["prompt"] = gated
            return original(*args, **kwargs)

        _gated._safety_gated = True
        setattr(engine, method_name, _gated)

    _wrap("generate_single", False)
    _wrap("image_to_image", True)
    engine._safety_gated = True
    return engine


def create_engine(provider: str, config: Optional[Dict[str, Any]] = None):
    """创建 API 引擎实例(懒加载;无 Key 时明确报错,不静默)。

    返回的实例 generate_single / image_to_image 已套统一安全门。
    """
    engine = _create_engine_ungated(provider, config)
    return _gate_engine(engine, normalize_provider(provider))


def _create_engine_ungated(provider: str,
                           config: Optional[Dict[str, Any]] = None):
    config = config or {}
    p = normalize_provider(provider)
    if p in DISABLED_CHINA_PROVIDERS:
        raise ValueError(
            f"引擎 {p} 是中国路由,按当前设置不启用;"
            "请改用 agnes/pollinations/huggingface/freeapi/openrouter/"
            "replicate/stability/free_multimodal_proxy/freellmapi")
    spec = ENGINE_SPECS.get(p)
    if spec is None:
        raise ValueError(
            f"不支持的 API 提供商: {provider};可用: {', '.join(ENGINE_SPECS)}")
    key_env = spec["key_env"]
    key_envs = spec.get("key_envs") or ([key_env] if key_env else [])
    key = next((_cfg(config, k) for k in key_envs if _cfg(config, k)), None)
    required = spec.get("required_envs") or []
    if required and not all(_cfg(config, k) for k in required):
        raise ValueError(f"引擎 {p} 未配置完整:{spec['key_hint']}")
    if key_env and not key:
        raise ValueError(f"引擎 {p} 未配置 Key:{spec['key_hint']}")
    cls = _load_cls(spec)
    if p == "agnes":
        return cls(api_key=key, base_url=_cfg(config, "AGNES_BASE_URL"),
                   model=_cfg(config, "AGNES_MODEL"),
                   image_model=_cfg(config, "AGNES_IMAGE_MODEL"),
                   text_model=_cfg(config, "AGNES_TEXT_MODEL"),
                   video_model=_cfg(config, "AGNES_VIDEO_MODEL"),
                   vision_model=_cfg(config, "AGNES_VISION_MODEL"))
    if p == "bigmodel":
        return cls(api_key=key,
                   model=_cfg(config, "BIGMODEL_IMAGE_MODEL",
                              "cogview-3-flash"),
                   base_url=_cfg(config, "BIGMODEL_BASE_URL"))
    if p == "cloudflare":
        return cls(api_token=_cfg(config, "CLOUDFLARE_API_TOKEN"),
                   account_id=_cfg(config, "CLOUDFLARE_ACCOUNT_ID"),
                   model=_cfg(config, "CLOUDFLARE_IMAGE_MODEL",
                              "@cf/black-forest-labs/flux-1-schnell"))
    if p == "pollinations":
        return cls(api_key=key, model=_cfg(config, "POLLINATIONS_MODEL"),
                   video_model=_cfg(config, "POLLINATIONS_VIDEO_MODEL"),
                   audio_model=_cfg(config, "POLLINATIONS_AUDIO_MODEL"))
    if p == "huggingface":
        return cls(api_token=key, model=_cfg(config, "HF_MODEL", "sdxl"))
    if p == "freeapi":
        return cls(model=_cfg(config, "FREEAPI_MODEL", "qwen3.7-plus"),
                   base_url=_cfg(config, "FREEAPI_BASE_URL"))
    if p == "openrouter":
        return cls(api_key=key,
                   model=_cfg(config, "OPENROUTER_MODEL", "bytedance-seed/seedream-4.5"))
    if p == "replicate":
        return cls(api_token=key,
                   model=_cfg(config, "REPLICATE_MODEL", "stability-ai/stable-diffusion"))
    if p == "stability":
        return cls(api_key=key,
                   model=_cfg(config, "STABILITY_MODEL", "stable-diffusion-xl-1024-v1-0"))
    if p == "free_multimodal_proxy":
        return cls(base_url=_cfg(config, "FREE_MULTIMODAL_PROXY_URL"),
                   model=_cfg(config, "FREE_MULTIMODAL_PROXY_MODEL", "zimage"),
                   proxy_token=_cfg(config, "FREE_MULTIMODAL_PROXY_TOKEN"))
    if p == "freellmapi":
        return cls(base_url=_cfg(config, "FREELLMAPI_URL"),
                   model=_cfg(config, "FREELLMAPI_MODEL", "auto"),
                   api_key=_cfg(config, "FREELLMAPI_API_KEY"))
    raise ValueError(f"不支持的 API 提供商: {provider}")


def engine_status(provider: str, config: Optional[Dict[str, Any]] = None,
                  probe: bool = False) -> Dict[str, Any]:
    """单引擎状态(只报 Key 是否配置,绝不回显 Key)。

    probe=False 只查配置/可导入;probe=True 才发轻量网络健康检查
    (本地代理查 /models,云端查模型列表类端点,不生成、不扣费)。
    """
    config = config or {}
    p = normalize_provider(provider)
    if p in DISABLED_CHINA_PROVIDERS:
        return {"id": p, "name": p, "enabled": False, "china_route": True,
                "configured": False, "ready": False,
                "message": "中国路由,按当前设置不启用"}
    spec = ENGINE_SPECS.get(p)
    if spec is None:
        return {"id": p, "name": p, "enabled": False, "configured": False,
                "ready": False, "message": f"未知引擎;可用: {', '.join(ENGINE_SPECS)}"}
    key_env = spec["key_env"]
    key_envs = spec.get("key_envs") or ([key_env] if key_env else [])
    required = spec.get("required_envs") or []
    configured = (all(_cfg(config, k) for k in required) if required
                  else True if not key_env else any(_cfg(config, k)
                                                     for k in key_envs))
    st: Dict[str, Any] = {
        "id": p, "name": spec["name"], "enabled": True, "china_route": False,
        "cost": spec["cost"], "local": spec["local"],
        "capabilities": spec["capabilities"],
        "key_env": "/".join(key_envs) if key_envs else None, "key_configured": configured if key_env else None,
        "configured": configured, "ready": False,
        "message": "已配置" if configured else f"未配置 Key:{spec['key_hint']}",
    }
    if not configured:
        return st
    try:
        engine = create_engine(p, config)
    except Exception as e:
        st["message"] = f"初始化失败: {e}"
        return st
    st["model"] = getattr(engine, "model", None) or getattr(engine, "image_model", None)
    st["base_url"] = getattr(engine, "base_url", None) or getattr(engine, "url", None)
    health = getattr(engine, "health_check", None)
    if callable(health):
        try:
            h = health(probe=probe)
            st.update({k: v for k, v in h.items() if k not in ("id", "name")})
        except TypeError:
            try:
                st.update(health())
            except Exception as e:
                st["message"] = f"健康检查失败: {e}"
        except Exception as e:
            st["message"] = f"健康检查失败: {e}"
    else:
        st["ready"] = True
        st["message"] = "已配置(无健康检查实现)"
    return st


def list_engines_status(config: Optional[Dict[str, Any]] = None,
                        probe: bool = False) -> List[Dict[str, Any]]:
    """全部非中国引擎状态 + 中国路由禁用标记。"""
    rows = [engine_status(p, config, probe=probe) for p in ENGINE_SPECS]
    rows += [engine_status(p, config) for p in sorted(DISABLED_CHINA_PROVIDERS)]
    return rows


# 兼容旧名称
create_api_engine = create_engine

__all__ = ["BaseEngine", "ENGINE_SPECS", "DISABLED_CHINA_PROVIDERS",
           "create_engine", "create_api_engine", "engine_status",
           "list_engines_status", "normalize_provider"]


def __getattr__(name: str):
    """兼容旧式 `from api_engines import PollinationsEngine` 懒加载。"""
    for spec in ENGINE_SPECS.values():
        if spec["cls"] == name:
            return _load_cls(spec)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
