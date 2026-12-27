#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主姿态锁定(云端版): 姿态参考图 + 脸部参考图 -> Agnes img2img。

第一张参考图锁姿态,后面几张锁脸,提示词明确分工。
用法:
    python scripts/heroine_pose.py --pose output\heroine\20261227\img2img_01.png --count 4
    python scripts/heroine_pose.py --pose-dir assets\poses --count 6
    python scripts/heroine_pose.py --pose xxx.png --mode painting --count 4
输出: output/heroine_pose/<日期>/
"""
import argparse
import random
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

POSE_INSTRUCTION = (
    "严格按照第一张参考图的人物姿态、身体朝向、手臂和腿部动作生成,"
    "姿态不要改变;面部严格按照后面几张参考图中的同一个女人,保留她的面部特征。"
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pose", default="", help="单张姿态参考图")
    ap.add_argument("--pose-dir", default="", help="姿态图目录,随机抽")
    ap.add_argument("--count", type=int, default=4)
    ap.add_argument("--mode", default="life", choices=["life", "painting"])
    ap.add_argument("--category", default="")
    ap.add_argument("--strength", type=float, default=0.55)
    args = ap.parse_args()

    poses = []
    if args.pose:
        poses = [Path(args.pose)]
    elif args.pose_dir:
        poses = sorted(p for p in Path(args.pose_dir).glob("*")
                       if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
    if not poses:
        print("请用 --pose 指定姿态图,或 --pose-dir 指定姿态图目录")
        return

    import heroine_daily as hd
    import portrait_reference as pr
    from skills.image_generator.skill import ImageGenerator

    out = ROOT / "output" / "heroine_pose" / f"{date.today():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(out)})
    rng = random.Random()
    face_refs = pr.refs()

    for i in range(args.count):
        pose_img = rng.choice(poses)
        if args.mode == "painting":
            import heroine_painting as hp
            cat, scene, outfit = hp.pick_painting(rng)
        else:
            cat, scene, outfit = hd.pick(rng, args.category)
        prompt = pr.build_prompt(f"{POSE_INSTRUCTION}{scene}", outfit)
        r = gen.generate_from_image(prompt, [str(pose_img)] + face_refs,
                                    strength=args.strength)
        path = r.get("result", {}).get("image_path") or r.get("error")
        print(f"[{cat}] 姿态={pose_img.name} {outfit} -> {path}")


if __name__ == "__main__":
    main()
