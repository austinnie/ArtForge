#!/usr/bin/env python3
"""漫画自动流水线: manga_script_writer 写故事 -> 云端出图(女主+男主锁脸,漫画风)
-> manga_bubble_adder 气泡 -> manga_layout_editor 排版。每天 4 page,不生成 PDF。
用法: python scripts/heroine_manga.py --auto --pages 4 --character2 male
输出: output/characters/<character>/manga/<日期>/;状态/日志同目录上一级
      (story_state.json / daily.log),旧 output/manga/story_state.json 仅兼容读取。
"""
import argparse, json, random, re, shutil, sys, time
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


# --- 主题场景链 / 历史去重 -------------------------------------------------
_STAGE_DEFS = [
    ("骑行", ("骑行", "自行车", "单车"), [
        ("河边自行车道，两人并肩骑行出发，河面与绿树在旁", "河边自行车道与河面", "女主扶着车把回头微笑，男主骑在旁边指向前方", "沿河慢慢骑，风刚刚好。", "上午", "浅色针织衫配长裙"),
        ("河边弯道旁，两人推着自行车停下看路牌和远山", "河边弯道、路牌与远山", "女主指着路牌确认方向，男主扶车站在旁边", "下一站不远了，我们按这个方向走。", "下午", "浅色针织衫配长裙"),
        ("清晨河堤上，两人骑车返程，车篮里放着伴手礼", "清晨河堤与薄雾", "女主骑在前面回头，男主提着伴手礼跟上", "回去的路，好像比来时更短。", "清晨", "浅色针织衫配长裙"),
    ]),
    ("温泉", ("温泉", "足汤", "汤屋"), [
        ("温泉小镇入口，两人停好自行车走向木质汤屋招牌下", "温泉小镇街道与汤屋外观", "女主抬头看汤屋招牌，男主把车停稳走来", "到了，先在外面把气息放慢。", "黄昏", "浅色针织衫配长裙"),
        ("温泉旅馆休息区，两人穿整齐浴衣坐在窗边喝茶看庭院", "温泉旅馆休息区与日式庭院", "女主双手捧茶看庭院，男主坐在对面翻旅行册", "泡完坐一会儿，整个人都松下来了。", "夜晚", "整齐的浅色浴衣"),
        ("温泉小镇清晨街道，两人在足汤边并排坐着聊天", "温泉小镇街道与足汤", "女主把脚边毛巾叠好，男主指着远处山色", "清晨的小镇，比昨晚更安静。", "清晨", "整齐的浅色浴衣"),
    ]),
    ("酒店", ("酒店", "住宿", "旅馆入住", "入住"), [
        ("酒店大堂，两人拖着小行李在前台办理入住", "酒店大堂与前台", "女主接过房卡，男主站在旁边拿行李", "房间在楼上，先把行李放下。", "夜晚", "浅色针织衫配长裙"),
        ("酒店房间落地窗前，两人端着茶看夜景聊天", "酒店房间落地窗与城市夜景", "女主站在窗边指夜景，男主坐在桌边倒茶", "今天从河边骑到这里，刚刚好。", "夜晚", "整齐的家居服"),
        ("酒店餐厅清晨，两人坐在窗边吃早餐看旅行照片", "酒店餐厅与晨光窗边", "女主翻看手机里的骑行照片，男主把咖啡推到她面前", "吃完早餐，我们慢慢往回骑。", "清晨", "浅色针织衫配长裙"),
    ]),
]
_EXPLICIT_RE = re.compile(r"做爱|性爱|上床|高潮|裸体|裸|内衣|亲热|缠绵|房事")
# submit37:虚构人物+ALLOW_ART_NUDE=true 时艺术裸露词不算露骨,性行为词仍算
_EXPLICIT_RE_ART = re.compile(r"做爱|性爱|上床|高潮|亲热|缠绵|房事")

# --- 敏感过滤设置:读项目 config/settings.py(.env 由 settings 以项目根
# 绝对路径 load_dotenv,与 PWA 子进程/计划任务 cwd 无关) -------------------
def _load_safety_settings():
    """读 SAFE_MODE/ENABLE_SAFETY_CHECK/ALLOW_ART_NUDE;失败按默认安全值+警告。"""
    try:
        from config.settings import settings
        safe = bool(settings.safe_mode)
        check = bool(settings.enable_safety_check)
        nude = bool(settings.allow_art_nude)
        warning = ""
    except Exception as e:
        safe, check, nude = True, True, False
        warning = (f"敏感设置读取失败({type(e).__name__}: {e}),"
                   "按默认安全值 SAFE_MODE=true/ENABLE_SAFETY_CHECK=true/"
                   "ALLOW_ART_NUDE=false 处理")
    return {"safe_mode": safe, "enable_safety_check": check,
            "allow_art_nude": nude, "effective": bool(safe and check),
            "source": "config.settings (.env)", "warning": warning}

def _safety_blocked(text, real_person=True, allow_art=False):
    """现有 SafetyFilter 黑名单 + 漫画呈现层露骨词;返回是否命中。
    submit37:real_person 按人物 origin(任一真人即真人链路)。"""
    text = str(text or "")
    if not text:
        return False
    try:
        from core.safety import SafetyFilter
        ok, _reason = SafetyFilter().check(text, real_person=real_person)
        if not ok:
            return True
    except Exception as e:
        # submit33 fail-closed:过滤异常明确报错停止该次生成,不静默放行
        raise RuntimeError(
            f"安全过滤异常,停止该次生成(fail-closed): "
            f"{type(e).__name__}: {e}") from e
    _re = _EXPLICIT_RE_ART if (allow_art and not real_person) else _EXPLICIT_RE
    return bool(_re.search(text))

