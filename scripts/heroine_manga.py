#!/usr/bin/env python3
"""漫画自动流水线: manga_script_writer 写故事 -> 云端出图(女主+男主锁脸,漫画风)
-> manga_bubble_adder 气泡 -> manga_layout_editor 排版。每天 4 page,不生成 PDF。
用法: python scripts/heroine_manga.py --auto --pages 4 --character2 male
输出: output/characters/<character>/manga/<日期>/;状态/日志同目录上一级
      (story_state.json / daily.log),旧 output/manga/story_state.json 仅兼容读取。
"""
import argparse, json, random, re, shutil, sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))

STYLE = "日系漫画插画,赛璐璐上色,粗黑描边,平涂色块,非写实,非照片,单幅完整场景,自然表情"
# raw 图必须无字:所有对白/旁白只能由本地 bubble_adder 后期添加。
# 若 raw 仍出现乱字,叠加气泡无法修复,只能靠这里的 prompt 层杜绝。
NO_TEXT = ("single scene, one continuous scene only, no multi-panel, no comic collage, "
           "no grid, no split screen, no text, no Chinese characters, no letters, "
           "no numbers, no speech bubbles, no captions, no narration boxes, "
           "no signs, no labels, no watermark, 无字画面,禁止任何文字、字母、"
           "对白框、旁白框、招牌和水印")
GENERIC_BAD = ("递热饮", "小挑战", "击掌大笑", "人群与摊位", "分享小吃", "互相投喂", "举手机自拍")
THEMES = ["海边日常", "樱花之约", "雨后街道", "汉服园林", "夜市美食",
          "图书馆", "雪山滑雪", "古镇夜游", "山顶日出", "咖啡馆",
          "水族馆", "植物园", "老街市集", "河边骑行", "美术馆", "温泉小镇"]


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _quotes(text):
    text = str(text or "")
    found = []
    for pat in (r"“([^”]{1,80})”", r'"([^"\n]{1,80})"', r"「([^」]{1,80})」"):
        found += [x.strip() for x in re.findall(pat, text) if x.strip()]
    # 按原文出现顺序去重
    out = []
    for q in sorted(found, key=lambda q: text.find(q)):
        if q not in out:
            out.append(q)
    return out


def _cap_complete(text, limit):
    """按完整句子截断,绝不截在半句;无完整句时才硬截。"""
    text = _clean(text)
    if len(text) <= limit:
        return text
    parts = re.split(r"(?<=[。！？!?])", text)
    out = ""
    for part in parts:
        if part and len(out) + len(part) <= limit:
            out += part
        elif out:
            break
    return out or text[:limit].rstrip("，、；： ")


def _strip_quotes(text):
    text = re.sub(r"“[^”]*”|\"[^\"]*\"|「[^」]*」", "", str(text or ""))
    return _clean(text.replace("【场景】", "").replace("画面：", "").replace("旁白：", ""))


def _split_scene_blocks(text):
    """把编剧正文按【场景】拆块;每块只取一个核心画面+旁白+对白。"""
    text = str(text or "").replace("\r\n", "\n")
    if not text.strip():
        return []
    chunks = re.split(r"【场景】", text)
    blocks = []
    for chunk in chunks:
        chunk = chunk.strip(" \n")
        if len(chunk) < 8:
            continue
        core = ""
        m = re.search(r"画面：(.+?)(?=旁白：|“|\"|「|$)", chunk, re.S)
        if m:
            core = _cap_complete(_strip_quotes(m.group(1)), 90)
        narration = ""
        m = re.search(r"旁白：(.+)$", chunk, re.S)
        if m:
            narration = _cap_complete(_strip_quotes(m.group(1)), 90)
        if not core:
            core = _cap_complete(_strip_quotes(chunk), 90)
        dialogues = _quotes(chunk)
        dialogue = ""
        if dialogues:
            hook_words = ("明晚", "明天", "老宅", "井边", "约定", "下一话", "地址")
            plot_words = ("第七页", "裁走", "划掉", "姓苏", "残纸", "不对", "线索")
            dialogue = next((q for q in reversed(dialogues)
                             if any(w in q for w in hook_words)), "")
            dialogue = dialogue or next((q for q in dialogues
                                         if any(w in q for w in plot_words)), "")
            dialogue = dialogue or dialogues[-1]
        complete = chunk.rstrip().endswith(("。", "！", "？", "”", '"', "」"))
        blocks.append({"raw": chunk, "scene": core, "narration": narration,
                       "dialogue": dialogue, "complete": complete})
    return blocks


