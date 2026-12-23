#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gather_code.py — ArtForge 定制代码收集器
用法:
    python gather_code.py                 # 默认收集流水线相关代码
    python gather_code.py --all           # 收集全部代码(仍排除敏感/产物)
    python gather_code.py --only gui,scripts,services
    python gather_code.py --list          # 只列文件清单,不写内容
    python gather_code.py --max-kb 512    # 单文件上限(KB)

输出: project_code_dump.txt (UTF-8)
安全: .env / conf.py / cookies / token / 密钥类文件一律排除;
      正文里疑似密钥的赋值行自动打码。
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "project_code_dump.txt"

# 默认收集:流水线相关(入口/引擎/核心/技能/GUI/脚本/服务/层/配置/预设索引)
DEFAULT_DIRS = [
    "api_engines", "core", "skills", "gui", "scripts",
    "services", "layers", "config", "pwa",
]
ROOT_FILES = [
    "main.py", "compose_artwork.py", "test_pipeline.py",
    "run_gui_Gradio.py", "run_gui_Tkinter.py",
    "README.md", "PROGRESS.md", "usage.md", "requirements.txt",
    ".env.example", ".gitignore",
]

# 永远排除的目录(产物/素材/缓存/登录态)
EXCLUDE_DIRS = {
    "__pycache__", ".git", "build", "dist", "output", "outputs",
    "assets", "logs", "data", "cookies", "node_modules", ".venv", "venv",
    "qq_export_data", "images", "videos", "music", "audio",
}
# presets 文件太多:默认只收 __init__ 和目录清单;--all 时全收
PRESET_DIR = "presets"

INCLUDE_SUFFIXES = {".py", ".md", ".json", ".txt", ".html", ".js", ".bat", ".ps1", ".yaml", ".yml", ".toml"}
EXCLUDE_SUFFIXES = {".pyc", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".mp4",
                    ".wav", ".exe", ".dll", ".zip", ".7z", ".pdf", ".docx", ".xlsx",
                    ".safetensors", ".ckpt", ".bin", ".pth", ".ttf", ".otf", ".sf2"}

# 敏感文件名(精确/子串)
SECRET_NAMES = {".env", ".env.local", "conf.py", ".user_config.json", ".wechat_state.json"}
SECRET_SUBSTRINGS = ("cookie", "token", "secret", "credential", "passwd", "password", "auth_state")

# 正文打码:KEY = "xxxx" / "api_key": "xxxx" 等
SECRET_LINE = re.compile(
    r'(?i)((?:api[_-]?key|secret|token|password|passwd|cookie|authorization)\s*["\']?\s*[:=]\s*["\'])([^"\']{8,})(["\'])'
)


def is_secret(path: Path) -> bool:
    name = path.name.lower()
    if name in SECRET_NAMES:
        return True
    if name.endswith(".example") or name.endswith(".sample"):
        return False
    return any(s in name for s in SECRET_SUBSTRINGS)


def collect(dirs: list[str], include_all: bool, max_kb: int) -> tuple[list[Path], dict]:
    files: list[Path] = []
    stats = {"secret": 0, "suffix": 0, "big": 0, "binary": 0}

    def consider(p: Path):
        if p.suffix.lower() in EXCLUDE_SUFFIXES or p.suffix.lower() not in INCLUDE_SUFFIXES:
            stats["suffix"] += 1
            return
        if is_secret(p):
            stats["secret"] += 1
            print(f"  🔒 排除敏感: {p.relative_to(ROOT)}")
            return
        if p.stat().st_size > max_kb * 1024:
            stats["big"] += 1
            return
        files.append(p)

    for name in ROOT_FILES:
        p = ROOT / name
        if p.is_file():
            consider(p)

    for d in dirs:
        base = ROOT / d
        if not base.is_dir():
            print(f"  ⚠️ 目录不存在,跳过: {d}")
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(ROOT).parts
            if any(part in EXCLUDE_DIRS for part in rel_parts[:-1]):
                continue
            consider(p)

    # presets:默认只收索引;--all 全收
    preset_base = ROOT / PRESET_DIR
    if preset_base.is_dir():
        if include_all:
            for p in sorted(preset_base.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    consider(p)
        else:
            for p in sorted(preset_base.rglob("__init__.py")):
                consider(p)

    # 去重保序
    seen, uniq = set(), []
    for p in files:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq, stats


def read_masked(p: Path) -> str | None:
    try:
        text = p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        try:
            text = p.read_text(encoding="gbk")
        except (UnicodeDecodeError, OSError):
            return None
    return SECRET_LINE.sub(r"\1***MASKED***\3", text)


def main() -> int:
    ap = argparse.ArgumentParser(description="ArtForge 定制代码收集")
    ap.add_argument("--all", action="store_true", help="收集全部代码(含 presets 全量)")
    ap.add_argument("--only", default="", help="只收集这些目录,逗号分隔,如 gui,scripts")
    ap.add_argument("--list", action="store_true", help="只列清单")
    ap.add_argument("--max-kb", type=int, default=512, help="单文件上限 KB(默认512)")
    ap.add_argument("--out", default=str(OUT), help="输出文件")
    args = ap.parse_args()

    if args.only:
        dirs = [d.strip() for d in args.only.split(",") if d.strip()]
    elif args.all:
        dirs = [p.name for p in ROOT.iterdir()
                if p.is_dir() and p.name not in EXCLUDE_DIRS and p.name != PRESET_DIR]
    else:
        dirs = DEFAULT_DIRS

    print(f"📂 扫描目录: {ROOT}")
    print(f"   收集: {', '.join(dirs)}" + (" + presets全量" if args.all else " + presets索引"))
    files, stats = collect(dirs, args.all, args.max_kb)

    if args.list:
        for p in files:
            print(f"  {p.relative_to(ROOT)}  ({p.stat().st_size // 1024} KB)")
        print(f"共 {len(files)} 个文件")
        return 0

    out = Path(args.out)
    written = 0
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write(f"项目代码汇总 (扫描于 {ROOT})\n")
        f.write(f"生成时间: {datetime.now():%Y-%m-%d %H:%M:%S}\n")
        f.write(f"包含文件数: {len(files)}\n")
        f.write("=" * 80 + "\n\n")
        # 先写文件清单,方便对方定位
        f.write("=== 文件清单 ===\n")
        for p in files:
            f.write(f"{p.relative_to(ROOT).as_posix()}\n")
        f.write("\n" + "-" * 40 + "\n\n")
        for p in files:
            text = read_masked(p)
            if text is None:
                stats["binary"] += 1
                continue
            rel = p.relative_to(ROOT).as_posix()
            f.write(f"=== 文件: {rel} ===\n")
            f.write(text)
            if not text.endswith("\n"):
                f.write("\n")
            f.write("\n" + "-" * 40 + "\n\n")
            written += 1

    size_kb = out.stat().st_size // 1024
    print(f"✅ 完成: {out.name}  ({size_kb} KB, {written} 个文件)")
    print(f"   跳过: 敏感 {stats['secret']} · 后缀 {stats['suffix']} · "
          f"超限 {stats['big']} · 二进制 {stats['binary']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