def _apply_safety_presentation(panels, title, episode_title, theme,
                               manual_beats, safety, solo=False,
                               lead_name="女主", real_person=True):
    """呈现层过滤:不删 beat;命中字段换成同 beat 的安全分镜字段。
    理解层(theme/beats 原文)不改;过滤关时原样返回。"""
    info = dict(safety)
    info.update({"hits": 0, "filtered_fields": [], "display_theme": theme,
                 "real_person": bool(real_person),
                 "chain": "真人链路" if real_person else "虚构链路"})
    _allow_art = bool(safety.get("allow_art_nude"))
    if not safety.get("effective"):
        return panels, title, episode_title, info
    safe_panels = (_beat_panels(manual_beats, len(panels), solo=solo,
                                lead_name=lead_name)
                   if manual_beats else [])
    fields = ("scene", "background", "action", "dialogue", "narration",
              "outfit")
    generic = {"scene": "日常场景，两人按计划推进这一段行程",
               "background": "日常场景环境", "action": "两人并肩行动聊天",
               "dialogue": "这一段慢慢走，刚刚好。", "narration": "",
               "outfit": "整齐的浅色日常服装"}
    out = []
    for i, panel in enumerate(panels):
        p = dict(panel)
        for f in fields:
            if _safety_blocked(p.get(f, ""), real_person, _allow_art):
                p[f] = (safe_panels[i].get(f) if i < len(safe_panels)
                        else generic[f])
                info["hits"] += 1
                info["filtered_fields"].append(f"page{i+1}.{f}")
        out.append(p)
    if _safety_blocked(title, real_person, _allow_art):
        title = _manual_episode_title(manual_beats) if manual_beats else "日常故事"
        info["hits"] += 1; info["filtered_fields"].append("title")
    if _safety_blocked(episode_title, real_person, _allow_art):
        episode_title = (_manual_episode_title(manual_beats)
                         if manual_beats else "日常故事")
        info["hits"] += 1; info["filtered_fields"].append("episode_title")
    if _safety_blocked(theme, real_person, _allow_art):
        info["display_theme"] = ("→".join(b["label"] for b in manual_beats)
                                 if manual_beats else "日常主题")
        info["hits"] += 1; info["filtered_fields"].append("theme")
    return out, title, episode_title, info

# --- 手动主题 beat:优先级最高,旧标题/钩子不得覆盖 -------------------------
def _beat_category(seg):
    if _EXPLICIT_RE.search(seg) or "亲密" in seg:
        return "hotel_intimate" if ("酒店" in seg or "房间" in seg or "住" in seg) else "intimate"
    if any(k in seg for k in ("游泳", "泳池", "下水", "戏水", "浮潜")):
        return "swimming"
    if any(k in seg for k in ("酒店", "旅馆", "民宿", "入住", "住宿")):
        return "hotel_checkin"
    if any(k in seg for k in ("图书馆", "书店", "看书", "借书")):
        return "library"
    if any(k in seg for k in ("咖啡", "茶馆", "奶茶")):
        return "cafe"
    if any(k in seg for k in ("温泉", "足汤", "汤屋")):
        return "onsen"
    if any(k in seg for k in ("骑行", "自行车", "单车")):
        return "cycling"
    if any(k in seg for k in ("吃饭", "餐厅", "晚餐", "午餐", "早餐", "美食")):
        return "meal"
    if any(k in seg for k in ("海边", "沙滩", "看海")):
        return "seaside"
    return "generic"

_BEAT_DEFS = {
    "swimming": ("河边游泳", ["游泳", "泳装", "河水", "下水", "水中", "泳池"]),
    "hotel_checkin": ("酒店入住", ["酒店", "入住", "大堂", "前台", "房卡", "行李"]),
    "hotel_intimate": ("酒店后续情节", ["酒店", "房间", "落地窗", "床", "窗边夜景"]),
    "intimate": ("后续情节", ["房间", "窗边", "休息"]),
    "library": ("图书馆", ["图书馆", "书架", "借书", "看书", "书本"]),
    "cafe": ("咖啡馆", ["咖啡馆", "咖啡", "窗边座位", "茶点"]),
    "onsen": ("温泉小镇", ["温泉", "足汤", "汤屋", "浴衣"]),
    "cycling": ("骑行", ["骑行", "自行车", "单车", "河堤"]),
    "meal": ("一起吃饭", ["餐厅", "餐桌", "吃饭", "菜肴", "晚餐", "早餐"]),
    "seaside": ("海边", ["海边", "沙滩", "海浪", "海岸"]),
}

def _manual_beats(theme):
    """手动主题拆有序必达 beat;露骨尾巴并入前一亲密 beat,不单独成格。"""
    raw = _clean(theme)
    if not raw:
        return []
    parts = [x.strip(" 。") for x in re.split(
        r"然后|接着|随后|最后|并且|再(?=去|到|一起)|，|,|；|;|、", raw) if x.strip(" 。")]
    beats = []
    for part in parts:
        cat = _beat_category(part)
        # “做的高潮迭起”这类露骨修饰没有新地点/动作,并入上一 beat
        if beats and _EXPLICIT_RE.search(part) and not any(
                k in part for k in ("酒店", "房间", "河边", "海边", "图书馆", "咖啡")):
            beats[-1]["source"] = beats[-1]["source"] + "，" + part
            continue
        label, keywords = _BEAT_DEFS.get(cat, (None, None))
        safe = part
        if cat == "generic":
            core = re.sub(r"^(一起|再一起|再|去|到|在)+", "", safe)[:14] or safe[:14]
            label = core
            keywords = [core] + [core[i:i+2] for i in range(0, max(0, len(core)-1), 2)]
        if cat == "swimming" and "河" not in part and "泳池" in part:
            label = "泳池游泳"
        beat = {"label": label, "category": cat, "source": safe,
                "keywords": list(dict.fromkeys(keywords))}
        if beats and beats[-1]["category"] == cat and cat != "generic":
            beats[-1]["source"] = beats[-1]["source"] + "，" + part
            continue
        beats.append(beat)
    return beats

