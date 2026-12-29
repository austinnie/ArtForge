#!/usr/bin/env python3
"""漫画自动流水线: manga_script_writer 写故事 -> 云端出图(女主+男主锁脸,漫画风)
-> manga_bubble_adder 气泡 -> manga_layout_editor 排版。每天 2 格,不生成 PDF。
用法: python scripts/heroine_manga.py --auto --pages 2 --character2 assets/portrait_male/view_back.png
"""
import argparse, json, sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))

STYLE = "日系漫画插画,赛璐璐上色,粗黑描边,平涂色块,非写实,非照片,漫画分镜,夸张表情"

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

    # 1) 故事: manga_script_writer skill
    from markflow.cli.commands import execute_skill
    import random
    state_f = ROOT / "output" / "manga" / "story_state.json"
    prev = json.loads(state_f.read_text(encoding="utf-8")) if state_f.exists() else {}
    themes = [t for t in ["海边日常","樱花之约","雨后街道","汉服园林","夜市美食","图书馆","雪山滑雪","古镇夜游","山顶日出","咖啡馆"] if t != prev.get("theme")]
    theme = args.theme or random.choice(themes)
    r = execute_skill("manga_script_writer", genre="日常", theme=theme, pages=args.pages,
                      characters="女主,男主", setting=theme, previous=prev.get("last_scene",""), episode=prev.get("episode",0)+1)
    script = r.get("script", {}) if isinstance(r, dict) else {}
    panels = script.get("panels") or script.get("scenes") or []
    title = script.get("title") or theme
    scenes = []
    for p in panels[:args.pages]:
        if isinstance(p, dict):
            scenes.append((p.get("scene") or p.get("description") or theme,
                           p.get("dialogue") or ""))
    if len(scenes) < args.pages:  # 剧本不足时用主题兜底,不中断流水线
        print(f"剧本只有 {len(scenes)} 格,兜底补齐")
        scenes += [(theme, "")] * (args.pages - len(scenes))
    # 续写: 读上次故事状态,接着写
    state_f = ROOT / "output" / "manga" / "story_state.json"
    prev = {}
    if state_f.exists():
        try: prev = json.loads(state_f.read_text(encoding="utf-8"))
        except Exception: prev = {}
    if prev.get("title"):
        title = prev["title"]
        print(f"续写《{title}》第{prev.get('episode',1)+1}话,上次: {prev.get('last_scene','')}")
    print(f"故事: {title} / {scenes}")

    # 2) 出图: 云端参考图锁脸
    from skills.image_generator.skill import ImageGenerator
    import portrait_reference as pr
    gen = ImageGenerator()
    out = ROOT / "output" / "manga" / date.today().strftime("%Y%m%d")
    out.mkdir(parents=True, exist_ok=True)
    c2 = ROOT / args.character2
    page_files = []
    for i, (scene, dialogue) in enumerate(scenes, 1):
        import random as _r
        _rng = _r.Random()
        expand = _rng.choice(["清晨金光","黄昏逆光","雨夜霓虹","樱花飘落","海风吹发","烛光氛围","雪花纷飞","晨雾"])
        pose = _rng.choice(["并肩行走","对坐交谈","一前一后回眸","递东西互动","一起看远方","大笑瞬间","牵手散步","靠窗远望"])
        outfit = _rng.choice(["白裙","针织裙","汉服","浴衣","运动装","风衣","衬衫裙","晚礼服"])
        prompt = pr.build_prompt(f"{scene},{pose},{expand},{STYLE},画面中两个人:女主不戴眼镜,男主戴细框眼镜,不要第三人", f"女主{outfit},男主休闲衬衫")
        # 参考图自动: 模板库随机抽一张作构图参考 + 女主脸 + 男主脸
        tpl = list((ROOT / "assets/templates/style").rglob("*.png"))
        refs = ([str(_rng.choice(tpl))] if tpl else []) + pr.refs() + ([str(c2)] if c2.exists() else [])
        prompt = prompt.replace("单人照片","双人漫画").replace("不要出现第二个人。","").replace("、第二个人","")
        res = gen.generate_from_image(prompt, refs, strength=0.55)
        raw = out / f"page_{i:02d}_raw.png"
        img = res.get("image") if isinstance(res, dict) else res
        path = None
        if isinstance(res, dict):
            path = (res.get("result") or {}).get("image_path") or res.get("image_path")
        if img is not None:
            img.save(raw)
        elif path and (ROOT / path).exists():
            import shutil; shutil.copy(ROOT / path, raw)
        else:
            print(f"第{i}格出图失败: {res}"); continue

        # 3) 气泡: manga_bubble_adder skill,失败用本地 draw_bubble
        page = out / f"page_{i:02d}.png"
        done = False
        if dialogue:
            try:
                br = execute_skill("manga_bubble_adder", image_path=str(raw),
                                   text=dialogue, output_path=str(page))
                done = page.exists()
            except Exception as e:
                print(f"bubble_adder 失败,本地兜底: {e}")
            if not done:
                from heroine_manga import draw_bubble
                draw_bubble(raw, dialogue, page); done = True
        else:
            raw.replace(page); done = True
        if done: page_files.append(page)
        print(f"第{i}格完成: {page}")

    # 4) 排版: manga_layout_editor skill,失败本地拼图
    sheet = out / f"{title}.png"
    try:
        execute_skill("manga_layout_editor", images=[str(p) for p in page_files],
                      title=title, output_path=str(sheet))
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
    state_f.parent.mkdir(parents=True, exist_ok=True)
    state_f.write_text(json.dumps({"title": title, "episode": prev.get("episode",0)+1,
        "last_scene": scenes[-1][0] if scenes else "", "last_dialogue": scenes[-1][1] if scenes else ""},
        ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "script.json").write_text(json.dumps({"title": title, "scenes": scenes}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"流水线完成: {sheet}")

if __name__ == "__main__":
    main()


def draw_bubble(src, text, dst):
    """本地气泡兜底(兼容旧版接口)。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(src).convert("RGB"); d = ImageDraw.Draw(im)
    try: font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", max(24, im.width // 28))
    except Exception: font = ImageFont.load_default()
    tw = d.textlength(text, font=font); x1, y1 = im.width - tw - 60, 30
    d.rounded_rectangle([x1, y1, im.width - 30, y1 + font.size + 36], 24, fill="white", outline="black", width=3)
    d.text((x1 + 15, y1 + 18), text, fill="black", font=font)
    im.save(dst)
