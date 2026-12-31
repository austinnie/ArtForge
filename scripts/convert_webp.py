#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""把目录里 webp(有无扩展名都行)批量转 png。
用法: python scripts/convert_webp.py output\characters\heroine\pose\20261227
"""
import sys
from pathlib import Path
from PIL import Image

folder = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
done = fail = 0
for f in sorted(folder.rglob('*')):
    if not f.is_file():
        continue
    try:
        img = Image.open(f)
        if img.format != "WEBP":
            continue
        out = f.with_suffix(".png")
        tmp = out.with_name(out.name + ".tmp.png")
        rgb = img.convert("RGB")
        img.close()
        rgb.save(tmp)
        tmp.replace(out)
        print(f"OK {f.name} -> {out.name}")
        done += 1
    except Exception as e:
        print(f"FAIL {f.name}: {e}")
        fail += 1
print(f"完成 {done} 张,失败 {fail} 张")
