#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""整理模板库: assets/templates/{pose,style,face}/(一次性历史整理脚本)

- pose: assets/poses 全部54张
- style/face: 20261227 历史输出精选(旧 output/heroine* 目录,仅历史查找;
  新生成已统一到 output/characters/heroine/<mode>/<日期>/,不要再往旧目录找新图)
- face 参考图: assets/characters/heroine/references/(旧 assets/portrait 已移回收站)
用法: python scripts/organize_templates.py
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TPL = ROOT / "assets" / "templates"

def copy(src: Path, dst_dir: Path):
    if src.exists():
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst_dir / src.name)
        return 1
    print(f"缺失 {src}")
    return 0

n = {"pose": 0, "style": 0, "face": 0}
for f in (ROOT / "assets" / "poses").glob("*.png"):
    n["pose"] += copy(f, TPL / "pose")

pose_out = ROOT / "output" / "heroine_pose" / "20261227"
for f in pose_out.glob("media-generation*.png"):
    n["style"] += copy(f, TPL / "style")
for name in ["img2img_14_20261227_141055.png", "img2img_15_20261227_141112.png"]:
    n["style"] += copy(pose_out / name, TPL / "style")
paint = ROOT / "output" / "heroine_painting" / "20261227"
n["style"] += copy(paint / "img2img_03_20261227_134050.png", TPL / "style")

daily = ROOT / "output" / "heroine" / "20261227"
for pat in ["img2img_01_*", "img2img_02_*", "img2img_06_*", "img2img_31_*",
            "img2img_4[0-7]_*"]:
    for f in daily.glob(pat):
        n["face"] += copy(f, TPL / "face")
for f in (ROOT / "assets" / "characters" / "heroine" / "references").glob("*.png"):
    n["face"] += copy(f, TPL / "face")

print(f"模板库完成: pose={n['pose']} style={n['style']} face={n['face']} -> {TPL}")
