#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/novel_podcast.py — 小说/短剧朗读播客流水线

流程: 文本(小说章节) → 分句 → 本地 GPT-SoVITS 合成 → 拼接 → (可选 BGM 混音)
      → 输出 mp3/wav + 元数据 json,可再接 social_auto_upload 发布

前置: GPT-SoVITS-CPUFast api_v2 已启动(默认 http://127.0.0.1:9881)
      参考音频/参考文本在下方 CONFIG 里改,或用命令行参数覆盖。

用法:
  python scripts/novel_podcast.py --check
  python scripts/novel_podcast.py --input output/novels/山海遗事.txt --title "山海遗事 第1章"
  python scripts/novel_podcast.py --text "今天的天气真好。" --title 测试
  python scripts/novel_podcast.py --input novel.txt --bgm assets/bgm/01_peaceful.mp3 --bgm-vol 0.08
  python scripts/novel_podcast.py --input novel.txt --dry-run   # 只看分句,不合成
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import wave
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    import requests
except ImportError:
    print("❌ 需要 requests: pip install requests")
    raise SystemExit(1)

# ============================================================
# 配置(改成你本地的实际路径)
# ============================================================
CONFIG = {
    "api_url": "http://127.0.0.1:9881/tts",  # CPUFast 引擎
    # 参考音频:提取的女生声音片段(3~10 秒干净人声)
    "ref_audio": r"E:\SD_OpenVINO\GPT-SoVITS\female-voice-dataset\wavs\f_0063.wav",
    # 参考音频对应的文字(必须与音频内容一致)
    "ref_text": "是好像都用谷歌的,只有第五那种好像是自己去定制的",
    "ref_lang": "zh",
    "text_lang": "zh",
    "speed": 1.0,
    "temperature": 0.8,
    "top_p": 0.9,
    "top_k": 15,
    "pause_ms": 350,          # 句间停顿
    "max_chars": 120,         # 单次合成最大字数(太长易崩)
    "output_dir": "output/podcast",
}

SENT_SPLIT = re.compile(r"(?<=[。！？!?…])\s*|\n+")


def split_text(text: str, max_chars: int) -> list[str]:
    """分句;超长句再按逗号/分号切。"""
    text = re.sub(r"\s+", " ", text).strip()
    pieces: list[str] = []
    for sent in SENT_SPLIT.split(text):
        sent = sent.strip()
        if not sent:
            continue
        while len(sent) > max_chars:
            cut = max(sent.rfind(c, 0, max_chars) for c in "，,；;、")
            if cut < max_chars // 3:
                cut = max_chars
            pieces.append(sent[:cut + 1].strip())
            sent = sent[cut + 1:].strip()
        if sent:
            pieces.append(sent)
    return [p for p in pieces if re.search(r"[\w\u4e00-\u9fff]", p)]


def check_api(cfg: dict) -> bool:
    base = cfg["api_url"].rsplit("/tts", 1)[0]
    try:
        r = requests.get(base + "/docs", timeout=30)
        ok = r.status_code < 500
    except requests.RequestException as e:
        print(f"❌ GPT-SoVITS API 连不上 ({base}): {e}")
        print("   先启动 api_v2.py,再跑 --check")
        return False
    print(f"{'✅' if ok else '⚠️'} GPT-SoVITS API: {base} (HTTP {r.status_code})")
    ref = Path(cfg["ref_audio"])
    print(f"{'✅' if ref.exists() else '❌'} 参考音频: {ref}")
    if cfg["ref_text"].startswith("在这里填"):
        print("⚠️ ref_text 还是占位文字,改成参考音频实际说的那句话")
    print(f"{'✅' if shutil.which('ffmpeg') else '⚠️'} ffmpeg: {shutil.which('ffmpeg') or '未找到(BGM混音/mp3转换不可用,仍可出wav)'}")
    return ok and ref.exists()


def synth_one(cfg: dict, text: str, out_wav: Path) -> bool:
    payload = {
        "text": text,
        "text_lang": cfg["text_lang"],
        "ref_audio_path": cfg["ref_audio"],
        "prompt_text": cfg["ref_text"],
        "prompt_lang": cfg["ref_lang"],
        "speed_factor": cfg["speed"],
        "temperature": cfg["temperature"],
        "top_p": cfg["top_p"],
        "top_k": cfg["top_k"],
        "media_type": "wav",
        "streaming_mode": False,
    }
    try:
        r = requests.post(cfg["api_url"], json=payload, timeout=300)
    except requests.RequestException as e:
        print(f"  ❌ 合成请求失败: {e}")
        return False
    if r.status_code != 200 or len(r.content) < 1000:
        print(f"  ❌ 合成失败 HTTP {r.status_code}: {r.text[:200]}")
        return False
    out_wav.write_bytes(r.content)
    return True


def concat_wavs(wavs: list[Path], out: Path, pause_ms: int) -> float:
    """拼接 wav 并加句间停顿,返回总时长秒。"""
    with wave.open(str(wavs[0]), "rb") as w:
        params = w.getparams()
    silence = b"\x00" * int(params.framerate * pause_ms / 1000) * params.nchannels * params.sampwidth
    frames = 0
    with wave.open(str(out), "wb") as dst:
        dst.setparams(params)
        for i, p in enumerate(wavs):
            with wave.open(str(p), "rb") as src:
                data = src.readframes(src.getnframes())
                frames += src.getnframes()
            dst.writeframes(data)
            if i < len(wavs) - 1 and pause_ms:
                dst.writeframes(silence)
                frames += len(silence) // (params.nchannels * params.sampwidth)
    return frames / params.framerate


def mix_bgm(voice_wav: Path, bgm: Path, out_mp3: Path, vol: float) -> bool:
    if not shutil.which("ffmpeg"):
        print("⚠️ 无 ffmpeg,跳过 BGM 混音")
        return False
    cmd = [
        "ffmpeg", "-y", "-i", str(voice_wav), "-stream_loop", "-1", "-i", str(bgm),
        "-filter_complex",
        f"[1:a]volume={vol}[bg];[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2[a]",
        "-map", "[a]", "-codec:a", "libmp3lame", "-q:a", "2", str(out_mp3),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"❌ ffmpeg 混音失败: {r.stderr[-500:]}")
        return False
    return True


def to_mp3(wav_path: Path, mp3_path: Path) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-q:a", "2", str(mp3_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser(description="小说朗读播客流水线")
    ap.add_argument("--input", help="文本文件路径(txt/md)")
    ap.add_argument("--text", help="直接给一段文字")
    ap.add_argument("--title", default="", help="标题(默认取文件名/日期)")
    ap.add_argument("--bgm", default="", help="背景音乐 mp3 路径")
    ap.add_argument("--bgm-vol", type=float, default=0.08, help="BGM 音量 0~1(默认0.08)")
    ap.add_argument("--ref-audio", default="", help="覆盖参考音频路径")
    ap.add_argument("--ref-text", default="", help="覆盖参考文本")
    ap.add_argument("--speed", type=float, default=0, help="语速(默认配置值)")
    ap.add_argument("--check", action="store_true", help="只检查环境")
    ap.add_argument("--dry-run", action="store_true", help="只分句不合成")
    ap.add_argument("--keep-segments", action="store_true", help="保留分段 wav")
    args = ap.parse_args()

    cfg = dict(CONFIG)
    if args.ref_audio:
        cfg["ref_audio"] = args.ref_audio
    if args.ref_text:
        cfg["ref_text"] = args.ref_text
    if args.speed:
        cfg["speed"] = args.speed

    if args.check:
        return 0 if check_api(cfg) else 1

    if args.text:
        text, title = args.text, args.title or "朗读测试"
    elif args.input:
        src = Path(args.input)
        if not src.is_absolute():
            src = PROJECT_ROOT / src
        if not src.exists():
            print(f"❌ 输入文件不存在: {src}")
            return 1
        text = src.read_text(encoding="utf-8", errors="replace")
        title = args.title or src.stem
    else:
        ap.print_help()
        return 1

    # 去掉 markdown 标记,朗读更干净
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"[*_`>#\[\]()]", "", text)

    sentences = split_text(text, cfg["max_chars"])
    total_chars = sum(len(s) for s in sentences)
    print(f"📖 《{title}》 {total_chars} 字 → {len(sentences)} 段")
    if args.dry_run:
        for i, s in enumerate(sentences, 1):
            print(f"  {i:03d}. {s}")
        return 0

    if not check_api(cfg):
        return 1

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", title)[:40]
    out_dir = PROJECT_ROOT / cfg["output_dir"] / f"{ts}_{safe_title}"
    seg_dir = out_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)

    wavs: list[Path] = []
    failed: list[int] = []
    for i, sent in enumerate(sentences, 1):
        seg = seg_dir / f"{i:04d}.wav"
        if seg.exists() and seg.stat().st_size > 1000:
            print(f"  ⏭️ {i}/{len(sentences)} 已存在,跳过")
            wavs.append(seg)
            continue
        print(f"  🎙️ {i}/{len(sentences)} {sent[:30]}...")
        if synth_one(cfg, sent, seg):
            wavs.append(seg)
        else:
            failed.append(i)

    if not wavs:
        print("❌ 全部合成失败")
        return 1
    if failed:
        print(f"⚠️ 失败段: {failed}(重跑本命令会自动补,已成功的段不重做)")

    voice_wav = out_dir / f"{safe_title}_voice.wav"
    duration = concat_wavs(wavs, voice_wav, cfg["pause_ms"])
    print(f"✅ 拼接完成: {voice_wav} ({duration:.1f} 秒)")

    final = voice_wav
    mp3 = out_dir / f"{safe_title}.mp3"
    if args.bgm:
        bgm = Path(args.bgm)
        if not bgm.is_absolute():
            bgm = PROJECT_ROOT / bgm
        if bgm.exists() and mix_bgm(voice_wav, bgm, mp3, args.bgm_vol):
            final = mp3
            print(f"✅ BGM 混音: {mp3}")
    elif to_mp3(voice_wav, mp3):
        final = mp3
        print(f"✅ MP3: {mp3}")

    meta = {
        "title": title,
        "chars": total_chars,
        "segments": len(sentences),
        "failed_segments": failed,
        "duration_sec": round(duration, 1),
        "voice_wav": str(voice_wav),
        "final": str(final),
        "bgm": args.bgm or None,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    (out_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.keep_segments and not failed:
        shutil.rmtree(seg_dir, ignore_errors=True)

    print(f"\n🎧 成品: {final}")
    print("下一步: 配封面图后可用 social_auto_upload 发布,或手动上传播客平台")
    return 0


if __name__ == "__main__":
    sys.exit(main())
