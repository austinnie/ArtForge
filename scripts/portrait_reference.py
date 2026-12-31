#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人物参考集中管理: 女主默认,可切换人物包或 none。

用法(在 ArtForge 根目录):
    python scripts/portrait_reference.py --list-characters
    python scripts/portrait_reference.py --check
    python scripts/portrait_reference.py --prompt "咖啡馆" --outfit "酒红针织连衣裙"
    python scripts/portrait_reference.py --character linxiaoman --prompt "咖啡馆"
    python scripts/portrait_reference.py --character none --prompt "咖啡馆"

其他脚本集成:
    from scripts.portrait_reference import refs, build_prompt, voice_config
    images = refs()                              # 默认女主,只传1张
    images = refs(character="linxiaoman")        # 换人物
    images = refs(character="none")              # []
    prompt = build_prompt(scene="海边长椅", outfit="墨绿旗袍")
    voice = voice_config()                       # 女主音色(GPT-SoVITS)
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
CONFIG_PATH = ROOT / "assets" / "portrait" / "portrait.json"  # 旧 fallback
UNIFIED_CONFIG = ROOT / "assets" / "characters" / "heroine" / "profile.json"

from character_resolver import (  # noqa: E402
    SOLO_CONSTRAINT, available_characters, build_solo_prompt,
    format_character_list, resolve_character, select_refs,
)

__all__ = ["load", "refs", "build_prompt", "voice_config",
           "SOLO_CONSTRAINT", "available_characters", "format_character_list",
           "resolve_character"]


def load() -> dict:
    """女主配置: 统一目录 profile.json 优先,旧 portrait.json fallback。"""
    path = UNIFIED_CONFIG if UNIFIED_CONFIG.exists() else CONFIG_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def refs(angle: str = "", count: int = 1,
         character: str = "heroine", scene: str = "",
         outfit: str = "", pose: str = "") -> list[Path]:
    """参考图:默认只返回1张最匹配图;count=2需显式指定;none 返回 []。"""
    profile = resolve_character(character)
    return select_refs(profile, angle=angle, scene=scene, outfit=outfit,
                       pose=pose, count=count)


def build_prompt(scene: str, outfit: str = "", view: str = "",
                 character: str = "heroine", angle: str = "") -> str:
    """单人 prompt。character=none 时不写具体人物身份。

    兼容旧调用 build_prompt(scene, outfit, angle): 第三个位置参数若是
    bench/side/turn/office/kimono/yoga 之一,按 angle 处理而非 view。
    """
    if view in ("bench", "side", "turn", "office", "kimono", "yoga") and not angle:
        angle, view = view, ""
    profile = resolve_character(character)
    return build_solo_prompt(profile, scene=scene, outfit=outfit, view=view)


def voice_config() -> dict:
    return load()["voice"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--character", default="heroine",
                    help="人物: heroine(默认) / 人物包名 / none")
    ap.add_argument("--list-characters", action="store_true",
                    help="列出可用人物后退出")
    ap.add_argument("--check", action="store_true", help="检查参考图是否齐全")
    ap.add_argument("--prompt", default="", help="场景,如 咖啡馆")
    ap.add_argument("--outfit", default="", help="服装(默认用人物配置)")
    ap.add_argument("--angle", default="", help="bench=侧身转头角度")
    ap.add_argument("--refs", type=int, choices=[1, 2], default=1,
                    help="参考图张数,默认1")
    args = ap.parse_args()
    if args.list_characters:
        print(format_character_list())
        return
    try:
        profile = resolve_character(args.character)
    except ValueError as e:
        ap.error(str(e))
    if args.check:
        ok = True
        if profile.is_none:
            print("none: 不锁人物,0 张参考图")
        for path in profile.references:
            print(("✅" if path.exists() else "❌"), profile.name, path)
            ok = ok and path.exists()
        if profile.name == "heroine":
            print("音色:", voice_config()["gpt_weights"], "+",
                  voice_config()["sovits_weights"], "@", voice_config()["api"])
        raise SystemExit(0 if ok else 1)
    if args.prompt:
        print(build_prompt(args.prompt, args.outfit,
                           character=args.character, angle=args.angle))
        print("参考图:", [str(p) for p in refs(
            args.angle, count=args.refs, character=args.character,
            scene=args.prompt, outfit=args.outfit)])


if __name__ == "__main__":
    main()
