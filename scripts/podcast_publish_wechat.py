#!/usr/bin/env python3
"""小说播客 -> 微信公众号草稿箱(音频+正文)。

用法:
    python scripts/podcast_publish_wechat.py --upload-only   # 只测音频上传
    python scripts/podcast_publish_wechat.py                 # 最新一期推草稿
    python scripts/podcast_publish_wechat.py --dir output/podcast/20261223_xxx --cover cover.jpg

说明: 微信 voice 永久素材官方限制 2MB/60s,长音频可能被拒;
脚本先把 mp3 压到 64kbps 单声道(<2MB)再上传,被拒时打印 errcode 原样。
草稿推送后需在公众号后台人工确认发布(与现有流水线一致)。
"""
import argparse
import html
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
from skills.wechat_formatter.publisher.wechat_publish import (  # noqa: E402
    get_access_token, push_draft, upload_thumb_image,
)


def latest_podcast_dir() -> Path:
    base = ROOT / "output" / "podcast"
    dirs = [d for d in base.iterdir() if d.is_dir() and list(d.glob("*.mp3"))]
    if not dirs:
        sys.exit(f"❌ {base} 下没有播客目录")
    return max(dirs, key=lambda d: d.stat().st_mtime)


def compress_mp3(src: Path) -> Path:
    if src.stat().st_size <= 1_900_000:
        return src
    dst = src.with_name(src.stem + "_64k.mp3")
    subprocess.run(["ffmpeg", "-y", "-i", str(src), "-ac", "1", "-b:a", "64k",
                    str(dst)], check=True, capture_output=True)
    print(f"  压缩: {src.stat().st_size//1024}KB -> {dst.stat().st_size//1024}KB")
    return dst


def upload_voice(token: str, mp3: Path):
    url = ("https://api.weixin.qq.com/cgi-bin/material/add_material"
           f"?access_token={token}&type=voice")
    with open(mp3, "rb") as f:
        resp = requests.post(url, files={"media": (mp3.name, f, "audio/mpeg")},
                             timeout=120)
    data = resp.json()
    print("  上传返回:", json.dumps(data, ensure_ascii=False)[:300])
    return data.get("media_id")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="")
    ap.add_argument("--cover", default="")
    ap.add_argument("--upload-only", action="store_true")
    args = ap.parse_args()

    pdir = Path(args.dir) if args.dir else latest_podcast_dir()
    meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
    title = meta.get("title", pdir.name)
    mp3 = next(pdir.glob("*.mp3"))
    print(f"📻 {title}\n   {mp3.name} ({mp3.stat().st_size//1024}KB)")

    token = get_access_token()
    voice_id = upload_voice(token, compress_mp3(mp3))
    if not voice_id:
        sys.exit("❌ 音频上传被拒(看上面 errcode);长音频可能需后台手动上传或转视频号")
    print(f"✅ 音频 media_id: {voice_id}")
    if args.upload_only:
        return

    cover = Path(args.cover) if args.cover else next(
        iter(sorted(pdir.glob("*.jpg")) + sorted(pdir.glob("*.png"))), None)
    if not cover or not cover.exists():
        imgs = sorted((ROOT / "output").glob("*.png"),
                      key=lambda f: f.stat().st_mtime, reverse=True)
        if not imgs:
            sys.exit("❌ output/ 下没有封面图,用 --cover 指定")
        cover = imgs[0]
        print(f"  封面: {cover.name}")
    thumb_id = upload_thumb_image(token, str(cover))

    text = meta.get("text", "")
    paras = "".join(f"<p>{html.escape(p)}</p>"
                    for p in text.split("\n") if p.strip())
    # draft/add 不接受 mpvoice 标签(45166),音频已在素材库,后台编辑时插入
    content = f"<p>🎧 点击上方音频收听本章朗读</p>{paras}"
    media_id = push_draft(token, title, content, thumb_media_id=thumb_id)
    if media_id:
        print(f"   后台编辑草稿时在开头插入音频素材: {title}")
    print("✅ 草稿已推送,去公众号后台确认发布" if media_id
          else "❌ 草稿推送失败,看上面日志")


if __name__ == "__main__":
    main()