def _derive_fields(block, theme, index, outfit="浅色针织衫配长裙"):
    text = block.get("raw") or block.get("scene") or ""
    core = block.get("scene") or theme
    bg_rules = [
        (("青石小径", "走向图书馆"), "图书馆外青石小径与薄雾"),
        (("玻璃门",), "图书馆入口玻璃门与暖光"),
        (("古籍区", "函套", "残纸"), "图书馆古籍区书架与函套"),
        (("登记簿", "涂黑", "姓苏"), "图书馆阅览桌与登记簿"),
        (("阅览桌", "台灯"), "图书馆阅览桌与台灯"),
        (("纸条", "地址", "第七口井"), "图书馆门口与展开的纸条"),
        (("大门", "门口", "梧桐"), "图书馆大门与夜色梧桐"),
        (("老宅", "后院", "井边"), "老宅后院与第七口井"),
        (("大厅", "第七区", "书架"), f"{theme}大厅与书架"),
    ]
    background = next((v for keys, v in bg_rules if any(k in text for k in keys)),
                      _cap_complete(core, 36) or theme)
    act_rules = [
        (("青石小径", "走向图书馆"), "两人沿青石小径并肩走向图书馆"),
        (("玻璃门",), "男主推开玻璃门，女主走进图书馆"),
        (("指向尽头", "第七区"), "女主指向第七区书架，男主顺着看去"),
        (("蹲下", "翻检", "残纸", "函套"), "两人蹲在古籍区翻检函套，抽出残纸查看"),
        (("登记簿", "划掉", "涂黑"), "女主指着登记簿上被涂黑的名字，男主俯身查看"),
        (("姓苏",), "两人盯着登记簿透出的苏字偏旁低声讨论"),
        (("展开纸条", "第七口井"), "女主展开纸条念出地址，男主站在旁边倾听"),
        (("摸到一张", "摸到折起"), "女主抱着旧书，在函套底部摸到折起的纸条"),
        (("合上登记簿",), "男主合上登记簿站起来，女主抱书看向门口"),
        (("老宅", "井边"), "两人站在老宅后院井边查看四周线索"),
    ]
    action = next((v for keys, v in act_rules if any(k in text for k in keys)), "")
    if not action:
        clauses = [c.strip() for c in re.split(r"[。；]", _strip_quotes(core)) if c.strip()]
        action = _cap_complete(clauses[-1] if clauses else core, 42)
        if len(action) < 8:
            action = f"两人在{theme}中查看眼前景物并交谈"
    when = next((w for w in ("清晨", "上午", "下午", "黄昏", "夜晚", "明晚")
                 if w in text), ["清晨", "上午", "下午", "夜晚"][min(index, 3)])
    cameras = ["远景建立镜头", "中景双人镜头", "近景双人互动", "中近景收尾镜头"]
    return {"scene": core, "background": background, "action": action,
            "camera": cameras[min(index, len(cameras) - 1)],
            "outfit": outfit, "time": when,
            "narration": block.get("narration", ""),
            "dialogue": block.get("dialogue", "")}