def _allocate_beats(beats, pages):
    """每格分配 beat 列表;beat 多于页数时合并,少于页数时末格收尾延展。"""
    if not beats:
        return [[] for _ in range(pages)]
    if len(beats) >= pages:
        groups = []
        for i in range(pages):
            lo = i * len(beats) // pages
            hi = max(lo + 1, (i + 1) * len(beats) // pages)
            groups.append(beats[lo:hi])
        return groups
    groups = [[b] for b in beats]
    # 多出的格:先给最后一个 beat 做收尾延展(夜景/次日),再轮流给靠前 beat
    extra = pages - len(beats)
    order = [len(beats) - 1] + list(range(len(beats) - 1))
    inserts = []
    for i in range(extra):
        inserts.append(order[i % len(order)])
    # 按原顺序重组:每个 beat 的延展格紧跟其后
    result = []
    for idx, beat in enumerate(beats):
        result.append([beat])
        result += [[beat] for x in inserts if x == idx]
    return result[:pages]

def _beat_panel(beat, index, phase=0, solo=False, lead_name="女主"):
    cat = beat["category"]; label = beat["label"]
    templates = {
        "swimming": [
            ("河边浅水区，两人穿正常运动泳装在清澈河水中游泳，水花四溅，绿树与河岸在旁",
             "河边浅水区、河水与绿树河岸", "女主在水中向前游动回头微笑，男主在旁边游泳跟上",
             "河水比想象中清凉，我们游到前面那棵树。", "上午", "正常连体运动泳装加防晒外搭"),
            ("河边浅水区，两人游累了扶着岸边礁石休息聊天",
             "河边礁石、河水与树荫", "女主坐在浅水礁石边擦水珠，男主递上毛巾",
             "游完这一段，整个人都轻快了。", "中午", "正常连体运动泳装加防晒外搭")],
        "hotel_checkin": [
            ("酒店大堂前台，两人拖着行李办理入住，女主接过房卡",
             "酒店大堂、前台与行李", "女主接过房卡回头微笑，男主拖着行李站在旁边",
             "房间在楼上，先把行李放下休息。", "傍晚", "浅色针织衫配长裙"),
            ("酒店走廊，两人拖着行李走向房间门口",
             "酒店走廊与房门", "女主拿房卡开门，男主提着行李跟在后面",
             "到了，今天就在这里好好休息。", "傍晚", "浅色针织衫配长裙")],
        "hotel_intimate": [
            ("酒店房间内，落地窗边夜景，两人按手动主题推进酒店后续情节，床与行李在旁",
             "酒店房间内景、落地窗、床与行李", "两人在酒店房间窗边停留，推进手动主题的后续情节",
             "窗边的夜景，比照片里还安静。", "夜晚", "整齐的浅色家居服"),
            ("酒店房间清晨，阳光洒进落地窗，两人坐在窗边吃早餐看夜里拍的照片",
             "酒店房间落地窗与晨光、床与行李", "女主翻看照片，男主把咖啡推到她面前",
             "睡醒看窗外，今天慢慢来。", "清晨", "浅色家居服")],
        "intimate": [
            ("房间窗边，两人按手动主题推进后续情节，看夜景聊天",
             "窗边夜景与柔和灯光", "两人在窗边停留，推进手动主题的后续情节",
             "就这样坐一会儿，什么都不用赶。", "夜晚", "整齐的浅色家居服")],
        "library": [
            ("图书馆高大书架之间，两人一起找书，女主抽出一本书翻看",
             "图书馆书架与阅读桌", "女主翻开书页指给男主看，男主站在旁边认真听",
             "这本正好是我们要找的。", "上午", "浅色针织衫配长裙"),
            ("图书馆窗边阅读桌，两人并排看书做笔记",
             "图书馆窗边与书桌", "女主低头写笔记，男主把书推到她面前",
             "这一页写得真好，记下来。", "下午", "浅色针织衫配长裙")],
        "cafe": [
            ("咖啡馆窗边座位，两人端着咖啡和茶点聊天",
             "咖啡馆窗边、咖啡杯与茶点", "女主捧着咖啡微笑，男主指着窗外街景说话",
             "这家咖啡馆的窗边位置最好。", "下午", "浅色针织衫配长裙"),
            ("咖啡馆柜台前，两人挑选甜点准备带走",
             "咖啡馆柜台与甜点柜", "女主指着甜点柜挑选，男主端着咖啡站在旁边",
             "带一块回去，晚上慢慢吃。", "傍晚", "浅色针织衫配长裙")],
        "onsen": [
            ("温泉小镇街道，两人走向木质汤屋，休息区庭院在旁",
             "温泉小镇街道与汤屋外观", "女主抬头看汤屋，男主走在旁边",
             "到了，先在休息区把气息放慢。", "黄昏", "浅色针织衫配长裙")],
        "cycling": [
            ("河边自行车道，两人并肩骑行，河面与绿树在旁",
             "河边自行车道与河面", "女主扶着车把回头微笑，男主骑在旁边",
             "沿河慢慢骑，风刚刚好。", "上午", "浅色针织衫配长裙")],
        "meal": [
            ("温馨餐厅餐桌旁，两人一起吃饭聊天，菜肴摆在桌上",
             "餐厅餐桌与菜肴", "女主夹菜放到男主碗里，男主笑着道谢",
             "这道菜要趁热吃。", "傍晚", "浅色针织衫配长裙")],
        "seaside": [
            ("海边沙滩上，两人沿着海岸散步看海浪",
             "沙滩、海浪与海岸线", "女主指向远处海面，男主走在旁边",
             "海风一吹，烦恼都散了。", "下午", "浅色连衣裙加防晒外搭")],
    }
    options = templates.get(cat) or [
        (f"{label}，两人按计划推进这一段行程，周围环境清晰可见",
         f"{label}的场景环境", f"女主指向{label}的方向，男主站在旁边一起行动",
         f"这一段就按{label}来，慢慢走。", "白天", "浅色针织衫配长裙"),
        (f"{label}的安静角落，两人停下来休息聊天",
         f"{label}角落与柔和光线", "两人并排坐着，女主微笑说话",
         "休息一下，再继续下一段。", "黄昏", "浅色针织衫配长裙")]
    scene, background, action, dialogue, when, outfit = options[min(phase, len(options)-1)]
    cameras = ["远景建立镜头", "中景双人镜头", "近景双人互动", "中近景收尾镜头"]
    panel = {"scene": scene, "background": background, "action": action,
             "camera": cameras[min(index, 3)], "outfit": outfit, "time": when,
             "narration": "", "dialogue": dialogue, "stage": label,
             "beat": label, "beat_category": cat,
             "must_show": "、".join(beat["keywords"][:4])}
    if solo:
        for key in ("scene", "action", "camera"):
            panel[key] = re.sub(r"[，,]?男主[^，。；]*", "", panel[key])                 .replace("两人", lead_name).replace("女主", lead_name)                 .replace("双人镜头", "单人镜头").replace("双人互动", "单人近景")
    elif lead_name != "女主":
        panel["scene"] = panel["scene"].replace("女主", lead_name)
        panel["action"] = panel["action"].replace("女主", lead_name)
    return panel

def _beat_panels(beats, pages, solo=False, lead_name="女主"):
    groups = _allocate_beats(beats, pages)
    panels, seen = [], {}
    for i, group in enumerate(groups):
        beat = group[-1]
        phase = seen.get(beat["category"], 0)
        seen[beat["category"]] = phase + 1
        panel = _beat_panel(beat, i, phase, solo, lead_name)
        if len(group) > 1:
            panel["scene"] = "→".join(b["label"] for b in group) + "：" + panel["scene"]
            panel["beat"] = "→".join(b["label"] for b in group)
            panel["must_show"] = "、".join(
                k for b in group for k in b["keywords"][:3])
        panels.append(panel)
    return panels

def _validate_beat_coverage(panels, beats, pages):
    """逐格校验必达 beat;返回 (是否全覆盖, 明细列表)。"""
    groups = _allocate_beats(beats, pages)
    details, ok_all = [], True
    for i, group in enumerate(groups):
        panel = panels[i] if i < len(panels) else {}
        text = " ".join(str(panel.get(k, "")) for k in
                        ("scene", "background", "action", "dialogue", "narration"))
        for beat in group:
            hit = [k for k in beat["keywords"] if k and k in text]
            ok = bool(hit)
            ok_all = ok_all and ok
            details.append({"page": i + 1, "beat": beat["label"],
                            "ok": ok, "hit": hit[:3]})
    return ok_all, details

def _manual_episode_title(beats):
    labels = [b["label"] for b in beats]
    cats = [b["category"] for b in beats]
    if "swimming" in cats and any(c.startswith("hotel") for c in cats):
        return "河边游泳与酒店之夜"
    if len(labels) >= 2:
        return f"{labels[0]}到{labels[-1]}"[:24]
    return labels[0] if labels else "日常故事"


def _sanitize_stage(text):
    text = _clean(text)
    text = re.sub(r"^(一起|再一起|再|然后|接着|随后|最后|去|到)+", "", text)
    if _EXPLICIT_RE.search(text):
        if "酒店" in text or "住" in text:
            return "酒店"
        text = _EXPLICIT_RE.sub("", text)
    return text.strip(" ，。；、")

def _scene_chain(title="", theme=""):
    """从标题/主题提取有序场景链；只在有顺序标记或多个已知场景时强制推进。"""
    title = _clean(title); theme = _clean(theme)
    found = []
    for name, keys, _ in _STAGE_DEFS:
        pos = min([title.find(k) for k in keys if k in title] or [10**9])
        if pos < 10**9:
            found.append((pos, name))
    chain = [name for _, name in sorted(found)]
    if theme and any(k in theme for _, keys, _ in _STAGE_DEFS for k in keys):
        stage = next(name for name, keys, _ in _STAGE_DEFS if any(k in theme for k in keys))
        if stage not in chain:
            chain.insert(0, stage)
    if len(chain) >= 2:
        return chain
    if re.search(r"然后|接着|随后|最后|，|,|；|;", title):
        parts = re.split(r"然后|接着|随后|最后|，|,|；|;|、", title)
        segs = []
        for part in parts:
            seg = _sanitize_stage(part)
            if len(seg) >= 2 and seg not in segs:
                # 已知场景归一化
                seg = next((name for name, keys, _ in _STAGE_DEFS
                            if any(k in seg for k in keys)), seg[:12])
                if seg not in segs:
                    segs.append(seg)
        if len(segs) >= 2:
            return segs
    return chain or ([theme] if theme else [])

def _history_entries(prev):
    entries = []
    if isinstance(prev, dict):
        for item in prev.get("history") or []:
            if isinstance(item, dict):
                entries.append(item)
        if prev.get("episode") and not any(
                e.get("episode") == prev.get("episode") for e in entries):
            entries.append({k: prev.get(k) for k in (
                "episode", "title", "theme", "episode_title", "summary",
                "hook", "last_dialogue", "last_scenes", "chain")})
    return entries[-8:]

def _recent_texts(prev):
    scenes, dialogues = [], []
    for e in _history_entries(prev):
        scenes += list(e.get("scenes") or e.get("last_scenes") or [])
        dialogues += list(e.get("dialogues") or [])
        if e.get("last_dialogue"):
            dialogues.append(e["last_dialogue"])
        if e.get("hook"):
            dialogues.append(e["hook"])
    return scenes, dialogues

def _similarity(a, b):
    def grams(x):
        x = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", str(x or ""))
        return {x[i:i+2] for i in range(max(0, len(x)-1))} or ({x} if x else set())
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0

def _stage_panel(stage, index, variant=0, solo=False, lead_name="女主", phase=0):
    cameras = ["远景建立镜头", "中景双人镜头", "近景双人互动", "中近景收尾镜头"]
    definition = next((d for d in _STAGE_DEFS if d[0] == stage), None)
    if definition:
        variants = definition[2]
        scene, background, action, dialogue, when, outfit = variants[
            min(phase, len(variants) - 1)]
        if variant % 2 == 1 and phase == 0:
            alt = {"骑行": "今天换一条河边路，看看新风景。",
                   "温泉": "这次在休息区多坐一会儿，慢慢聊。",
                   "酒店": "窗边的夜景，比照片里还安静。"}
            dialogue = alt.get(stage, dialogue)
            action = action + "，两人相视一笑"
    else:
        beats = [
            (f"{stage}入口，两人停下确认去向", f"{stage}入口与远景",
             "女主指向前方，男主站在旁边确认方向", f"先到{stage}看看，慢慢来。", "上午"),
            (f"{stage}里面，两人边走边看周围细节", f"{stage}内部与柔和光线",
             "女主指着眼前细节说明，男主认真听着", "这里和想象中不太一样。", "下午"),
            (f"{stage}安静角落，两人坐下休息聊天", f"{stage}角落与窗边光线",
             "两人并排坐着，女主端着茶微笑", "休息一下，再决定下一站。", "黄昏"),
            (f"{stage}出口外，两人回望并约定下一步", f"{stage}出口与傍晚天空",
             "两人并肩回望，女主指向下一站方向", "下一站，我们一起去。", "黄昏"),
        ]
        scene, background, action, dialogue, when = beats[min(phase, len(beats)-1)]
        if variant % 2 == 1:
            dialogue = f"{stage}的这一段，和上次感觉不一样。"
        outfit = "浅色针织衫配长裙"
    panel = {"scene": scene, "background": background, "action": action,
             "camera": cameras[(min(index, 3) + variant) % len(cameras)],
             "outfit": outfit, "time": when,
             "narration": "", "dialogue": dialogue, "stage": stage}
    if solo:
        for key in ("scene", "action", "camera"):
            text = re.sub(r"[，,]?男主[^，。；]*", "", panel[key])
            panel[key] = text.replace("两人", lead_name).replace("女主", lead_name) \
                .replace("双人镜头", "单人镜头").replace("双人互动", "单人近景")
    elif lead_name != "女主":
        panel["scene"] = panel["scene"].replace("女主", lead_name)
        panel["action"] = panel["action"].replace("女主", lead_name)
    return panel

def _chain_panels(chain, pages, variant=0, solo=False, lead_name="女主"):
    if not chain:
        return []
    # 每阶段至少一页；多出的页优先给靠前阶段形成出发->到达的推进，
    # 页数少于阶段时把后段合并到最后一页的 stage 标注中。
    if pages >= len(chain):
        counts = [1] * len(chain)
        for i in range(pages - len(chain)):
            counts[i % len(chain)] += 1
        stages = []
        for stage, count in zip(chain, counts):
            stages += [(stage, phase) for phase in range(count)]
    else:
        stages = []
        for i in range(pages):
            lo = i * len(chain) // pages
            hi = max(lo + 1, (i + 1) * len(chain) // pages)
            stages.append(("→".join(chain[lo:hi]), 0))
    panels = []
    for i, (stage, phase) in enumerate(stages[:pages]):
        if "→" in stage:
            panel = _stage_panel(stage.split("→")[-1], i, variant, solo, lead_name)
            panel["scene"] = f"从{stage.replace('→', '一路到')}，两人完成这一段行程"
            panel["stage"] = stage
        else:
            panel = _stage_panel(stage, i, variant, solo, lead_name, phase)
        panels.append(panel)
    return panels

def _effective_chain(title, theme, prev):
    chain = _scene_chain(title, theme)
    if len(chain) < 2:
        return chain, False
    recent_scenes, _ = _recent_texts(prev)
    prev_text = " ".join(recent_scenes[-4:])
    covered = sum(1 for stage in chain if stage in prev_text)
    same_story = any(e.get("title") == title or e.get("theme") == theme
                     for e in _history_entries(prev))
    if same_story and covered >= min(2, len(chain)) and chain[-1] in prev_text:
        # 上一话已走完场景链：本话写次日后续，不从头重演。
        return ["酒店", "温泉", "骑行"], True
    return chain, False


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
    scene_bits = [_cap_complete(_strip_quotes(p.get("scene", "")), 42).rstrip("。")
                  for p in panels if p.get("scene")]
    if scene_bits:
        parts.append("场景推进：" + "→".join(scene_bits))
    dialogues = [p.get("dialogue", "") for p in panels if p.get("dialogue")]
    if dialogues:
        parts.append("对白：" + "／".join(dialogues))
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
    recent_scenes, recent_dialogues = _recent_texts(prev)
    if recent_scenes:
        parts.append("最近几话已用场景（本话禁止重复）：" +
                     "；".join(recent_scenes[-8:]))
    if recent_dialogues:
        parts.append("最近几话已用对白（本话禁止重复）：" +
                     "；".join(recent_dialogues[-8:]))
    return "。".join(parts) + ("。" if parts else "")


def _theme_from_hook(prev, requested=""):
    if requested:
        return requested
    hook = _previous_brief(prev)
    if "老宅" in hook or "第七口井" in hook or "井边" in hook:
        return "老宅后院"
    return choose_theme(prev)


def _episode_title(theme, panels, hook="", title="", prev=None):
    text = hook + " ".join(p.get("scene", "") + p.get("dialogue", "") for p in panels)
    chain, aftermath = _effective_chain(title, theme, prev or {})
    if len(chain) >= 2:
        if aftermath:
            return "温泉小镇的清晨"
        return f"{chain[0]}到{chain[-1]}"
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


def fallback_panels(theme, prev, pages, solo=False, lead_name="女主",
                    title="", episode=1, run_seed=0, manual_beats=None):
    """回退分镜:手动主题按 beat 确定性构造;否则按标题场景链推进。"""
    if manual_beats:
        return _beat_panels(manual_beats, pages, solo=solo, lead_name=lead_name)
    chain, aftermath = _effective_chain(title, theme, prev)
    same_count = sum(1 for e in _history_entries(prev)
                     if e.get("title") == title or e.get("theme") == theme)
    # episode 保证同日连续生成也换变体;run_seed 保证同话重跑也不完全相同。
    # 同一故事第几次生成决定变体;run_seed 奇偶保证同日重跑对白/镜头也变。
    variant = same_count + (int(run_seed or 0) % 2)
    if aftermath:
        beats = [
            ("酒店餐厅清晨，两人坐在窗边吃早餐看旅行照片", "酒店餐厅与晨光窗边",
             "女主翻看骑行照片，男主把咖啡推到她面前", "吃完早餐，我们慢慢往回骑。", "清晨", "酒店"),
            ("温泉小镇上午街道，两人买伴手礼后在足汤边休息", "温泉小镇街道与足汤",
             "女主提着伴手礼坐下，男主指着远处山色", "带一点小镇的味道回去。", "上午", "温泉"),
            ("河堤午后，两人骑车返程，车篮里放着伴手礼", "河堤与午后阳光",
             "女主骑在前面回头，男主跟在旁边", "回去的路，好像比来时更短。", "下午", "骑行"),
            ("河边夕阳下，两人停下车约定下一次旅行", "河边夕阳与自行车",
             "两人并肩看夕阳，女主指向远方", "下一次，我们去看海边日出。", "黄昏", "骑行"),
        ]
        panels = []
        for i in range(pages):
            scene, background, action, dialogue, when, stage = beats[i % len(beats)]
            panel = {"scene": scene, "background": background, "action": action,
                     "camera": ["远景建立镜头", "中景双人镜头", "近景双人互动",
                                "中近景收尾镜头"][i % 4],
                     "outfit": "浅色针织衫配长裙", "time": when,
                     "narration": "", "dialogue": dialogue, "stage": stage}
            if solo:
                for key in ("scene", "action", "camera"):
                    text = re.sub(r"[，,]?男主[^，。；]*", "", panel[key])
                    panel[key] = text.replace("两人", lead_name).replace(
                        "女主", lead_name).replace("双人镜头", "单人镜头").replace(
                        "双人互动", "单人近景")
            panels.append(panel)
        return panels
    if len(chain) >= 2:
        return _chain_panels(chain, pages, variant=variant, solo=solo,
                             lead_name=lead_name)
    # 单主题:仍按话数轮换动作/对白,避免固定模板
    stage = chain[0] if chain else theme
    return [_stage_panel(stage, i, variant=variant + i, solo=solo,
                         lead_name=lead_name, phase=i) for i in range(pages)]

def _dialogue_text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("text") or value.get("dialogue") or "").strip()
    if isinstance(value, list):
        return " ".join(_dialogue_text(v) for v in value if _dialogue_text(v)).strip()
    return ""


def parse_script_result(result, theme, prev, pages, solo=False, lead_name="女主",
                        title="", episode=1, run_seed=0, manual_beats=None):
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
    if panels:
        # 结构化 panel 的对白/旁白不在 scene 正文里,重拆后必须按序合并回来,
        # 否则 dialogue 全空、summary/hook 丢失,下一话无从去重。
        dict_items = [x for x in raw_panels if isinstance(x, dict)] \
            if isinstance(raw_panels, list) else []
        for panel, item in zip(panels, dict_items):
            dialogue = _dialogue_text(item.get("dialogue") or item.get("text"))
            if dialogue and not panel.get("dialogue"):
                panel["dialogue"] = dialogue
            if item.get("narration") and not panel.get("narration"):
                panel["narration"] = str(item["narration"])
            for field in ("background", "action", "camera", "outfit", "time"):
                value = str(item.get(field) or "").strip()
                if value and not any(bad in value for bad in GENERIC_BAD):
                    panel[field] = value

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
        for panel in fallback_panels(theme, prev, pages, solo=solo, lead_name=lead_name, title=title, episode=episode, run_seed=run_seed, manual_beats=manual_beats):
            if len(panels) >= pages:
                break
            key = (panel["scene"], panel["dialogue"])
            if key not in seen:
                seen.add(key)
                panels.append(panel)
    panels = panels[:pages]
    if manual_beats:
        groups = _allocate_beats(manual_beats, pages)
        for i, panel in enumerate(panels):
            group = groups[i] if i < len(groups) else []
            if group:
                panel["beat"] = "→".join(b["label"] for b in group)
                panel["stage"] = panel["beat"]
                panel["must_show"] = "、".join(
                    k for b in group for k in b["keywords"][:3])
        title = script.get("title") if isinstance(script, dict) else ""
        episode_title = script.get("episode_title") if isinstance(script, dict) else ""
        return panels, title or "", episode_title or ""
    # 主题推进 + 历史去重门:LLM/模板任一来源都必须过这一关。
    chain, _aftermath = _effective_chain(title, theme, prev)
    fallback = fallback_panels(theme, prev, pages, solo=solo,
                               lead_name=lead_name, title=title,
                               episode=episode, run_seed=run_seed)
    recent_scenes, recent_dialogues = _recent_texts(prev)
    used_dialogues = set()
    for i, panel in enumerate(panels):
        fb = fallback[i] if i < len(fallback) else {}
        panel_text = " ".join(str(panel.get(k, "")) for k in
                              ("scene", "background", "action"))
        stage_ok = True
        if len(chain) >= 2 and fb.get("stage"):
            stage_ok = fb["stage"].split("→")[-1] in panel_text
        scene_dup = any(_similarity(panel.get("scene", ""), old) >= 0.58
                        for old in recent_scenes)
        if not stage_ok or scene_dup:
            print(f"[manga-stage] script:repair 第{i+1}页"
                  f"{'未推进到'+str(fb.get('stage')) if not stage_ok else '与最近话场景重复'}"
                  f",换场景链分镜", flush=True)
            panels[i] = dict(fb)
            panel = panels[i]
        if fb.get("stage"):
            panel["stage"] = fb["stage"]
        dialogue = panel.get("dialogue", "")
        if (not dialogue or dialogue in recent_dialogues
                or dialogue in used_dialogues):
            if fb.get("dialogue") and fb["dialogue"] not in recent_dialogues \
                    and fb["dialogue"] not in used_dialogues:
                panel["dialogue"] = fb["dialogue"]
            else:
                panel["dialogue"] = f"这一段路，我们慢慢走，{i+1}页也有新风景。"
        used_dialogues.add(panel["dialogue"])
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
    must = panel.get("must_show") or ""
    beat_label = panel.get("beat") or panel.get("stage") or ""
    extra = (f"本格必达情节:{beat_label},画面必须明确出现:{must}。"
             f"单幅完整场景,第{episode}话第{index + 1}页,{scene},"
             f"背景:{background},动作严格按本页:{action},镜头:{camera},"
             f"时间:{when},不要瑜伽姿势,不要多格拼图,{NO_TEXT}")
    outfit2 = character2.default_outfit if character2 else ""
    prompt = build_duo_prompt(character, character2, scene=scene,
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
    manual_theme = _clean(args.theme)
    manual_beats = _manual_beats(manual_theme) if manual_theme else []
    theme = manual_theme if manual_theme else _theme_from_hook(prev, "")
    previous = _previous_brief(prev)
    if manual_beats:
        # 手动主题优先级最高:上一话只作背景,不得覆盖/稀释必达 beat。
        previous = ("【背景,不得覆盖手动主题】" + previous) if previous else ""
        title_hint = _clean(args.title)  # 系列名只认用户本次填写,不沿用旧标题
    else:
        title_hint = args.title or prev.get("title") or ""
    # 每次生成独立种子:同日多次生成也推进,不按日期固定。
    run_seed = (time.time_ns() // 1_000_000) + episode * 7919
    safety = _load_safety_settings()
    # submit37:主角+第二人物任一真人来源即真人链路
    _manga_real = bool(getattr(character, "real_person", True)
                       or (character2 is not None
                           and getattr(character2, "real_person", True)))
    try:
        from core.safety import characters_chain_label as _ccl
        safety["character_chain"] = _ccl(
            character.name, character2.name if character2 else "none")
    except Exception:
        safety["character_chain"] = (
            f"{character.name}={'real' if _manga_real else 'fictional'}")
    safety["real_person"] = _manga_real
    safety["chain"] = "真人链路" if _manga_real else "虚构链路"
    print(f"[manga-stage] safety: SAFE_MODE={str(safety['safe_mode']).lower()} "
          f"ENABLE_SAFETY_CHECK={str(safety['enable_safety_check']).lower()} "
          f"ALLOW_ART_NUDE={str(safety['allow_art_nude']).lower()} "
          f"过滤={'生效' if safety['effective'] else '未生效'} "
          f"{safety['character_chain']}"
          + (f" 警告:{safety['warning']}" if safety["warning"] else ""),
          flush=True)
    beat_text = "→".join(b["label"] for b in manual_beats)
    print(f"[manga-stage] script:start 第{episode}话,本话主题: {theme}"
          + (f",手动必达beat: {beat_text}" if manual_beats else ",留空续写")
          + f",上一话背景: {previous or '(无)'}", flush=True)

    def _call_writer(repair_note=""):
        return execute_skill(
            "manga_script_writer", timeout=75, genre="日常", theme=theme,
            pages=args.pages,
            characters=(lead_name if solo else f"{lead_name},{character2.label}"),
            setting=theme, previous=previous,
            episode=episode, title=title_hint, run_seed=run_seed,
            manual_theme=theme if manual_beats else "",
            manual_beats=manual_beats, repair_note=repair_note,
            safety_filter_effective=safety["effective"],
            safety_settings=safety)

    try:
        result = _call_writer()
    except Exception as e:
        print(f"编剧调用异常: {type(e).__name__}: {e}")
        result = {"status": "error", "error": str(e)}
    panels, script_title, script_episode_title = parse_script_result(
        result, theme, prev, args.pages, solo=solo, lead_name=lead_name,
        title=title_hint, episode=episode, run_seed=run_seed,
        manual_beats=manual_beats or None)
    beat_coverage = []
    if manual_beats:
        ok, beat_coverage = _validate_beat_coverage(panels, manual_beats, args.pages)
        print(f"[manga-stage] script:beat-check 覆盖={'通过' if ok else '未通过'} "
              f"{beat_coverage}", flush=True)
        if not ok:
            missing = "、".join(d["beat"] for d in beat_coverage if not d["ok"])
            print(f"[manga-stage] script:beat-rewrite 未覆盖:{missing},编剧重写一次",
                  flush=True)
            try:
                result2 = _call_writer(
                    repair_note=f"上一版未覆盖必达情节:{missing}。"
                                f"必须按 beat 顺序逐格写:{beat_text},"
                                "每格场景/动作必须明确出现对应地点与动作。")
                panels2, st2, et2 = parse_script_result(
                    result2, theme, prev, args.pages, solo=solo,
                    lead_name=lead_name, title=title_hint, episode=episode,
                    run_seed=run_seed, manual_beats=manual_beats)
                ok2, cov2 = _validate_beat_coverage(
                    panels2, manual_beats, args.pages)
                print(f"[manga-stage] script:beat-check2 覆盖="
                      f"{'通过' if ok2 else '未通过'} {cov2}", flush=True)
                if ok2:
                    panels, script_title, script_episode_title = panels2, st2, et2
                    beat_coverage = cov2
                    ok = True
            except Exception as e:
                print(f"编剧重写异常: {type(e).__name__}: {e}")
            if not ok:
                print("[manga-stage] script:beat-local 重写仍未覆盖,"
                      "用确定性本地 beat 分镜", flush=True)
                panels = _beat_panels(manual_beats, args.pages, solo=solo,
                                      lead_name=lead_name)
                ok, beat_coverage = _validate_beat_coverage(
                    panels, manual_beats, args.pages)
                print(f"[manga-stage] script:beat-check-local 覆盖="
                      f"{'通过' if ok else '未通过'} {beat_coverage}", flush=True)
    if manual_beats:
        episode_title = _manual_episode_title(manual_beats)
        title = title_hint if title_hint else episode_title
    else:
        title = title_hint or script_title or f"日常{theme}故事"
        episode_title = None
    panels, title, episode_title, safety_info = _apply_safety_presentation(
        panels, title, episode_title, theme, manual_beats, safety,
        solo=solo, lead_name=lead_name, real_person=_manga_real)
    print(f"[manga-stage] safety:apply 过滤="
          f"{'生效' if safety_info['effective'] else '未生效'} "
          f"命中={safety_info['hits']} 字段={safety_info['filtered_fields']}",
          flush=True)
    summary, hook, last_dialogue = _build_summary(episode, theme, panels)
    if not manual_beats:
        episode_title = _episode_title(theme, panels, hook, title_hint, prev) if len(_scene_chain(title_hint, theme)) >= 2 else (script_episode_title or _episode_title(theme, panels, hook, title_hint, prev))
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
    rng = random.Random(run_seed)
    page_files = []
    for i, panel in enumerate(panels, 1):
        print(f"[manga-stage] page:{i}/{len(panels)} 第{i}页出图中: {panel.get('scene','')[:60]}", flush=True)
        prompt = build_page_prompt(panel, theme, episode, i - 1,
                                   character, character2)
        if safety_info["effective"] and _safety_blocked(
                prompt, _manga_real, bool(safety.get("allow_art_nude"))):
            _re = (_EXPLICIT_RE_ART if (safety.get("allow_art_nude")
                    and not _manga_real) else _EXPLICIT_RE)
            prompt = _re.sub("后续情节", prompt)
            safety_info["hits"] += 1
            safety_info["filtered_fields"].append(f"page{i}.prompt")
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

    chain = [b["label"] for b in manual_beats] if manual_beats else \
        _effective_chain(title_hint, theme, prev)[0]
    history = _history_entries(prev)
    history.append({
        "episode": episode, "title": title, "theme": theme,
        "episode_title": episode_title, "summary": summary, "hook": hook,
        "last_dialogue": last_dialogue, "chain": chain,
        "manual_theme": theme if manual_beats else "",
        "beats": manual_beats, "beat_coverage": beat_coverage,
        "safety": safety_info,
        "scenes": [p["scene"] for p in panels],
        "dialogues": [p.get("dialogue", "") for p in panels],
        "run_seed": run_seed,
    })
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
        "last_dialogues": [p.get("dialogue", "") for p in panels],
        "chain": chain,
        "manual_theme": theme if manual_beats else "",
        "beats": manual_beats, "beat_coverage": beat_coverage,
        "safety": safety_info,
        "run_seed": run_seed,
        "history": history[-8:],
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
         "last_dialogue": last_dialogue, "chain": chain,
         "manual_theme": theme if manual_beats else "",
         "beats": manual_beats, "beat_coverage": beat_coverage,
        "safety": safety_info,
         "run_seed": run_seed, "scenes": panels},
        ensure_ascii=False, indent=2), encoding="utf-8")
    # 运行日志新生成写新目录(计划任务 stdout 重定向不在此改,见报告)
    try:
        log_f = manga_log_file(character, root=ROOT)
        log_f.parent.mkdir(parents=True, exist_ok=True)
        with log_f.open("a", encoding="utf-8") as fh:
            fh.write(f"{date.today().isoformat()} episode={episode} "
                     f"theme={theme} character={character.name} "
                     f"character2={character2.name if character2 else 'none'} "
                     f"safety_effective={safety_info['effective']} "
                     f"safety_hits={safety_info['hits']} sheet={sheet}\n")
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
