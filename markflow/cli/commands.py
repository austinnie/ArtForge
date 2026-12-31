"""markflow.cli.commands 本地兼容层:按名加载 skills/<name>/skill.py 并执行。"""
import importlib
import inspect
from typing import Dict, Any


# 只放图像编辑类 skill。文本/本地处理类（novel_writer、manga_script_writer、
# manga_bubble_adder、manga_layout_editor）必须走本地 execute，不能被云端生图截走。
CLOUD_SKILLS = {"add_animal_ears":"加上猫耳朵","change_clothes":"换一套服装","change_background":"换背景","change_hair":"换发型","change_expression":"换表情","change_pose":"换姿态","style_transfer":"风格转换","real_to_anime":"转日系动漫风","anime_to_real":"转写实照片","add_glasses":"加上眼镜","change_makeup":"化精致妆容","change_lighting":"换光影氛围","day_night_transfer":"昼夜转换","season_transfer":"季节转换","weather_transfer":"天气转换","old_photo_restore":"老照片修复上色","photo_restorer":"照片修复","colorize_sketch":"素描上色","sketch_to_real":"素描转写实","expand_to_full_body":"扩展为全身","change_age":"年龄变化","change_furniture":"换家具布置","fantasy_character":"奇幻角色装扮","human_to_robot":"仿生机器人风","mecha_generator":"机甲风","add_tattoo":"加纹身图案","change_eye_color":"换瞳色","change_clothing_style":"换服装风格"}

CLOUD_SKILLS = {
    "add_animal_ears": "加上猫耳朵",
    "add_background_objects": "添加背景物体",
    "add_glasses": "加上眼镜",
    "add_tattoo": "加纹身图案",
    "amway_daily": "安利每日内容",
    "anime_to_real": "转写实照片",
    "artforge_daily": "ArtForge 每日内容",
    "bathroom_nude": "浴室裸体风格（敏感）",
    "beach_lingerie": "海滩内衣风格（敏感）",
    "bedroom_lingerie": "卧室内衣风格（敏感）",
    "bedroom_nude": "卧室裸体风格（敏感）",
    "change_age": "年龄变化",
    "change_background": "换背景",
    "change_body_type": "改变体型",
    "change_clothes": "换一套服装",
    "change_clothing_style": "换服装风格",
    "change_expression": "换表情",
    "change_eye_color": "换瞳色",
    "change_face": "换脸",
    "change_furniture": "换家具布置",
    "change_gender": "性别转换",
    "change_hair": "换发型",
    "change_lighting": "换光影氛围",
    "change_makeup": "化精致妆容",
    "change_nationality": "改变国籍/族裔特征",
    "change_perspective": "改变视角",
    "change_pose": "换姿态",
    "change_skin_tone": "改变肤色",
    "chattoimage": "对话生成图像",
    "code_gen_from_md": "从 Markdown 生成代码",
    "code_relations_presents": "代码关系展示",
    "code_reviewer": "代码审查",
    "colorize_sketch": "素描上色",
    "content": "内容管理",
    "controlnet": "ControlNet 控制",
    "controlnet_img2img": "ControlNet 图生图",
    "day_night_transfer": "昼夜转换",
    "doc_generator": "文档生成",
    "exif_injector": "EXIF 注入",
    "expand_to_full_body": "扩展为全身",
    "fantasy_character": "奇幻角色装扮",
    "fix_human_anatomy": "修复人体解剖结构",
    "github_followme": "GitHub 自动关注",
    "github_repo_daily": "GitHub 仓库日报",
    "human_to_robot": "仿生机器人风",
    "imagerecognizer": "图像识别",
    "image_curator": "图像筛选/策展",
    "image_generator": "图像生成",
    "inscription_writer": "题字/铭文书写",
    "intimate_closeup": "亲密特写（敏感）",
    "language_learner": "语言学习",
    "manga_audio_book": "漫画有声书",
    "manga_generator": "漫画生成",
    "manga_style_unifier": "漫画风格统一",
    "manga_to_epub": "漫画转 EPUB",
    "manga_to_pdf": "漫画转 PDF",
    "md_converter": "Markdown 转换",
    "mecha_generator": "机甲风",
    "meta_cleaner": "元数据清理",
    "mosaic_reducer": "马赛克减弱（敏感）",
    "music_generator": "音乐生成",
    "music_player": "音乐播放器",
    "news_aggregator": "新闻聚合",
    "nude_oil_painting": "裸体油画风格（敏感）",
    "nude_sculpture": "裸体雕塑风格（敏感）",
    "old_photo_restore": "老照片修复上色",
    "photo_realistic": "照片写实化",
    "photo_restorer": "照片修复",
    "pool_nude": "泳池裸体风格（敏感）",
    "radio_player": "电台播放器",
    "real_to_anime": "转日系动漫风",
    "remove_clothes": "移除衣物（敏感）",
    "remove_object": "移除物体",
    "replace_object": "替换物体",
    "sd_image_generator": "SD 图像生成",
    "seal_maker": "印章制作",
    "search_engine": "搜索引擎",
    "season_transfer": "季节转换",
    "signatureextractor": "签名提取",
    "sketch_to_real": "素描转写实",
    "social_auto_upload": "社交自动上传",
    "stock_analyzer": "股票分析",
    "style_transfer": "风格转换",
    "tech_hot_article": "科技热文",
    "ukiyoe_converter": "浮世绘转换",
    "video_generator": "视频生成",
    "video_player": "视频播放器",
    "video_sniffer": "视频嗅探/下载",
    "voice_assistant": "语音助手",
    "weather_transfer": "天气转换",
    "wechat_formatter": "微信排版",
    "wechat_liker": "微信点赞",
    "wechat_rss_liker": "微信 RSS 点赞",
}
def execute_skill(skill_name: str, timeout=180, **kwargs) -> Dict[str, Any]:
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        fut = ex.submit(_execute_skill_inner, skill_name, **kwargs)
        try: return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError: return {"status":"error","error":f"{skill_name} 超时 {timeout}s"}
