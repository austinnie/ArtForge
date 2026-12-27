"""markflow.cli.commands 本地兼容层:按名加载 skills/<name>/skill.py 并执行。"""
import importlib
import inspect
from typing import Dict, Any


CLOUD_SKILLS = {"add_animal_ears":"加上猫耳朵","change_clothes":"换一套服装","change_background":"换背景","change_hair":"换发型","change_expression":"换表情","change_pose":"换姿态","style_transfer":"风格转换","real_to_anime":"转日系动漫风","anime_to_real":"转写实照片","add_glasses":"加上眼镜","change_makeup":"化精致妆容","change_lighting":"换光影氛围","day_night_transfer":"昼夜转换","season_transfer":"季节转换","weather_transfer":"天气转换","old_photo_restore":"老照片修复上色","photo_restorer":"照片修复","colorize_sketch":"素描上色","sketch_to_real":"素描转写实","expand_to_full_body":"扩展为全身","change_age":"年龄变化","change_furniture":"换家具布置","fantasy_character":"奇幻角色装扮","human_to_robot":"仿生机器人风","mecha_generator":"机甲风","add_tattoo":"加纹身图案","change_eye_color":"换瞳色","change_clothing_style":"换服装风格"}
def execute_skill(skill_name: str, **kwargs) -> Dict[str, Any]:
    import os
    if os.environ.get("SKILL_ENGINE","cloud") == "cloud" and skill_name in CLOUD_SKILLS:
        try:
            from skills.image_generator.skill import ImageGenerator
            prompt = kwargs.get("prompt") or CLOUD_SKILLS[skill_name]
            img = kwargs.get("image_path") or kwargs.get("input_path") or kwargs.get("image")
            gen = ImageGenerator()
            if img:
                return gen.generate_from_image(prompt, [img], strength=0.55)
            return gen.generate(prompt)
        except Exception as e:
            return {"status":"error","error":f"云端执行失败: {e}"}
    try:
        mod = importlib.import_module(f"skills.{skill_name}.skill")
    except Exception as e:
        return {"status": "error", "error": f"skill {skill_name} 加载失败: {e}"}
    for _, cls in inspect.getmembers(mod, inspect.isclass):
        if cls.__module__ == mod.__name__ and hasattr(cls, "execute"):
            try:
                return cls().execute(**kwargs)
            except Exception as e:
                return {"status": "error", "error": str(e)}
    return {"status": "error", "error": f"skill {skill_name} 无 execute 类"}
