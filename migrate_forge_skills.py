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
    "add_animal_ears",
    "add_background_objects",
    "add_tattoo",
    "change_age",
    "change_body_type",
    "change_clothing_style",
    "change_eye_color",
    "change_face",
    "change_furniture",
    "change_gender",
    "change_nationality",
    "change_perspective",
    "change_skin_tone",
    "chattoimage",
    "code_analyzer",
    "code_gen_from_md",
    "code_relations_presents",
    "code_reviewer",
    "doc_learner",
    "fantasy_character",
    "fix_human_anatomy",
    "human_to_robot",
    "image_curator",
    "imagerecognizer",
    "language_learner",
    "mecha_generator",
    "mosaic_reducer",
    "music_generator",
    "music_player",
    "news_aggregator",
    "radio_player",
    "search_engine",
    "signatureextractor",
    "social_auto_upload",
    "stock_analyzer",
    "tech_hot_article",
    "video_generator",
    "video_player",
    "video_sniffer",
    "voice_assistant",
    "wechat_formatter",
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
