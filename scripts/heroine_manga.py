#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主漫画:云端出图(Agnes+女主参考) + 气泡排版 + PDF。
用法:
    python scripts/heroine_manga.py --title "海边的一天" --pages 4
    python scripts/heroine_manga.py --script manga.json
剧本JSON: {"title":"...","scenes":[{"scene":"海边站立","dialogue":"今天天气真好"}]}
输出: output/manga/<日期>/
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

DEFAULT_SCENES = [
    ("清晨窗边伸懒腰,阳光洒进来", "新的一天开始啦"),
    ("咖啡馆喝咖啡看书", "这本书真好看"),
    ("海边沙滩行走,裙摆飘扬", "海风好舒服"),
    ("夕阳下回眸微笑", "明天见"),
]


def draw_bubble(img_path, text, out_path):
    from PIL import Image, ImageDraw, ImageFont
    img = Image.open(img_path).convert("RGB")
    if not text:
        img.save(out_path)
        return out_path
    draw = ImageDraw.Draw(img)
    font = None
    for cand in [ROOT / "assets/fonts/kai.ttf", Path("C:/Windows/Fonts/msyh.ttc")]:
        if cand.exists():
            font = ImageFont.truetype(str(cand), max(28, img.width // 22))
            break
    if font is None:
        font = ImageFont.load_default()
    pad = 24
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x1, y1 = img.width - tw - pad * 2 - 30, 30
    x2, y2 = img.width - 30, 30 + th + pad * 2
    draw.rounded_rectangle([x1, y1, x2, y2], radius=28,
                           fill="white", outline="black", width=4)
    draw.polygon([(x1 + 40, y2), (x1 + 70, y2), (x1 + 30, y2 + 36)],
                 fill="white", outline="black")
    draw.text((x1 + pad, y1 + pad - bbox[1]), text, fill="black", font=font)
    img.save(out_path)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="女主漫画")
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--auto", action="store_true", help="自动写故事")
    ap.add_argument("--pdf", action="store_true", help="生成PDF(默认不生成)")
    ap.add_argument("--script", default="")
    ap.add_argument("--character2", default="", help="第二角色参考图路径(可选)")
    ap.add_argument("--style", default="日系漫画风,清透色彩,细腻线条")
    args = ap.parse_args()

    if args.script:
        data = json.loads(Path(args.script).read_text(encoding="utf-8"))
        title = data.get("title", args.title)
        scenes = [(s["scene"], s.get("dialogue", "")) for s in data["scenes"]]
    elif args.auto:
        import random
        rng = random.Random()
        themes = [("海边的一天", [("清晨窗边伸懒腰","新的一天开始啦"),("咖啡馆喝咖啡","今天去海边吧"),("海边沙滩行走","海风好舒服"),("夕阳回眸","明天见")]),
                  ("樱花之约", [("樱花树下等待","你来啦"),("公园散步","花开得真好"),("长椅喝茶","休息一下"),("黄昏告别","下次再来")]),
                  ("雨后街道", [("撑伞走在雨后街道","雨停了"),("书店看书","这本不错"),("夜市小吃","尝尝这个"),("夜街回眸","晚安")]),
                  ("瑜伽清晨", [("瑜伽垫上伸展","呼吸放慢"),("阳台喝水","好舒服"),("骑行去公园","出发"),("草地休息","阳光真好")])]
        title, pool = rng.choice(themes)
        scenes = pool[:args.pages] if args.pages <= len(pool) else pool + rng.sample(pool, args.pages - len(pool))
    else:
        title = args.title
        scenes = (DEFAULT_SCENES * ((args.pages // len(DEFAULT_SCENES)) + 1))[:args.pages]

    from skills.image_generator.skill import ImageGenerator
    out = ROOT / "output" / "manga" / f"{date.today():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(out)})

    pages = []
    for i, (scene, dialogue) in enumerate(scenes, 1):
        print(f"生成第 {i}/{len(scenes)} 格: {scene}")
        if args.character2 and Path(args.character2).exists():
            import portrait_reference as pr
            prompt = pr.build_prompt(f"{scene},{args.style},画面中两个人:女主不戴眼镜,男主戴细框眼镜,不要出现第三人",
                                     "与场景搭配的服装")
            r = gen.generate_from_image(prompt,
                                        pr.refs() + [args.character2],
                                        strength=0.55)
        else:
            r = gen.generate_portrait(f"{scene},{args.style},画面只有女主一个人,绝对不要眼镜,不要第二个人", "与场景搭配的服装",
                                      strength=0.55)
        path = r.get("result", {}).get("image_path")
        if not path:
            print(f"  失败: {r.get('error')}")
            continue
        page_path = out / f"page_{i:02d}.png"
        draw_bubble(path, dialogue, page_path)
        pages.append(page_path)
        print(f"  -> {page_path}")

    if pages:
        from PIL import Image
        imgs = [Image.open(p).convert("RGB") for p in pages]
        w = min(im.width for im in imgs)
        imgs = [im.resize((w, int(im.height * w / im.width))) for im in imgs]
        cols = 2 if len(imgs) > 1 else 1
        rows = (len(imgs) + cols - 1) // cols
        cell_h = max(im.height for im in imgs)
        canvas = Image.new("RGB", (cols * w + 30, rows * cell_h + 30), "white")
        for idx, im in enumerate(imgs):
            canvas.paste(im, (10 + (idx % cols) * (w + 10),
                              10 + (idx // cols) * (cell_h + 10)))
        sheet = out / f"{title}.png"
        canvas.save(sheet)
        if args.pdf:
            pdf = out / f"{title}.pdf"
            imgs[0].save(pdf, save_all=True, append_images=imgs[1:])
            print(f"完成: {sheet} / {pdf}")
        else:
            print(f"完成: {sheet}")


if __name__ == "__main__":
    main()
