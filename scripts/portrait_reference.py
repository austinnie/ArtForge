#!/usr/bin/env python3
"""人物参考集中管理:所有流水线共用同一份脸部标准/提示词/音色配置。

用法(在 ArtForge 根目录):
    python scripts/portrait_reference.py --check
    python scripts/portrait_reference.py --prompt "咖啡馆" --outfit "酒红针织连衣裙"

其他脚本集成:
    from scripts.portrait_reference import refs, build_prompt, voice_config
    images = refs()                      # 参考图路径列表(传给生图引擎)
    prompt = build_prompt(scene="海边长椅", outfit="墨绿旗袍")
    voice = voice_config()               # GPT-SoVITS 权重/参考音频/API
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "assets" / "portrait" / "portrait.json"


def load() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def refs(angle: str = "") -> list[Path]:
    """参考图:脸部标准+瑜伽脸型必带;angle='bench' 时加侧身转头角度图。"""
    cfg = load()
    names = ["face_standard", "face_yoga"]
    if angle == "bench":
        names.append("angle_bench_turn")
    return [ROOT / cfg["references"][n] for n in names]


def build_prompt(scene: str, outfit: str, view: str = "") -> str:
    cfg = load()
    view = view or cfg["default_view_zh"]
    return (f"{view}。{cfg['identity_zh']}。{cfg['body_zh']}。"
            f"她穿{outfit}，在{scene}。真实照片质感。{cfg['negative_zh']}。")


def voice_config() -> dict:
    return load()["voice"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="检查参考图是否齐全")
    ap.add_argument("--prompt", default="", help="场景,如 咖啡馆")
    ap.add_argument("--outfit", default="日常修身服装", help="服装")
    ap.add_argument("--angle", default="", help="bench=侧身转头角度")
    args = ap.parse_args()
    if args.check:
        cfg = load()
        ok = True
        for name, rel in cfg["references"].items():
            p = ROOT / rel
            print(("✅" if p.exists() else "❌"), name, p)
            ok = ok and p.exists()
        print("音色:", voice_config()["gpt_weights"], "+",
              voice_config()["sovits_weights"], "@", voice_config()["api"])
        raise SystemExit(0 if ok else 1)
    if args.prompt:
        print(build_prompt(args.prompt, args.outfit))
        print("参考图:", [str(p) for p in refs(args.angle)])


if __name__ == "__main__":
    main()
