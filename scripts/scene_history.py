# -*- coding: utf-8 -*-
"""场景历史去重: 记录近期已用组合,避免每天/同日重复抽到同一场景。

历史文件放在各 mode 输出目录下 .scene_history.json,只保留最近 N 条。
读写失败不阻断生成,但打印警告(不静默)。
"""
import json
from pathlib import Path

MAX_KEEP = 120


def load_history(path) -> list:
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception as e:
        print(f"场景历史读取失败({p}): {e},本次按无历史处理")
        return []


def save_history(path, keys) -> None:
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        merged = list(dict.fromkeys([str(k) for k in keys]))[-MAX_KEEP:]
        p.write_text(json.dumps(merged, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    except Exception as e:
        print(f"场景历史保存失败({p}): {e}")


def recent_categories(keys, n=3) -> set:
    """从 daily 历史 key(cat|scene|outfit)取最近 n 个类别。"""
    cats = []
    for k in reversed(keys):
        cat = k.split("|", 1)[0]
        if cat and cat not in cats:
            cats.append(cat)
        if len(cats) >= n:
            break
    return set(cats)
