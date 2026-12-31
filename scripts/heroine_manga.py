#!/usr/bin/env python3
"""漫画自动流水线: manga_script_writer 写故事 -> 云端出图(女主+男主锁脸,漫画风)
-> manga_bubble_adder 气泡 -> manga_layout_editor 排版。每天 4 page,不生成 PDF。
用法: python scripts/heroine_manga.py --auto --pages 4 --character2 assets/portrait_male/view_back.png
"""
import argparse, json, random, shutil, sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))

STYLE = "日系漫画插画,赛璐璐上色,粗黑描边,平涂色块,非写实,非照片,漫画分镜,夸张表情"
THEMES = ["海边日常", "樱花之约", "雨后街道", "汉服园林", "夜市美食",
          "图书馆", "雪山滑雪", "古镇夜游", "山顶日出", "咖啡馆",
          "水族馆", "植物园", "老街市集", "河边骑行", "美术馆", "温泉小镇"]


def load_state(state_f):
    if state_f.exists():
        try:
            data = json.loads(state_f.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"story_state 读取失败({e}),按新故事处理")
    return {}


def choose_theme(prev, requested="", rng=None):
    if requested:
        return requested
    blocked = {prev.get("theme"), prev.get("last_scene")}
    pool = [t for t in THEMES if t not in blocked] or THEMES
    return (rng or random).choice(pool)


def fallback_panels(theme, prev, pages):
    """编剧失败时的完整一话:4 个不同地点/动作/镜头/服装/时间/对白。"""
    previous = prev.get("summary") or prev.get("previous") or prev.get("last_scene") or ""
    opening = f"承接上一话的{previous}，两人来到{theme}" if previous else f"两人相约来到{theme}"
    beats = [
        dict(scene=f"{opening}入口，女主指着远处的标志回头招呼男主",
             background=f"{theme}入口与远景", action="女主回头招手，男主快步跟上",
             camera="远景建立镜头", outfit="浅色针织衫配长裙", time="清晨金光",
             dialogue="快看，今天从这里开始！"),
        dict(scene=f"{theme}深处的小路，男主递给女主一杯热饮，两人边走边聊",
             background=f"{theme}小路与树影", action="男主递热饮，女主双手接过",
             camera="中景侧面跟拍", outfit="风衣配围巾", time="上午柔光",
             dialogue="你居然还记得我喜欢这个。"),
        dict(scene=f"{theme}最热闹的角落，两人一起完成一个小挑战后相视大笑",
             background=f"{theme}人群与摊位/展品", action="两人合力完成小挑战，击掌大笑",
             camera="近景双人互动", outfit="衬衫裙配薄外套", time="午后明亮阳光",
             dialogue="成功了！我就说我们能行。"),
        dict(scene=f"{theme}出口外的观景处，两人并肩看夕阳，约定下一站",
             background=f"{theme}出口与夕阳天空", action="并肩看远方，女主指向下一站方向",
             camera="背影远景收尾", outfit="针织裙配披肩", time="黄昏逆光",
             dialogue="下一话，我们去更远的地方。"),
        dict(scene=f"{theme}旁的长椅边，两人分享刚买的小吃，女主把第一口递给男主",
             background=f"{theme}长椅与街灯", action="分享小吃，互相投喂",
             camera="特写双人侧脸", outfit="连衣裙配小外套", time="傍晚暖光",
             dialogue="第一口给你，不许嫌烫。"),
        dict(scene=f"离开{theme}的路上，女主举起手机自拍，男主在她身后比手势",
             background=f"{theme}归途街道", action="举手机自拍，男主比手势",
             camera="自拍视角近景", outfit="休闲衬衫裙", time="夜晚霓虹",
             dialogue="这一张，要留到下一话开头。"),
    ]
    return [dict(beats[i % len(beats)]) for i in range(pages)]


def _dialogue_text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("text") or value.get("dialogue") or "").strip()
    if isinstance(value, list):
        return " ".join(_dialogue_text(v) for v in value if _dialogue_text(v)).strip()
    return ""