TEXT_ENGINES = ("agnes", "pollinations", "bigmodel", "cloudflare")
_ENGINE_ALIASES = {"zhipu":"bigmodel","glm":"bigmodel","cogview":"bigmodel",
                   "cf":"cloudflare","workers_ai":"cloudflare","flux":"cloudflare"}
def _norm_engine(name):
    n = str(name or "").strip().lower()
    return _ENGINE_ALIASES.get(n, n)
def _execute_skill_inner(skill_name: str, **kwargs) -> Dict[str, Any]:
    import os
    # engine 只认顶层显式字段;params JSON 里的 engine 在 PWA 层已被剥离,
    # 这里再 pop 一次,本地技能也拿不到,防绕过规则注入。
    engine_req = _norm_engine(kwargs.pop("engine", None)) or None
    if os.environ.get("SKILL_ENGINE","cloud") == "cloud" and skill_name in CLOUD_SKILLS:
        try:
            from skills.image_generator.skill import ImageGenerator
            prompt = kwargs.get("prompt") or CLOUD_SKILLS[skill_name]
            img = kwargs.get("image_path") or kwargs.get("input_path") or kwargs.get("image")
            if img:
                # 带输入图=图生图,固定 Agnes;传其他引擎明确报错,不静默换
                if engine_req and engine_req != "agnes":
                    return {"status":"error",
                            "error":f"图生图固定 Agnes:收到 engine={engine_req},已拒绝",
                            "engine":"agnes","engine_requested":engine_req}
                actual = "agnes"
            else:
                # 纯文生图:可选四引擎
                actual = engine_req or "agnes"
                if actual not in TEXT_ENGINES:
                    return {"status":"error",
                            "error":f"文生图 engine 须为 {'/'.join(TEXT_ENGINES)},收到 {actual}",
                            "engine_requested":actual}
            cfg = {"engine": actual, "auto_fallback": False}
            if kwargs.get("output_dir"):
                cfg["output_dir"] = kwargs["output_dir"]
            gen = ImageGenerator(cfg)
            r = (gen.generate_from_image(prompt, [img], strength=0.55,
                                         engine="agnes")
                 if img else gen.generate(prompt, engine=actual))
            if isinstance(r, dict):
                r.setdefault("engine", actual)
                r.setdefault("engine_requested", engine_req or actual)
            return r
        except Exception as e:
            return {"status":"error","error":f"云端执行失败: {e}"}
    try:
        mod = importlib.import_module(f"skills.{skill_name}.skill")
    except Exception as e:
        return {"status": "error", "error": f"skill {skill_name} 加载失败: {e}"}
    for _, cls in inspect.getmembers(mod, inspect.isclass):
        if cls.__module__ == mod.__name__ and hasattr(cls, "execute"):
            try:
                execute = cls().execute
                # 最小注入:output_dir 只传给收它的 execute(或 **kwargs),
                # 签名严格的本地 skill 不硬塞,避免 PWA 传参把它弄崩。
                params = inspect.signature(execute).parameters
                if not (any(p.kind == inspect.Parameter.VAR_KEYWORD
                            for p in params.values())
                        or "output_dir" in params):
                    kwargs.pop("output_dir", None)
                return execute(**kwargs)
            except Exception as e:
                return {"status": "error", "error": str(e)}
    return {"status": "error", "error": f"skill {skill_name} 无 execute 类"}
