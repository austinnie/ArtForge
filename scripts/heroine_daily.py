#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主日常图生成: portrait 建模参考 + image_generator reference 模式。
用法: python scripts/heroine_daily.py [--count 4] [--strength 0.6] [--scene 场景] [--outfit 服装]
输出: output/heroine/<日期>/
"""
import argparse, sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SCENES = [
    ("办公室落地窗边站立看向镜头", "白衬衫配黑色高腰包臀裙"),
    ("咖啡馆窗边坐着喝咖啡看向镜头", "酒红针织连衣裙"),
    ("街道上回头看向镜头", "米色修身风衣配紧身牛仔裤"),
    ("海边长椅侧坐转头看向镜头", "日常休闲装"),
    ("花店里挑花看向镜头", "小碎花连衣裙"),
    ("茶室窗边侧坐", "墨绿旗袍"),
    ("瑜伽垫上做树式动作", "黑色无袖瑜伽上衣配黑色高腰瑜伽裤"),
]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=4)
    ap.add_argument("--strength", type=float, default=0.6)
    ap.add_argument("--scene", default="")
    ap.add_argument("--outfit", default="")
    args = ap.parse_args()

    from skills.image_generator.skill import ImageGenerator
    out = ROOT / "output" / "heroine" / f"{date.today():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(out)})

    picks = [(args.scene, args.outfit)] if args.scene else \
        [SCENES[(date.today().toordinal() + i) % len(SCENES)] for i in range(args.count)]
    for scene, outfit in picks:
        r = gen.generate_portrait(scene, outfit, strength=args.strength)
        print(scene, "->", r.get("result", {}).get("image_path") or r.get("error"))

if __name__ == "__main__":
    main()