def _select_blocks(blocks, pages, theme):
    """每页从对应剧情段选最佳完整块,保证正好 pages 页且保留结尾钩子。"""
    if not blocks:
        return []
    plot_words = ("残纸", "第七页", "裁走", "登记簿", "划掉", "姓苏",
                  "纸条", "明晚", "老宅", "第七口井", "发现", "线索")
    chosen = []
    for i in range(pages):
        lo = i * len(blocks) // pages
        hi = max(lo + 1, (i + 1) * len(blocks) // pages)
        segment = list(enumerate(blocks))[lo:hi] or [(len(blocks) - 1, blocks[-1])]

        def score(item):
            idx, b = item
            text = b.get("raw", "")
            value = 0
            value += 3 if b.get("dialogue") else 0
            value += 2 if b.get("complete") else -4
            value += min(8, 2 * sum(w in text for w in plot_words))
            value += 2 if i == 0 and idx == 0 else 0
            value += 6 if i == pages - 1 and any(
                w in b.get("dialogue", "") for w in ("明晚", "老宅", "井边", "约定")) else 0
            return value

        _, best = max(segment, key=score)
        chosen.append(_derive_fields(best, theme, i))
    return chosen


def _extract_hook(texts):
    quotes = []
    for text in texts:
        quotes += _quotes(text)
    for q in reversed(quotes):
        if any(w in q for w in ("明晚", "明天", "老宅", "井边", "约定", "下一话", "地址")):
            return q
    return quotes[-1] if quotes else ""


def _build_summary(episode, theme, panels):
    texts = []
    for p in panels:
        texts += [p.get("scene", ""), p.get("narration", ""), p.get("dialogue", "")]
    key_words = ("残纸", "第七页", "裁走", "登记簿", "划掉", "姓苏",
                 "纸条", "发现", "线索", "老宅", "第七口井")
    findings = []
    for p in panels:
        for sent in re.split(r"(?<=[。！？])", _strip_quotes(
                (p.get("narration") or ""))):
            sent = _clean(sent)
            if sent and any(w in sent for w in key_words) and sent not in findings:
                findings.append(_cap_complete(sent, 70).rstrip("。；："))
    last_dialogue = panels[-1].get("dialogue", "") if panels else ""
    hook = _extract_hook(texts) or last_dialogue
    parts = [f"第{episode}话《{theme}》"]
    if findings:
        parts.append("关键发现：" + "；".join(findings[:2]))
    if last_dialogue:
        parts.append(f"最后一句对白：“{last_dialogue}”")
    if hook:
        parts.append(f"结尾钩子：“{hook}”")
    return parts[0] + "：" + "。".join(parts[1:]) + "。", hook, last_dialogue


def _previous_brief(prev):
    """从旧 state 重建完整续写简报;钩子即使只在 last_scene 也完整保留。"""
    if not prev:
        return ""
    theme = prev.get("theme") or ""
    summary = prev.get("summary") or prev.get("previous") or ""
    last_dialogue = prev.get("last_dialogue") or ""
    hook = prev.get("hook") or _extract_hook(
        [prev.get("last_scene", "")] + list(prev.get("last_scenes") or [])
        + [summary, prev.get("previous", ""), last_dialogue])
    parts = []
    if theme:
        parts.append(f"上一话主题：{theme}")
    if summary:
        parts.append("上一话摘要：" + _cap_complete(_strip_quotes(summary), 220))
    if last_dialogue:
        parts.append(f"上一话最后一句对白：“{last_dialogue}”")
    if hook:
        parts.append(f"上一话结尾钩子：“{hook}”")
        parts.append("本话必须从回应这个钩子开始，前往钩子指明的地点/时间，"
                     "不要换个日常主题重新开始")
    return "。".join(parts) + ("。" if parts else "")


def _theme_from_hook(prev, requested=""):
    if requested:
        return requested
    hook = _previous_brief(prev)
    if "老宅" in hook or "第七口井" in hook or "井边" in hook:
        return "老宅后院"
    return choose_theme(prev)


def _episode_title(theme, panels, hook=""):
    text = hook + " ".join(p.get("scene", "") + p.get("dialogue", "") for p in panels)
    if theme == "老宅后院":
        return "明晚的井边之约"
    if "第七口井" in text:
        return "第七口井之约"
    if "第七页" in text or "残纸" in text:
        return "被裁走的第七页"
    if any(w in text for w in ("线索", "纸条", "登记簿")):
        return f"{theme}的线索"
    return theme


def load_state(state_f, legacy_f=None):
    """读取续写状态:新位置优先,旧位置兼容一次(只读,不回写旧位置)。"""
    for candidate in (state_f, legacy_f):
        if candidate is not None and candidate.exists():
            if candidate != state_f:
                print(f"story_state 新位置不存在,兼容读取旧位置: {candidate}")
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception as e:
                print(f"story_state 读取失败({e}),按新故事处理")
                return {}
    return {}


def choose_theme(prev, requested="", rng=None):
    if requested:
        return requested
    blocked = {prev.get("theme"), prev.get("last_scene")}
    pool = [t for t in THEMES if t not in blocked] or THEMES
    return (rng or random).choice(pool)


def fallback_panels(theme, prev, pages, solo=False, lead_name="女主"):
    """编剧失败时的完整一话:与主题/钩子一致的 4 个不同分镜。"""
    hook = _extract_hook([prev.get("last_scene", ""), prev.get("summary", ""),
                          prev.get("previous", ""), prev.get("last_dialogue", "")])
    opening = (f"两人按上一话钩子“{hook}”来到{theme}" if hook
               else f"两人相约来到{theme}")
    beats = [
        dict(scene=f"{opening}入口，停下观察周围标志与去路",
             background=f"{theme}入口与远景", action="女主指向前方标志，男主站在旁边确认方向",
             camera="远景建立镜头", outfit="浅色针织衫配长裙", time="清晨",
             narration="", dialogue="就是这里，先看清楚再进去。"),
        dict(scene=f"{theme}核心区域，两人查看与上一话线索有关的具体物件",
             background=f"{theme}核心区域与陈设", action="女主俯身查看物件细节，男主扶着旁边记录",
             camera="中景双人镜头", outfit="浅色针织衫配长裙", time="上午",
             narration="", dialogue="你看，这个细节和上一话对上了。"),
        dict(scene=f"{theme}安静角落，两人对照刚发现的细节低声讨论",
             background=f"{theme}角落与柔和光线", action="两人并排对照细节，女主指着关键处说明",
             camera="近景双人互动", outfit="浅色针织衫配长裙", time="下午",
             narration="", dialogue="原来线索一直藏在这里。"),
        dict(scene=f"{theme}出口附近，两人回望来路并约定下一步去向",
             background=f"{theme}出口与傍晚天空", action="两人并肩回望，女主指向下一站方向",
             camera="中近景收尾镜头", outfit="浅色针织衫配长裙", time="黄昏",
             narration="", dialogue="下一话，我们按这个线索继续走。"),
    ]
    panels = [dict(beats[i % len(beats)]) for i in range(pages)]
    if solo:
        for panel in panels:
            for key in ("scene", "action", "camera"):
                text = panel.get(key, "")
                text = re.sub(r"[，,]?男主[^，。；]*", "", text)
                text = text.replace("两人", lead_name).replace("女主", lead_name)
                text = text.replace("双人镜头", "单人镜头").replace("双人互动", "单人近景")
                panel[key] = text
    elif lead_name != "女主":
        for panel in panels:
            for key in ("scene", "action"):
                panel[key] = panel.get(key, "").replace("女主", lead_name)
    return panels

def _dialogue_text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("text") or value.get("dialogue") or "").strip()
    if isinstance(value, list):
        return " ".join(_dialogue_text(v) for v in value if _dialogue_text(v)).strip()
    return ""


