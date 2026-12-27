#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ForgeWorkspace -> ArtForge 第一批 skill 迁移。
用法(在 ArtForge 根目录):
    python migrate_forge_skills.py            # dry-run,只报告
    python migrate_forge_skills.py --apply    # 实际复制+改 import
源: E:\\SD_OpenVINO\\ForgeWorkspace\\forgecore\\skills
"""
import argparse
import re
import shutil
from pathlib import Path

SRC = Path(r"E:\SD_OpenVINO\ForgeWorkspace")
DST = Path(__file__).resolve().parent
BATCH = [
    # 第二批:漫画套件
    "manga_generator", "manga_script_writer", "manga_bubble_adder",
    "manga_layout_editor", "manga_style_unifier", "manga_to_pdf",
    "manga_to_epub", "manga_audio_book",
    # 图像修复/风格
    "old_photo_restore", "photo_restorer", "style_transfer",
    "real_to_anime", "anime_to_real", "sketch_to_real", "colorize_sketch",
    "photo_realistic", "day_night_transfer", "season_transfer",
    "weather_transfer", "change_lighting", "change_makeup",
    "add_glasses", "remove_object", "replace_object",
    # 工具
    "meta_cleaner", "exif_injector", "md_converter", "doc_generator",
]
REWRITES = [
    (r"forgecore\.skills\.", "skills."),
    (r"forgecore/skills/", "skills/"),
]
SKIP = {"__pycache__", "output", "tests"}


def migrate_skill(name: str, apply: bool) -> int:
    src = SRC / "forgecore" / "skills" / name
    dst = DST / "skills" / name
    if not src.is_dir():
        print(f"  !! 源不存在: {src}")
        return 0
    if dst.exists():
        print(f"  !! 目标已存在,跳过: {dst}")
        return 0
    n = 0
    for p in sorted(src.rglob("*")):
        if not p.is_file() or any(part in SKIP for part in p.parts):
            continue
        rel = p.relative_to(src)
        print(f"  {name}/{rel.as_posix()}")
        n += 1
        if not apply:
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix == ".py":
            text = p.read_text(encoding="utf-8", errors="replace")
            for pat, rep in REWRITES:
                text = re.sub(pat, rep, text)
            out.write_text(text, encoding="utf-8")
        else:
            shutil.copy2(p, out)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    print("模式:", "实际迁移" if args.apply else "dry-run(加 --apply 执行)")
    total = 0
    for name in BATCH:
        print(f"[{name}]")
        total += migrate_skill(name, args.apply)
    # markflow.utils 被 sd_image_generator/controlnet_img2img 引用,一并带上
    print("[markflow/utils]")
    src = SRC / "markflow" / "utils"
    dst = DST / "markflow" / "utils"
    if src.is_dir() and not dst.exists():
        for p in sorted(src.glob("*.py")):
            print(f"  markflow/utils/{p.name}")
            total += 1
            if args.apply:
                dst.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst / p.name)
        if args.apply:
            (DST / "markflow" / "__init__.py").touch()
    print(f"共 {total} 个文件")
    print("注意: 这批依赖 torch/diffusers/opencv/ultralytics,无独显时走 CPU 会很慢;")


if __name__ == "__main__":
    main()
