#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/novel_podcast_daily.py — 小说连载 + 朗读播客 日更流水线

流程: novel_writer 写/续写最新章节 → 取新章节文本 → novel_podcast 朗读合成
      → 成品 mp3 在 output/podcast/;状态记在 output/podcast/state.json
      (记住小说文件和已朗读到第几章,每天跑只处理新章节,不重复)

前置: Ollama 已启动(写小说) + GPT-SoVITS api_v2 已启动(朗读,9880)

用法:
  # 第一次:创建小说并朗读第1章
  python scripts/novel_podcast_daily.py --title "山海遗事" --genre "奇幻" ^
      --outline "少年在昆仑山下捡到一枚玉佩" --characters "主角:林越,配角:白狐"
  # 之后每天:续写1章并朗读(计划任务就跑这一句)
  python scripts/novel_podcast_daily.py
  # 只朗读已有小说文件,不写新章
  python scripts/novel_podcast_daily.py --no-write
  # 指定 BGM
  python scripts/novel_podcast_daily.py --bgm assets/bgm/01_peaceful.mp3
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    _env = PROJECT_ROOT / ".env"
    load_dotenv(_env if _env.exists() else None)
except ImportError:
    pass

STATE_PATH = PROJECT_ROOT / "output" / "podcast" / "state.json"


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                          encoding="utf-8")


def step_write(args, state: dict) -> dict | None:
    print("\n=== 步骤 1/2: 写/续写小说 ===")
    from skills.novel_writer.skill import NovelWriterOllama

    writer = NovelWriterOllama()
    kwargs = {
        "genre": args.genre or state.get("genre", "奇幻"),
        "title": args.title or state.get("title", "山海遗事"),
        "outline": args.outline or state.get("outline", ""),
        "characters": args.characters or state.get("characters", ""),
        "chapter_count": args.chapters,
        "words_per_chapter": args.words,
        "language": "zh",
    }
    prev = state.get("novel_file")
    if prev and Path(prev).exists():
        kwargs["continue_from"] = prev
        print(f"  续写自: {prev}")
    else:
        print(f"  新建小说: 《{kwargs['title']}》")

    r = writer.execute(**kwargs)
    if r.get("status") != "success":
        print(f"❌ 写作失败: {r.get('error')}")
        print("   检查 Ollama 是否启动: http://localhost:11434")
        return None

    novel = r["result"]
    print(f"✅ 共 {len(novel['chapters'])} 章,保存: {novel.get('saved_to')}")
    state.update({
        "title": kwargs["title"], "genre": kwargs["genre"],
        "outline": kwargs["outline"], "characters": kwargs["characters"],
        "novel_file": novel.get("saved_to"),
    })
    return novel


def load_existing(state: dict) -> dict | None:
    """--no-write:从状态里的小说文件解析章节。"""
    prev = state.get("novel_file")
    if not prev or not Path(prev).exists():
        print("❌ 状态里没有小说文件,先不带 --no-write 跑一次创建")
        return None
    from skills.novel_writer.skill import NovelWriterOllama
    writer = NovelWriterOllama()
    # 复用其解析逻辑;没有公开方法时退化为整文件一章
    parse = getattr(writer, "_parse_chapters_from_file", None)
    if parse:
        chapters = parse(prev)
    else:
        text = Path(prev).read_text(encoding="utf-8", errors="replace")
        chapters = [{"index": 1, "title": state.get("title", "小说"), "content": text}]
    return {"title": state.get("title", "小说"), "chapters": chapters,
            "saved_to": prev}


def step_podcast(novel: dict, state: dict, bgm: str) -> bool:
    print("\n=== 步骤 2/2: 朗读新章节 ===")
    done_upto = state.get("podcast_done_upto", 0)
    chapters = novel["chapters"]
    new = [c for c in chapters if c.get("index", 0) > done_upto]
    if not new:
        # index 不可靠时:按总数判断
        if len(chapters) > done_upto:
            new = chapters[done_upto:]
        else:
            print("  没有新章节,跳过朗读")
            return True

    ok_all = True
    for ch in new:
        idx = ch.get("index", done_upto + 1)
        title = f"{novel['title']} 第{idx}章 {ch.get('title', '')}".strip()
        text = f"{title}。\n{ch['content']}"
        tmp = PROJECT_ROOT / "output" / "podcast" / f"_chapter_{idx}.txt"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")

        cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "novel_podcast.py"),
               "--input", str(tmp), "--title", title]
        if bgm:
            cmd += ["--bgm", bgm]
        print(f"  🎙️ {title} ({len(ch['content'])} 字)")
        r = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
        if r.returncode == 0:
            state["podcast_done_upto"] = idx
            save_state(state)
            tmp.unlink(missing_ok=True)
        else:
            print(f"  ❌ 第{idx}章朗读失败,下次重跑会重试这一章")
            ok_all = False
            break
    return ok_all


def main() -> int:
    ap = argparse.ArgumentParser(description="小说连载+朗读播客日更")
    ap.add_argument("--title", default="")
    ap.add_argument("--genre", default="")
    ap.add_argument("--outline", default="")
    ap.add_argument("--characters", default="")
    ap.add_argument("--chapters", type=int, default=1, help="每次续写章数(默认1)")
    ap.add_argument("--words", type=int, default=800, help="每章字数(默认800)")
    ap.add_argument("--bgm", default="assets/bgm/01_peaceful.mp3")
    ap.add_argument("--no-bgm", action="store_true")
    ap.add_argument("--no-write", action="store_true", help="不写新章,只朗读已有")
    ap.add_argument("--reset", action="store_true", help="清空状态,重新开始")
    args = ap.parse_args()

    state = {} if args.reset else load_state()
    novel = load_existing(state) if args.no_write else step_write(args, state)
    if not novel:
        return 1
    save_state(state)

    ok = step_podcast(novel, state, "" if args.no_bgm else args.bgm)
    state["last_run"] = datetime.now().isoformat(timespec="seconds")
    save_state(state)
    print("\n🎧 完成,成品在 output/podcast/" if ok else "\n⚠️ 有章节失败,看上面日志")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