def parse_script_result(result, theme, prev, pages, solo=False, lead_name="女主"):
    """解析编剧返回;多【场景】长段重拆为正好 pages 个单场景分镜。"""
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

    # 先把所有 panel 里的正文拼回再按【场景】重拆,避免一页塞多个场景。
    blocks = []
    for item in raw_panels if isinstance(raw_panels, list) else []:
        if isinstance(item, str):
            blocks += _split_scene_blocks(item)
        elif isinstance(item, dict):
            text = item.get("raw") or item.get("scene") or item.get("description") or ""
            blocks += _split_scene_blocks(text)
    panels = _select_blocks(blocks, pages, theme) if len(blocks) >= pages else []

    if len(panels) < pages:
        seen = {(p["scene"], p["dialogue"]) for p in panels}
        for item in raw_panels if isinstance(raw_panels, list) else []:
            if isinstance(item, str):
                item = {"scene": item}
            if not isinstance(item, dict):
                continue
            block_list = _split_scene_blocks(item.get("scene") or item.get("description") or "")
            base = block_list[0] if block_list else {
                "raw": str(item.get("scene") or ""), "scene": _cap_complete(
                    _strip_quotes(item.get("scene") or item.get("background") or ""), 90),
                "narration": str(item.get("narration") or ""),
                "dialogue": _dialogue_text(item.get("dialogue") or item.get("text")),
                "complete": True}
            panel = _derive_fields(base, theme, len(panels))
            # 结构化字段可信时保留;通用模板动作/背景一律不用。
            for field in ("background", "action", "camera", "outfit", "time"):
                value = str(item.get(field) or "").strip()
                if value and not any(bad in value for bad in GENERIC_BAD):
                    panel[field] = value
            dialogue = _dialogue_text(item.get("dialogue") or item.get("text"))
            if dialogue and not panel["dialogue"]:
                panel["dialogue"] = dialogue
            panel["narration"] = str(item.get("narration") or panel.get("narration") or "")
            key = (panel["scene"], panel["dialogue"])
            if panel["scene"] and key not in seen:
                seen.add(key)
                panels.append(panel)
            if len(panels) >= pages:
                break
    if len(panels) < pages:
        keys = list(result.keys()) if isinstance(result, dict) else type(result).__name__
        print(f"剧本只有 {len(panels)} 格可用(原始返回类型/键: {keys},"
              f"script 键: {list(script.keys()) if isinstance(script, dict) else type(script).__name__}),"
              f"用主题一致的完整兜底分镜补齐")
        seen = {(p["scene"], p["dialogue"]) for p in panels}
        for panel in fallback_panels(theme, prev, pages, solo=solo, lead_name=lead_name):
            if len(panels) >= pages:
                break
            key = (panel["scene"], panel["dialogue"])
            if key not in seen:
                seen.add(key)
                panels.append(panel)
    panels = panels[:pages]
    title = script.get("title") if isinstance(script, dict) else ""
    episode_title = script.get("episode_title") if isinstance(script, dict) else ""
    return panels, title or "", episode_title or ""

