#!/usr/bin/env python3
"""ArtForge output 归档:把超过 N 天的旧产物移走(不删除),保留目录结构。

用法(ArtForge 根目录):
    python scripts/cleanup_output.py              # 只统计,不动文件
    python scripts/cleanup_output.py --days 60    # 统计 60 天前的
    python scripts/cleanup_output.py --days 60 --apply   # 真正移动

默认归档到 E:\\ArtForge_archive\\output_<日期>\\,移动后 output 只留近期。
output/podcast 整体保留(state.json/章节状态不能动);
任意层级的 story_state.json(漫画续写状态)一律排除,不归档。
"""
import argparse
import shutil
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output"
KEEP_DIRS = {"podcast"}  # 状态文件所在,整体保留


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60, help="归档多少天前的文件(默认60)")
    ap.add_argument("--dest", default="", help="归档目标目录(默认 E:\\ArtForge_archive\\output_日期)")
    ap.add_argument("--apply", action="store_true", help="真正移动;不加只统计")
    args = ap.parse_args()

    dest = Path(args.dest) if args.dest else Path(
        "E:/ArtForge_archive") / f"output_{datetime.now():%Y%m%d}"
    cutoff = time.time() - args.days * 86400

    stats = defaultdict(lambda: [0, 0])  # 子目录 -> [文件数, 字节]
    move_list = []
    for f in OUTPUT.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(OUTPUT)
        if rel.parts[0] in KEEP_DIRS:
            continue
        # output 根目录的 json 是发布去重/历史状态,不能移走
        if len(rel.parts) == 1 and rel.suffix.lower() == ".json":
            continue
        # 漫画续写状态:新旧位置都不归档,归档了下一话会从头开始
        if f.name == "story_state.json":
            continue
        if f.stat().st_mtime < cutoff:
            label = rel.parts[0] if len(rel.parts) > 1 else "(output根目录散文件)"
            stats[label][0] += 1
            stats[label][1] += f.stat().st_size
            # output 根目录散文件统一收进 _loose,不再散在归档根目录
            target = dest / rel if len(rel.parts) > 1 else dest / "_loose" / rel
            move_list.append((f, target))

    total_mb = sum(v[1] for v in stats.values()) / 1e6
    print(f"output 中 {args.days} 天前的文件: {len(move_list)} 个, 共 {total_mb:.0f} MB")
    for name, (n, size) in sorted(stats.items(), key=lambda x: -x[1][1]):
        print(f"  {name}: {n} 个, {size/1e6:.0f} MB")
    print(f"归档目标: {dest}")

    if not args.apply:
        print("\n只统计未移动。确认后加 --apply 执行。")
        return
    for src, dst in move_list:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
    # 清理空目录
    for d in sorted(OUTPUT.rglob("*"), reverse=True):
        if d.is_dir() and d.name not in KEEP_DIRS and not any(d.iterdir()):
            d.rmdir()
    print(f"✅ 已归档 {len(move_list)} 个文件到 {dest}")


if __name__ == "__main__":
    main()
