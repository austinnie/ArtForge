#!/usr/bin/env python3
"""人物参考集中管理:所有流水线共用同一份脸部标准/提示词/音色配置。

用法(在 ArtForge 根目录):
    python scripts/portrait_reference.py --check
    python scripts/portrait_reference.py --prompt "咖啡馆" --outfit "酒红针织连衣裙"

其他脚本集成:
    from scripts.portrait_reference import refs, build_prompt, voice_config
    images = refs()                      # 默认只传1张最匹配参考图,避免模型生成克隆人物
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


SOLO_CONSTRAINT = (
    "exactly one person, solo portrait, only one woman in the frame, "
    "no clones, no twins, no duplicate person, no second person, "
    "no group photo, no collage, no split screen. "
    "画面中只能有一位女性，单人肖像，禁止克隆、双胞胎、重复人物、合影和拼图。"
)

# angle -> 最匹配的单张参考图。实测:一次传多张同一人物参考图,
# Agnes 会把它们理解成多人,生成2-3个克隆女主并排。
_ANGLE_REF = {
    "bench": "angle_bench_turn",
    "side": "angle_bench_turn",
    "turn": "angle_bench_turn",
    "office": "angle_office",
    "kimono": "face_kimono",
    "yoga": "face_yoga",
}


def refs(angle: str = "", count: int = 1) -> list[Path]:
    """参考图:默认只返回1张最匹配角度图;count=2需显式指定,最多2张。

    count=2 时第二张补 face_standard(与第一张相同时补 face_yoga)。
    """
    if count not in (1, 2):
        raise ValueError("女主参考图 count 只能是 1 或 2")
    cfg = load()
    primary = _ANGLE_REF.get((angle or "").strip().lower(), "face_standard")
    names = [primary]
    if count == 2:
        names.append("face_yoga" if primary == "face_standard" else "face_standard")
    return [ROOT / cfg["references"][n] for n in names]


def build_prompt(scene: str, outfit: str, view: str = "") -> str:
    cfg = load()
    view = view or cfg["default_view_zh"]
    return (f"{view}。{SOLO_CONSTRAINT}{cfg['identity_zh']}。{cfg['body_zh']}。"
            f"她穿{outfit}，{scene}。真实照片质感。{cfg['negative_zh']}。")


def voice_config() -> dict:
    return load()["voice"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="检查参考图是否齐全")
    ap.add_argument("--prompt", default="", help="场景,如 咖啡馆")
    ap.add_argument("--outfit", default="日常修身服装", help="服装")
    ap.add_argument("--angle", default="", help="bench=侧身转头角度")
    ap.add_argument("--refs", type=int, choices=[1, 2], default=1, help="参考图张数,默认1")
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
        print("参考图:", [str(p) for p in refs(args.angle, count=args.refs)])


if __name__ == "__main__":
    main()
