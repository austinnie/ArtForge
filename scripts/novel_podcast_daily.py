#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/novel_podcast_daily.py — 小说连载 + 朗读播客 日更流水线

流程: novel_writer 写/续写最新章节 → 取新章节文本 → novel_podcast 朗读合成
      → 成品 mp3 在 output/podcast/;状态记在 output/podcast/state.json
      (记住小说文件和已朗读到第几章,每天跑只处理新章节,不重复)

前置: 无需手动启动。脚本会自检 Ollama(11434) 与 GPT-SoVITS-CPUFast api_v2(9881),
没起就无窗口自动拉起并等到就绪(无窗口=不会被鼠标点选 QuickEdit 暂停);
加 --no-ensure 可关掉自检,沿用手动启动的服务。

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
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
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

# GPT-SoVITS 整合包目录(可用环境变量 GPT_SOVITS_DIR 覆盖)
GPT_SOVITS_DIR = Path(os.environ.get(
    "GPT_SOVITS_DIR", r"E:\SD_OpenVINO\GPT-SoVITS-CPUFast"))
OLLAMA_URL = "http://127.0.0.1:11434/api/tags"
TTS_URL = "http://127.0.0.1:9881/docs"  # CPUFast 引擎


def _probe(url: str, timeout: float = 5) -> str:
    """返回 'ok' / 'down'(连不上,没启动) / 'busy'(连得上但不回,忙或被暂停)。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return "ok" if r.status == 200 else "busy"
    except urllib.error.URLError as e:
        return "busy" if isinstance(e.reason, TimeoutError) else "down"
    except (TimeoutError, ConnectionError, OSError):
        return "busy"


def _launch_detached(cmd: list[str], cwd: Path, log_name: str) -> bool:
    """无窗口后台启动:没有控制台窗口,就不会被鼠标点选(QuickEdit)暂停进程。"""
    log_dir = PROJECT_ROOT / "output" / "podcast"
    log_dir.mkdir(parents=True, exist_ok=True)
    try:
        log = open(log_dir / log_name, "ab")
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW
        subprocess.Popen(cmd, cwd=str(cwd), stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, creationflags=flags)
        return True
    except OSError as e:
        print(f"   ❌ 启动失败 {cmd[0]}: {e}")
        return False


def _wait_ready(name: str, url: str, wait_s: int, hint: str = "") -> bool:
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if _probe(url) == "ok":
            print(f"   ✅ {name} 就绪")
            return True
        time.sleep(5)
    print(f"   ❌ {name} 等了 {wait_s}s 还没就绪。{hint}")
    return False


def ensure_ollama() -> bool:
    st = _probe(OLLAMA_URL)
    if st == "ok":
        return True
    if st == "busy":
        # 进程在、只是忙(CPU 被占/模型加载中):等,不要再起第二个
        print("   ⏳ Ollama 在但响应慢,等它…")
        return _wait_ready("Ollama", OLLAMA_URL, 120)
    print("   🚀 Ollama 没启动,自动拉起 ollama serve…")
    if not _launch_detached(["ollama", "serve"], PROJECT_ROOT, "ollama.log"):
        return False
    return _wait_ready("Ollama", OLLAMA_URL, 60,
                       "确认 ollama 已装且在 PATH 里。")


def ensure_tts() -> bool:
    st = _probe(TTS_URL)
    if st == "ok":
        return True
    if st == "busy":
        # 连得上但不回:多半是手动窗口被点选暂停(QuickEdit)或 CPU 忙。
        # 端口已被占,不能再起第二个;耐心重试并提示解除暂停。
        print("   ⏳ api_v2 在但不响应(可能窗口被点选暂停,或 CPU 忙),等它…")
        return _wait_ready(
            "api_v2", TTS_URL, 120,
            "去 api_v2 窗口按 Esc 解除选中;或关掉那个窗口重跑,"
            "脚本会自动无窗口拉起。")
    py = GPT_SOVITS_DIR / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        print(f"   ❌ 找不到 {py},检查 GPT_SOVITS_DIR。")
        return False
    print("   🚀 api_v2 没启动,自动无窗口拉起(加载模型约 1-2 分钟)…")
    if not _launch_detached(
            [str(py), "api_v2.py", "-a", "127.0.0.1", "-p", "9881"],
            GPT_SOVITS_DIR, "api_v2.log"):
        return False
    return _wait_ready("api_v2", TTS_URL, 240,
                       "看 output/podcast/api_v2.log 末尾报错。")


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
    ap.add_argument("--no-ensure", action="store_true",
                    help="不自检/不自动拉起 Ollama 与 api_v2")
    args = ap.parse_args()

    state = {} if args.reset else load_state()
    if not args.no_write and not args.no_ensure and not ensure_ollama():
        return 1
    novel = load_existing(state) if args.no_write else step_write(args, state)
    if not novel:
        return 1
    save_state(state)
    if not args.no_ensure and not ensure_tts():
        print("⚠️ 朗读服务没就绪,章节已保存,下次重跑会重试朗读")
        return 1

    ok = step_podcast(novel, state, "" if args.no_bgm else args.bgm)
    state["last_run"] = datetime.now().isoformat(timespec="seconds")
    save_state(state)
    print("\n🎧 完成,成品在 output/podcast/" if ok else "\n⚠️ 有章节失败,看上面日志")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
