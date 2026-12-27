#!/usr/bin/env python3
"""小说播客 -> 微信公众号草稿箱(音频+正文)。

用法:
    python scripts/podcast_publish_wechat.py --upload-only   # 只测音频上传
    python scripts/podcast_publish_wechat.py                 # 最新一期推草稿
    python scripts/podcast_publish_wechat.py --dir output/podcast/20261223_xxx --cover cover.jpg
    python scripts/podcast_publish_wechat.py --mark-done     # 本期已手动推过草稿,只记状态不重传
    python scripts/podcast_publish_wechat.py --force         # 忽略已发布记录,强制重传重推

说明: 微信 voice 永久素材官方限制 2MB/60s,长音频可能被拒;
脚本先把 mp3 压到 64kbps 单声道(<2MB)再上传,被拒时打印 errcode 原样。
草稿推送后需在公众号后台人工确认发布(与现有流水线一致)。

幂等: 上传/推草稿结果记回本期 meta.json 的 wechat 字段,重跑默认跳过
已完成步骤,不再往素材库堆重复音频、不再生成重复草稿。
封面在上传音频之前先定好,找不到直接报错,不产生半成品素材。
"""
import argparse
import html
import json
import re
import subprocess
import sys
from datetime import datetime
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


def pick_mp3(pdir: Path, meta: dict) -> Path:
    """成品 mp3:优先 meta.final,其次目录里非 _64k 压缩版的 mp3。"""
    final = meta.get("final")
    if final and Path(final).exists():
        return Path(final)
    cands = [p for p in pdir.glob("*.mp3") if not p.stem.endswith("_64k")]
    if not cands:
        sys.exit(f"❌ {pdir} 下没有成品 mp3(只有压缩版?)")
    return max(cands, key=lambda p: p.stat().st_mtime)


def pick_cover(pdir: Path, cover_arg: str) -> Path:
    """封面:--cover 指定 > 本期目录图片 > output/ 最新生图。找不到报错。"""
    if cover_arg:
        cover = Path(cover_arg)
        if not cover.exists():
            sys.exit(f"❌ --cover 指定的封面不存在: {cover_arg}")
        return cover
    for base in (pdir, ROOT / "output"):
        imgs = [p for ext in ("*.png", "*.jpg", "*.jpeg")
                for p in base.glob(ext)]
        if imgs:
            cover = max(imgs, key=lambda p: p.stat().st_mtime)
            print(f"  封面: {cover.name}")
            return cover
    sys.exit("❌ 找不到封面图,用 --cover 指定")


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


def save_meta(pdir: Path, meta: dict):
    (pdir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def chapter_text(pdir: Path, meta: dict) -> str:
    """正文:meta.text > output/podcast/_chapter_*.txt。

    小说合集要求每篇文字 >500 字,只留旁白往往不够;
    旁白与【场景】画面都保留,只去掉行首标签,拼成完整小说正文。
    """
    text = meta.get("text", "")
    if not text.strip():
        txts = sorted((ROOT / "output" / "podcast").glob("_chapter_*.txt"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        if txts:
            text = txts[0].read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        # 日更脚本朗读成功后会删 _chapter_*.txt,改从 state.json 的小说文件取本章
        state_path = ROOT / "output" / "podcast" / "state.json"
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            novel_file = state.get("novel_file", "")
            novel_path = Path(novel_file)
            if novel_file and not novel_path.is_absolute():
                novel_path = ROOT / novel_path
            if novel_file and novel_path.exists():
                full = novel_path.read_text(encoding="utf-8",
                                             errors="replace")
                m = re.search(r"第\s*(\d+)\s*章", meta.get("title", ""))
                if m:
                    idx = m.group(1)
                    parts = re.split(r"(?=^.*第\s*\d+\s*章.*$)", full,
                                     flags=re.M)
                    for part in parts:
                        if re.match(rf".*第\s*{idx}\s*章", part):
                            text = part
                            break
                if not text.strip():
                    text = full
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if re.fullmatch(r"【场景】|-{3,}", line):
            continue
        line = re.sub(r"^【场景】\s*画面[：:]\s*", "", line)
        line = re.sub(r"^画面[：:]\s*", "", line)
        line = re.sub(r"^旁白[：:]\s*", "", line)
        if line:
            lines.append(line)
    body = "\n".join(lines) if lines else text
    n = len(re.sub(r"\s", "", body))
    print(f"  正文 {n} 字" + ("(⚠️ 不足500字,小说合集可能不收)" if n <= 500 else ""))
    return body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="")
    ap.add_argument("--cover", default="")
    ap.add_argument("--upload-only", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="忽略已上传/已推草稿记录,强制重做")
    ap.add_argument("--mark-done", action="store_true",
                    help="本期已手动推过草稿,只记状态,以后重跑跳过")
    args = ap.parse_args()

    pdir = Path(args.dir) if args.dir else latest_podcast_dir()
    meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
    title = meta.get("title", pdir.name)
    mp3 = pick_mp3(pdir, meta)
    print(f"📻 {title}\n   {mp3.name} ({mp3.stat().st_size//1024}KB)")

    wechat = meta.setdefault("wechat", {})
    if args.mark_done:
        wechat["draft_done_at"] = datetime.now().isoformat(timespec="seconds")
        wechat["marked_done"] = True
        save_meta(pdir, meta)
        print("✅ 已标记本期草稿已推,以后重跑默认跳过(--force 可重做)")
        return

    if wechat.get("draft_done_at") and not args.force and not args.upload_only:
        print(f"⏭️ 本期草稿已于 {wechat['draft_done_at']} 推送,跳过(--force 重推)")
        return

    # 封面先定好再上传音频,免得封面缺失时素材库多一条孤儿音频
    cover = None if args.upload_only else pick_cover(pdir, args.cover)

    token = get_access_token()
    voice_id = wechat.get("voice_media_id")
    if voice_id and not args.force:
        print(f"⏭️ 音频已上传过,复用 media_id: {voice_id}")
    else:
        voice_id = upload_voice(token, compress_mp3(mp3))
        if not voice_id:
            sys.exit("❌ 音频上传被拒(看上面 errcode);长音频可能需后台手动上传或转视频号")
        print(f"✅ 音频 media_id: {voice_id}")
        wechat["voice_media_id"] = voice_id
        wechat["voice_uploaded_at"] = datetime.now().isoformat(timespec="seconds")
        save_meta(pdir, meta)
    if args.upload_only:
        return

    thumb_id = upload_thumb_image(token, str(cover))
    paras = "".join(f"<p>{html.escape(p)}</p>"
                    for p in chapter_text(pdir, meta).split("\n") if p.strip())
    # draft/add 不接受 mpvoice 标签(45166),音频已在素材库,后台编辑时插入
    content = f"<p>🎧 点击上方音频收听本章朗读</p>{paras}"
    media_id = push_draft(token, title, content, thumb_media_id=thumb_id)
    if media_id:
        wechat["draft_media_id"] = media_id
        wechat["draft_done_at"] = datetime.now().isoformat(timespec="seconds")
        wechat.pop("marked_done", None)
        save_meta(pdir, meta)
        print(f"   后台编辑草稿时在开头插入音频素材: {title}")
    print("✅ 草稿已推送,去公众号后台确认发布" if media_id
          else "❌ 草稿推送失败,看上面日志(音频已记录,重跑不会重复上传)")


if __name__ == "__main__":
    main()