def build_page_prompt(panel, theme, episode, index, character=None,
                      character2=None):
    """只用本页核心画面生图;对白/旁白绝不进 prompt,raw 必须无字单场景。

    character/character2 为 CharacterProfile;character2=None 时单人漫画,
    两者都为 none 时通用双人。人数约束随组合切换。
    """
    from character_resolver import build_duo_prompt, resolve_character
    if character is None:
        character = resolve_character("heroine")
    camera = panel.get("camera") or ("中景双人镜头" if character2 else "中景单人镜头")
    action = panel.get("action") or f"在{theme}中查看眼前景物"
    outfit = panel.get("outfit") or character.default_outfit
    when = panel.get("time") or "白天"
    scene = _cap_complete(_strip_quotes(panel.get("scene") or theme), 90)
    background = _cap_complete(_strip_quotes(panel.get("background") or theme), 40)
    action = _cap_complete(_strip_quotes(action), 48)
    if character2 is None and not character.is_none:
        # 单人:去掉动作/场景里残留的第二人物描述
        action = re.sub(r"[，,]?男主[^，。；]*", "", action)
        scene = re.sub(r"[，,]?男主[^，。；]*", "", scene)
        camera = camera.replace("双人", "单人")
    extra = (f"单幅完整场景,第{episode}话第{index + 1}页,{theme},{scene},"
             f"背景:{background},动作严格按本页:{action},镜头:{camera},"
             f"时间:{when},不要瑜伽姿势,不要运动姿势,不要多格拼图,{NO_TEXT}")
    outfit2 = character2.default_outfit if character2 else ""
    prompt = build_duo_prompt(character, character2, scene=theme,
                              outfit=outfit, outfit2=outfit2,
                              extra=extra, style=STYLE)
    return prompt.replace("真实照片质感", "漫画插画质感")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=4)
    ap.add_argument("--auto", action="store_true", help="兼容旧计划任务")
    ap.add_argument("--pdf", action="store_true", help="兼容旧参数,不生成")
    ap.add_argument("--title", default="")
    ap.add_argument("--script", default="")
    ap.add_argument("--style", default="")
    ap.add_argument("--theme", default="")
    ap.add_argument("--character", default="heroine",
                    help="主角: heroine(默认女主) / 人物包名如 linxiaoman / none")
    ap.add_argument("--character2", default="male",
                    help="第二人物: male(默认男主) / 人物包名 / 图片路径(旧计划任务兼容) / none(单人漫画)")
    ap.add_argument("--list-characters", action="store_true", help="列出可用人物后退出")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印人物/参考图/prompt 示例,不写故事、不生图、不推进话数")
    args = ap.parse_args()

    from character_resolver import (build_duo_prompt, format_character_list,
                                    manga_log_file, manga_state_candidates,
                                    manga_state_file, output_dir,
                                    resolve_character, resolve_character2,
                                    select_refs)
    if args.list_characters:
        print(format_character_list()); return
    try:
        character = resolve_character(args.character)
        character2 = resolve_character2(args.character2)
    except ValueError as e:
        ap.error(str(e))
    solo = character2 is None
    lead_name = character.label if not character.is_none else "主角"
    if args.dry_run:
        sample = {"scene": "咖啡馆窗边查看线索", "background": "咖啡馆",
                  "action": f"{lead_name}指向窗外标志", "camera": "中景镜头",
                  "outfit": character.default_outfit, "time": "上午"}
        refs = select_refs(character, scene=sample["scene"]) + \
            (select_refs(character2, scene=sample["scene"]) if character2 else [])
        print(f"character={character.name} character2="
              f"{character2.name if character2 else 'none'} solo={solo}")
        print("references:", [str(x) for x in refs])
        print("prompt:", build_page_prompt(sample, "咖啡馆", 1, 0,
                                           character, character2))
        print("输出目录:", output_dir(character, "manga", root=ROOT))
        print("状态文件:", manga_state_file(character, root=ROOT))
        print("[dry-run] 未写故事、未生图、未推进话数")
        return

    from markflow.cli.commands import execute_skill
    state_f = manga_state_file(character, root=ROOT)
    _candidates = manga_state_candidates(character, root=ROOT)
    prev = load_state(state_f,
                      _candidates[1] if len(_candidates) > 1 else None)
    episode = int(prev.get("episode", 0) or 0) + 1
    theme = _theme_from_hook(prev, args.theme)
    previous = _previous_brief(prev)
    title_hint = args.title or prev.get("title") or ""
    print(f"[manga-stage] script:start 续写第{episode}话,本话主题: {theme},上一话: {previous or '(无)'}", flush=True)
    try:
        result = execute_skill(
            "manga_script_writer", timeout=75, genre="日常", theme=theme, pages=args.pages,
            characters=(lead_name if solo else f"{lead_name},{character2.label}"),
            setting=theme, previous=previous,
            episode=episode, title=title_hint)
    except Exception as e:
        print(f"编剧调用异常: {type(e).__name__}: {e}")
        result = {"status": "error", "error": str(e)}
    panels, script_title, script_episode_title = parse_script_result(
        result, theme, prev, args.pages, solo=solo, lead_name=lead_name)
    title = title_hint or script_title or f"日常{theme}故事"
    summary, hook, last_dialogue = _build_summary(episode, theme, panels)
    episode_title = script_episode_title or _episode_title(theme, panels, hook)
    print(f"[manga-stage] script:done 故事: 《{title}》第{episode}话《{episode_title}》 / 主题={theme}", flush=True)
    print("raw 生图要求: 无字单场景;对白只由本地 bubble_adder 后期添加")
    for i, p in enumerate(panels, 1):
        print(f"  第{i}页: {p['scene']} | 对白: {p.get('dialogue', '')}")

    # 出图: 云端参考图锁脸;中间图与成品同目录,不再落 output/images
    from skills.image_generator.skill import ImageGenerator
    out = output_dir(character, "manga", root=ROOT)
    out.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(out)})
    print(f"输出目录: {out}")
    # 不用随机漫画模板参考图(会带入多格/气泡/乱字),不用瑜伽脸型图(会带入瑜伽姿势);
    # raw 每人只传1张参考图锁脸;character2=none 时单人,都 none 时文生图。
    rng = random.Random(f"{date.today().isoformat()}-{episode}-{theme}")
    page_files = []
    for i, panel in enumerate(panels, 1):
        print(f"[manga-stage] page:{i}/{len(panels)} 第{i}页出图中: {panel.get('scene','')[:60]}", flush=True)
        prompt = build_page_prompt(panel, theme, episode, i - 1,
                                   character, character2)
        refs = [str(x) for x in select_refs(
            character, scene=panel.get("scene", ""), outfit=panel.get("outfit", ""))]
        if character2:
            refs += [str(x) for x in select_refs(
                character2, scene=panel.get("scene", ""))]
        if refs:
            res = gen.generate_from_image(prompt, refs, strength=0.55)
        else:
            res = gen.generate(prompt)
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
                # 文字只在这里添加,严格等于 script 该页 dialogue;旁白保留在
                # script.json 的 narration 字段,不塞进对白框。
                print(f"[manga-stage] bubble:{i}/{len(panels)} 第{i}页加对白气泡", flush=True)
                br = execute_skill("manga_bubble_adder", timeout=60, image_path=str(raw),
                                   dialogues=[dialogue], text=dialogue,
                                   narration="", output_path=str(page))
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
        print(f"[manga-stage] page-done:{i}/{len(panels)} 第{i}格完成: {page}", flush=True)

    # 排版: manga_layout_editor skill,失败本地拼图
    safe_episode_title = re.sub(r'[\\/:*?"<>|]', "_", episode_title)
    sheet = out / f"{title}_第{episode:02d}话_{safe_episode_title}.png"
    try:
        print("[manga-stage] layout:start 排版拼图中", flush=True)
        lr = execute_skill("manga_layout_editor", timeout=60,
                           image_paths=[str(p) for p in page_files],
                           images=[str(p) for p in page_files],
                           title=f"{title} 第{episode}话 {episode_title}",
                           output_path=str(sheet))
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
        "episode_title": episode_title,
        "hook": hook,
        "last_dialogue": last_dialogue,
        "summary": summary,
        "previous": summary,
        "last_scenes": [p["scene"] for p in panels],
        "character": character.name,
        "character2": character2.name if character2 else "none",
        "updated": date.today().isoformat(),
    }
    state_f.parent.mkdir(parents=True, exist_ok=True)
    state_f.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "script.json").write_text(json.dumps(
        {"title": title, "episode": episode, "episode_title": episode_title,
         "theme": theme, "summary": summary, "hook": hook,
         "character": character.name,
         "character2": character2.name if character2 else "none",
         "last_dialogue": last_dialogue, "scenes": panels},
        ensure_ascii=False, indent=2), encoding="utf-8")
    # 运行日志新生成写新目录(计划任务 stdout 重定向不在此改,见报告)
    try:
        log_f = manga_log_file(character, root=ROOT)
        log_f.parent.mkdir(parents=True, exist_ok=True)
        with log_f.open("a", encoding="utf-8") as fh:
            fh.write(f"{date.today().isoformat()} episode={episode} "
                     f"theme={theme} character={character.name} "
                     f"character2={character2.name if character2 else 'none'} "
                     f"sheet={sheet}\n")
    except Exception as e:
        print(f"daily.log 写入失败(不影响出图): {e}")
    print(f"[manga-stage] done 流水线完成: {sheet}", flush=True)