def parse_script_result(result, theme, prev, pages):
    """解析编剧返回;失败时打印原始返回关键信息,再用完整兜底一话补齐。"""
    script = {}
    raw_panels = []
    if isinstance(result, dict):
        if result.get("status") == "error" or result.get("error"):
            print(f"编剧返回错误: {result.get('error')}")
        script = result.get("script") or result.get("result") or result
    elif isinstance(result, str):
        try:
            script = json.loads(result)
        except Exception:
            print(f"编剧返回非 JSON 字符串,前200字: {result[:200]!r}")
    if isinstance(script, str):
        try:
            script = json.loads(script)
        except Exception:
            print(f"编剧 script 非 JSON 字符串,前200字: {script[:200]!r}")
            script = {}
    if isinstance(script, list):
        raw_panels, script = script, {}
    elif isinstance(script, dict):
        raw_panels = (script.get("panels") or script.get("scenes")
                      or script.get("pages") or [])
    panels, seen = [], set()
    for item in raw_panels if isinstance(raw_panels, list) else []:
        if isinstance(item, str):
            panel = {"scene": item, "dialogue": ""}
        elif isinstance(item, dict):
            panel = {
                "scene": str(item.get("scene") or item.get("description")
                             or item.get("background") or "").strip(),
                "background": str(item.get("background") or "").strip(),
                "action": str(item.get("action") or item.get("pose") or "").strip(),
                "camera": str(item.get("camera") or item.get("shot") or "").strip(),
                "outfit": str(item.get("outfit") or "").strip(),
                "time": str(item.get("time") or "").strip(),
                "dialogue": _dialogue_text(item.get("dialogue") or item.get("text")),
            }
        else:
            continue
        key = (panel["scene"], panel["dialogue"])
        if panel["scene"] and key not in seen:
            seen.add(key)
            panels.append(panel)
    if len(panels) < pages:
        keys = list(result.keys()) if isinstance(result, dict) else type(result).__name__
        print(f"剧本只有 {len(panels)} 格可用(原始返回类型/键: {keys},"
              f"script 键: {list(script.keys()) if isinstance(script, dict) else type(script).__name__}),"
              f"用完整兜底分镜补齐")
        for panel in fallback_panels(theme, prev, pages):
            if len(panels) >= pages:
                break
            key = (panel["scene"], panel["dialogue"])
            if key not in seen:
                seen.add(key)
                panels.append(panel)
    title = script.get("title") if isinstance(script, dict) else ""
    summary = script.get("summary") if isinstance(script, dict) else ""
    return panels[:pages], title or "", summary or ""


