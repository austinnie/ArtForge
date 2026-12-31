#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""女主姿态锁定(云端版): 姿态参考图 + 脸部参考图 -> Agnes img2img。

第一张参考图锁姿态,第二张锁脸;默认只传1张脸部参考,避免克隆人物。
用法:
    python scripts/heroine_pose.py --pose output\characters\heroine\daily\20261227\img2img_01.png --count 4
    python scripts/heroine_pose.py --pose-dir assets\poses --count 6
    python scripts/heroine_pose.py --pose xxx.png --mode painting --count 4
输出: 所有人物(含 heroine)=output/characters/<name>/pose/<日期>/; none=output/generic/pose/<日期>/
"""
import argparse
import random
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from core.safety import SafetyBlockedError, format_safety_status, gate_prompt

POSE_INSTRUCTION = (
    "严格按照第一张参考图的人物姿态、身体朝向、手臂和腿部动作生成,"
    "姿态不要改变;面部严格按照第二张参考图中的同一个人,保留其面部特征。"
    "两张参考图是同一个人,最终画面只能出现一个人。"
)
POSE_INSTRUCTION_NONE = (
    "严格按照参考图的人物姿态、身体朝向、手臂和腿部动作生成,姿态不要改变;"
    "人物为通用成年人物,不锁定任何具体人物身份,最终画面只能出现一个人。"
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
    ap.add_argument("--character", default="heroine",
                    help="人物: heroine(默认女主) / 人物包名如 linxiaoman / none(只锁姿态)")
    ap.add_argument("--list-characters", action="store_true", help="列出可用人物后退出")
    ap.add_argument("--seed", type=int, default=0, help="0=每次随机(避开近期模板);指定数值可复现")
    ap.add_argument("--dry-run", action="store_true", help="只打印 prompt/参考图,不生图")
    args = ap.parse_args()

    from character_resolver import (format_character_list, resolve_character,
                                    select_refs, build_solo_prompt)
    if args.list_characters:
        print(format_character_list()); return
    try:
        profile = resolve_character(args.character)
    except ValueError as e:
        ap.error(str(e))
    print(f"[safety] {format_safety_status()} · "
          f"{getattr(profile, 'chain_label', profile.name)}")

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

    from character_resolver import output_dir
    out = output_dir(profile, "pose", root=ROOT)
    out.mkdir(parents=True, exist_ok=True)
    print(f"输出目录: {out}")
    gen = None if args.dry_run else ImageGenerator({"output_dir": str(out)})
    seed = args.seed or (time.time_ns() % 2_000_000_000)
    rng = random.Random(seed); print(f"seed={seed}")
    from scene_history import load_history, save_history
    history_path = out.parent / ".scene_history.json"
    history = load_history(history_path)
    # 姿态模板无放回抽取,且近期用过的排到最后
    shuffled = poses[:]; rng.shuffle(shuffled)
    fresh = [x for x in shuffled if f"pose|{x.name}" not in history]
    stale = [x for x in shuffled if f"pose|{x.name}" in history]
    pose_queue = fresh + stale
    used_cats, new_keys = set(), []
    face_refs = select_refs(profile, count=args.face_refs)

    if not args.dry_run:
        planned = [f"pose|{pose_queue[i % len(pose_queue)].name}" for i in range(args.count)]
        save_history(history_path, history + planned)
    for i in range(args.count):
        pose_img = pose_queue[i % len(pose_queue)]
        new_keys.append(f"pose|{pose_img.name}")
        if args.mode == "painting":
            import heroine_painting as hp
            cat, scene, outfit = hp.pick_painting(rng, avoid_schools=used_cats)
        else:
            cat, scene, outfit, _key = hd.pick_with_key(
                rng, args.category, avoid_cats=used_cats if not args.category else set())
        used_cats.add(cat)
        # 单人只传1张图:模板图里已有人,再加脸参考会被拼成两个人。
        # 女主模板本身就是女主,只传模板;其他人物只传1张脸参考,
        # 模板仅取姿态文字;none 只传姿态图;显式 --pose 非模板时保留双图。
        solo = ("exactly one person in the frame, solo portrait, "
                "no second person, no clone, no duplicate person. "
                "画面中只能有一个人。")
        if profile.is_none:
            instruction = POSE_INSTRUCTION_NONE
            all_refs = [str(pose_img)]
            prompt = solo + build_solo_prompt(
                profile, scene=f"{instruction}{scene}", outfit=outfit) + solo
        elif profile.name == "heroine" and pose_img in all_tpl:
            all_refs = [str(pose_img)]
            prompt = (solo + "参考图中的同一位女性,保持她的脸型五官与姿态构图,"
                      "换成新场景服装。" + build_solo_prompt(
                          profile, scene=scene, outfit=outfit) + solo)
        elif args.pose:
            instruction = POSE_INSTRUCTION
            all_refs = [str(pose_img)] + [str(x) for x in face_refs[:1]]
            prompt = solo + build_solo_prompt(
                profile, scene=f"{instruction}{scene}", outfit=outfit) + solo
        else:
            all_refs = [str(x) for x in face_refs[:1]]
            prompt = solo + build_solo_prompt(
                profile, scene=f"{pose_img.stem}姿态,{scene}",
                outfit=outfit) + solo
        # submit35 第3层: 真人锁脸链路过统一门(real_person=bool(getattr(profile, "real_person", True)),
        # ALLOW_ART_NUDE 永不接真人);拦截明确报错跳过该项,不静默
        try:
            prompt, _info = gate_prompt(prompt, real_person=bool(getattr(profile, "real_person", True)))
        except SafetyBlockedError as e:
            print(f"🚫 安全拦截,跳过该项 [{cat}]: {e} "
                  f"({format_safety_status()})")
            continue
        if _info["hit_count"]:
            print(f"[safety] [{cat}] 替换命中 {_info['hit_count']} 处: "
                  f"{_info['hits']}")
        if args.dry_run:
            print(f"[{cat}] character={profile.name} refs={all_refs}")
            print(f"prompt: {prompt}")
            continue
        r = gen.generate_from_image(prompt, all_refs, strength=args.strength)
        path = r.get("result", {}).get("image_path") or r.get("error")
        print(f"[{cat}] 姿态={pose_img.name} {outfit} -> {path}")


if __name__ == "__main__":
    main()
