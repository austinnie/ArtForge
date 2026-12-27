"""markflow.cli.commands 本地兼容层:按名加载 skills/<name>/skill.py 并执行。"""
import importlib
import inspect
from typing import Dict, Any


def execute_skill(skill_name: str, **kwargs) -> Dict[str, Any]:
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
