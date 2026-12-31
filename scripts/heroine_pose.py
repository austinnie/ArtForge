#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主姿态锁定(云端版): 姿态参考图 + 脸部参考图 -> Agnes img2img。

第一张参考图锁姿态,第二张锁脸;默认只传1张脸部参考,避免克隆人物。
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
    "姿态不要改变;面部严格按照第二张参考图中的同一个女人,保留她的面部特征。"
    "两张参考图是同一个人,最终画面只能出现她一个人。"
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pose", default="", help="单张姿态参考图")
    ap.add_argument("--pose-dir", default="", help="姿态图目录,随机抽")
    ap.add_argument("--template", default="auto",
                    help="auto=模板库自动随机 / 分类名(泳衣/芭蕾/写真/全身) / 文件名关键词")
    ap.add_argument("--list", action="store_true", help="列出模板库后退出")
    ap.add_argument("--choose", action="store_true", help="交互选择模板编号")
    ap.add_argument("--count", type=int, default=4)
    ap.add_argument("--mode", default="life", choices=["life", "painting"])
    ap.add_argument("--category", default="")
    ap.add_argument("--strength", type=float, default=0.55)
    ap.add_argument("--face-refs", type=int, choices=[1, 2], default=1,
                    help="脸部参考图张数,默认1;2需显式指定")
    args = ap.parse_args()

    exts = (".png", ".jpg", ".jpeg", ".webp")
    tpl_base = ROOT / "assets" / "templates" / "style"
    all_tpl = sorted(p for p in tpl_base.rglob("*") if p.suffix.lower() in exts) \
        if tpl_base.exists() else []
    if args.list:
        for i, p in enumerate(all_tpl, 1):
            print(f"{i:3d}. {p.relative_to(tpl_base)}")
        print(f"共 {len(all_tpl)} 张模板")
        return
    poses = []
    if args.pose:
        poses = [Path(args.pose)]
    elif args.pose_dir:
        poses = sorted(p for p in Path(args.pose_dir).rglob("*")
                       if p.suffix.lower() in exts)
    elif args.choose and all_tpl:
        for i, p in enumerate(all_tpl, 1):
            print(f"{i:3d}. {p.relative_to(tpl_base)}")
        sel = input("输入编号(逗号分隔多个,回车=自动随机): ").strip()
        if sel:
            poses = [all_tpl[int(s) - 1] for s in sel.split(",")
                     if s.strip().isdigit() and 1 <= int(s) <= len(all_tpl)]
    if not poses:  # 自动随机:模板库 + poses
        poses = all_tpl
        if args.template and args.template != "auto":
            poses = [p for p in all_tpl if args.template in str(p)] or all_tpl
        pose_base = ROOT / "assets" / "poses"
        if args.template == "auto" and pose_base.exists():
            poses += sorted(p for p in pose_base.glob("*")
                            if p.suffix.lower() in exts)
    if not poses:
        print("模板库为空,请先放图到 assets\\templates\\style,或用 --pose 指定")
        return
    print(f"候选模板 {len(poses)} 张,自动随机抽取")

    import heroine_daily as hd
    import portrait_reference as pr
    from skills.image_generator.skill import ImageGenerator

    out = ROOT / "output" / "heroine_pose" / f"{date.today():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(out)})
    rng = random.Random()
    face_refs = pr.refs(count=args.face_refs)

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
