#!/usr/bin/env python3
"""修复 Skills 页 JS 语法错误导致空白。"""
from pathlib import Path
p = Path("pwa/static/index.html")
b = p.read_text(encoding="utf-8")
b = b.replace("}},2000);},2000);}", "}},2000);}")
p.write_text(b, encoding="utf-8")
print("已修复")