def build_page_prompt(panel, theme, episode, index, build_prompt):
    cameras = ["远景建立镜头", "中景侧面跟拍", "近景双人互动", "背影远景收尾",
               "特写双人侧脸", "自拍视角近景"]
    actions = ["并肩行走", "递东西互动", "一起看远方", "相视大笑",
               "一前一后回眸", "牵手散步"]
    outfits = ["白裙", "针织裙", "汉服", "浴衣", "运动装", "风衣", "衬衫裙", "晚礼服"]
    times = ["清晨金光", "上午柔光", "午后明亮阳光", "黄昏逆光", "夜晚霓虹", "雨后清新光线"]
    off = (episode + index) % len(cameras)
    camera = panel.get("camera") or cameras[off]
    action = panel.get("action") or actions[off]
    outfit = panel.get("outfit") or outfits[(episode * 2 + index) % len(outfits)]
    when = panel.get("time") or times[off]
    scene = panel.get("scene") or theme
    background = panel.get("background") or theme
    prompt = build_prompt(
        f"第{episode}话第{index + 1}页,{theme},{scene},背景:{background},"
        f"动作:{action},镜头:{camera},时间:{when},{STYLE},"
        f"画面中两个人:女主不戴眼镜,男主戴细框眼镜,不要第三人",
        f"女主{outfit},男主休闲衬衫")
    return (prompt.replace("单人照片", "双人漫画")
                  .replace("不要出现第二个人。", "")
                  .replace("、第二个人", ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=4)
    ap.add_argument("--auto", action="store_true", help="兼容旧计划任务")
    ap.add_argument("--pdf", action="store_true", help="兼容旧参数,不生成")
    ap.add_argument("--title", default="")
    ap.add_argument("--script", default="")
    ap.add_argument("--style", default="")
    ap.add_argument("--theme", default="")
    ap.add_argument("--character2", default="assets/portrait_male/view_back.png")
    args = ap.parse_args()

    from markflow.cli.commands import execute_skill
    state_f = ROOT / "output" / "manga" / "story_state.json"
    prev = load_state(state_f)
    episode = int(prev.get("episode", 0) or 0) + 1
    theme = choose_theme(prev, args.theme)
    previous = prev.get("summary") or prev.get("previous") or prev.get("last_scene", "")
    title_hint = args.title or prev.get("title") or ""
    print(f"续写第{episode}话,本话主题: {theme},上一话: {previous or '(无)'}")
    try:
        result = execute_skill(
            "manga_script_writer", genre="日常", theme=theme, pages=args.pages,
            characters="女主,男主", setting=theme, previous=previous,
            episode=episode, title=title_hint)
    except Exception as e:
        print(f"编剧调用异常: {type(e).__name__}: {e}")
        result = {"status": "error", "error": str(e)}
    panels, script_title, summary = parse_script_result(result, theme, prev, args.pages)
    title = title_hint or script_title or f"日常{theme}故事"
    if not summary:
        summary = f"第{episode}话《{theme}》：" + "；".join(p["scene"][:40] for p in panels)
    print(f"故事: 《{title}》第{episode}话 / 主题={theme}")
    for i, p in enumerate(panels, 1):
        print(f"  第{i}页: {p['scene']} | 对白: {p.get('dialogue', '')}")

    # 出图: 云端参考图锁脸
    from skills.image_generator.skill import ImageGenerator
    import portrait_reference as pr
    gen = ImageGenerator()
    out = ROOT / "output" / "manga" / date.today().strftime("%Y%m%d")
    out.mkdir(parents=True, exist_ok=True)
    c2 = ROOT / args.character2
    tpl = list((ROOT / "assets/templates/style").rglob("*.png"))
    rng = random.Random(f"{date.today().isoformat()}-{episode}-{theme}")
    page_files = []
    for i, panel in enumerate(panels, 1):
        prompt = build_page_prompt(panel, theme, episode, i - 1, pr.build_prompt)
        refs = ([str(rng.choice(tpl))] if tpl else []) + pr.refs() + ([str(c2)] if c2.exists() else [])
        res = gen.generate_from_image(prompt, refs, strength=0.55)
        raw = out / f"page_{i:02d}_raw.png"
        img = res.get("image") if isinstance(res, dict) else res
        path = None
        if isinstance(res, dict):
            path = (res.get("result") or {}).get("image_path") or res.get("image_path")
        if img is not None:
            img.save(raw)
        elif path and (ROOT / path).exists():
            shutil.copy(ROOT / path, raw)
        else:
            print(f"第{i}格出图失败: {res}"); continue

        page = out / f"page_{i:02d}.png"
        dialogue = panel.get("dialogue", "")
        done = False
        if dialogue:
            try:
                br = execute_skill("manga_bubble_adder", image_path=str(raw),
                                   dialogues=[dialogue], text=dialogue,
                                   output_path=str(page))
                if not page.exists() and isinstance(br, dict) and br.get("output_path"):
                    src = Path(br["output_path"])
                    if src.exists():
                        shutil.copy(src, page)
                done = page.exists()
                if not done:
                    print(f"bubble_adder 未产出目标文件: {br}")
            except Exception as e:
                print(f"bubble_adder 失败,本地兜底: {e}")
            if not done:
                draw_bubble(raw, dialogue, page); done = True
        else:
            raw.replace(page); done = True
        if done:
            page_files.append(page)
        print(f"第{i}格完成: {page}")

    # 排版: manga_layout_editor skill,失败本地拼图
    sheet = out / f"{title}.png"
    try:
        lr = execute_skill("manga_layout_editor",
                           image_paths=[str(p) for p in page_files],
                           images=[str(p) for p in page_files],
                           title=title, output_path=str(sheet))
        if not sheet.exists() and isinstance(lr, dict) and lr.get("output_path"):
            src = Path(lr["output_path"])
            if src.exists():
                shutil.copy(src, sheet)
        if not sheet.exists():
            print(f"layout_editor 未产出目标文件: {lr}")
    except Exception as e:
        print(f"layout_editor 失败,本地拼图: {e}")
    if not sheet.exists() and page_files:
        from PIL import Image
        imgs = [Image.open(p).convert("RGB") for p in page_files]
        w = min(im.width for im in imgs)
        imgs = [im.resize((w, int(im.height * w / im.width))) for im in imgs]
        h = max(im.height for im in imgs)
        cols = 2 if len(imgs) > 1 else 1
        rows = (len(imgs) + cols - 1) // cols
        canvas = Image.new("RGB", (cols * w + 10 * (cols + 1), rows * h + 10 * (rows + 1)), "white")
        for idx, im in enumerate(imgs):
            canvas.paste(im, (10 + (idx % cols) * (w + 10), 10 + (idx // cols) * (h + 10)))
        canvas.save(sheet)

    state = {
        "title": title,
        "episode": episode,
        "theme": theme,
        "last_scene": panels[-1]["scene"] if panels else "",
        "last_dialogue": panels[-1].get("dialogue", "") if panels else "",
        "summary": summary,
        "previous": summary,
        "last_scenes": [p["scene"] for p in panels],
        "updated": date.today().isoformat(),
    }
    state_f.parent.mkdir(parents=True, exist_ok=True)
    state_f.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "script.json").write_text(json.dumps(
        {"title": title, "episode": episode, "theme": theme,
         "summary": summary, "scenes": panels},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"流水线完成: {sheet}")


def draw_bubble(src, text, dst):
    """本地气泡兜底(兼容旧版接口)。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(src).convert("RGB"); d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", max(24, im.width // 28))
    except Exception:
        font = ImageFont.load_default()
    tw = d.textlength(text, font=font); x1, y1 = im.width - tw - 60, 30
    d.rounded_rectangle([x1, y1, im.width - 30, y1 + font.size + 36], 24,
                        fill="white", outline="black", width=3)
    d.text((x1 + 15, y1 + 18), text, fill="black", font=font)
    im.save(dst)


if __name__ == "__main__":
    main()