def draw_bubble(src, text, dst, narration=""):
    """本地气泡兜底:文字与 script dialogue 一字不改,只换行不改字。"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(src).convert("RGB"); d = ImageDraw.Draw(im)
    font_size = max(28, im.width // 24)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", font_size)
    except Exception:
        font = ImageFont.load_default()

    def wrap(value, max_w):
        lines, line = [], ""
        for ch in str(value):
            if d.textlength(line + ch, font=font) <= max_w or not line:
                line += ch
            else:
                lines.append(line); line = ch
        if line:
            lines.append(line)
        return lines

    def box(value, top):
        lines = wrap(value, int(im.width * 0.62))
        tw = max(d.textlength(x, font=font) for x in lines)
        th = len(lines) * int(font_size * 1.35)
        pad = max(16, font_size // 2)
        w, h = int(tw + pad * 2), int(th + pad * 2)
        # 候选角落避开画面中央人物脸部区,选边缘/细节最少的一角。
        margin = max(18, im.width // 40)
        candidates = [(margin, margin), (im.width - w - margin, margin)] if top else [
            (margin, im.height - h - margin),
            (im.width - w - margin, im.height - h - margin)]
        gray = im.convert("L")
        def busyness(xy):
            crop = gray.crop((xy[0], xy[1], xy[0] + w, xy[1] + h)).resize((40, 24))
            px = list(crop.getdata()); mean = sum(px) / len(px)
            return sum(abs(x - mean) for x in px) / len(px)
        x, y = min(candidates, key=busyness)
        d.rounded_rectangle([x, y, x + w, y + h], 22, fill="white",
                            outline="black", width=3)
        for i, line in enumerate(lines):
            d.text((x + pad, y + pad + i * int(font_size * 1.35)), line,
                   fill="black", font=font)
        return [x, y, x + w, y + h]

    if narration:
        box(narration, top=False)
    if text:
        box(text, top=True)
    im.save(dst)

if __name__ == "__main__":
    main()
