# scripts/love_letter.py
"""
本地情书生成器（固定开头 + 六类素材组合 + 尺度控制）
不做连载、不推送、不上传，只落盘 txt。

用法:
  python scripts/love_letter.py
  python scripts/love_letter.py --tone 撒娇 --length 500
  python scripts/love_letter.py --me 小满 --you 阿哲 --count 3
  python scripts/love_letter.py --intimacy-level low
  python scripts/love_letter.py --intimacy-level high --allow-explicit
  python scripts/love_letter.py --seed 20270101
"""
from __future__ import annotations
import argparse, json, random, re, urllib.request
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = PROJECT_ROOT / "output" / "love_letters"

# ---------- 固定开头 ----------
OPENING = "我是{me}，{you}我爱你，真的很爱你。"
DEFAULT_ME, DEFAULT_YOU = "王可欣", "聂桑"

# ---------- 人设锚 ----------
PERSONA = """固定人设（每封都必须遵守，不要写崩）：
- 叙述者：女生，黏人但懂事，爱撒娇也讲道理，说话口语化
- 爱人：男性，话少、行动派、沉稳温柔，不说甜言蜜语但细节到位
- 关系：确定在一起，稳定，不出现分手、争吵、第三者、背叛
- 语气：亲密，有很多性爱场景描写"""

# ---------- 六类内容池 ----------

EMOTIONS = [
    ("有点委屈", "今天被小事绊了一下、心里堵、想找你说话、又怕你忙"),
    ("特别开心", "今天遇到好事、第一个想告诉你、笑着笑着就想到你"),
    ("有点累", "忙了一整天、腿酸、只想靠着你、什么都不说"),
    ("突然想你", "没来由的、走着走着就想起你、心里软了一下"),
    ("有点小骄傲", "今天做成了一件事、想被你夸、想听你说我真棒"),
    ("有点不安", "心里毛毛的、说不清为什么、只想听你说没事有你在"),
    ("很踏实", "今天一切顺利、想到你就安心、觉得日子有盼头"),
    ("有点馋你", "不是饿、是想你、想被你抱着、想黏着你"),
    ("肉体上馋你", "想被爱，被插入，被性交，激烈的吻，强烈的性爱，口交，乳交，从后面插入"),
]

ACTIONS = [
    ("去超市买了菜", "推着车、挑了你爱吃的、结账时想起你提东西的样子"),
    ("收拾了房间", "换了床单、擦桌子、把你送的东西摆回原位"),
    ("加了个班", "对着电脑、眼睛酸、下班路上路灯很亮、想快点回家"),
    ("去散了步", "晚风很轻、路过公园、看到一对老人牵手、想起我们"),
    ("看了本书", "翻了几页、看到一句话、第一反应是想念给你听"),
    ("洗了衣服", "晾衣服的时候、想起你总说我晾得不整齐"),
    ("给花浇了水", "窗台那盆、你上次说该换盆了、我记着呢"),
    ("发了会儿呆", "坐在窗边、什么都没做、脑子里全是你"),
]

FOODS = [
    ("煮了一碗面", "加了蛋、热气糊了眼镜、想起你煮面总多放一勺汤"),
    ("点了一份外卖", "拆开盒子、味道一般、想如果你在就会说换一家"),
    ("吃了顿好的", "和朋友一起、菜很香、吃到一半想打包给你"),
    ("喝了杯热奶茶", "捧在手里、暖、想起你总说少喝甜的"),
    ("啃了个苹果", "脆的、汁水溅到手上、想起你削苹果皮不断"),
    ("做了顿简单的饭", "一菜一汤、摆了两副碗筷、又收回去一副"),
    ("吃了你爱的那家", "路过就进去了、味道没变、座位空着半边"),
    ("半夜饿了", "翻冰箱、找到你上次留的零食、舍不得吃完"),
]

MOMENTS = [
    ("清晨", "闹钟响之前就醒了、窗外有鸟叫、想赖一会儿"),
    ("午后", "阳光斜进来、有点困、想靠着你打个盹"),
    ("傍晚", "天慢慢暗下来、灯一盏盏亮、想和你一起看"),
    ("深夜", "周围都安静了、只剩手机屏幕的光、想给你发消息"),
    ("周末", "不用早起、慢悠悠的、想和你一起浪费一天"),
    ("雨天", "雨打在窗上、屋里潮潮的、想和你窝在沙发里"),
    ("晴天", "风是暖的、晒得人懒懒的、想牵你出门走走"),
    ("起风的夜", "风有点凉、裹紧外套、想被你搂着走"),
]

# 前4条 low 档可用；全部 mid/high 可用
#INTIMACY = [
#    ("你正牵着我的手", "十指扣住、掌心发热、走路时轻轻晃、舍不得松开"),
#    ("我正靠在你肩上", "头一歪就靠上去、你肩膀很稳、闻到你身上的味道、不想动"),
#    ("你正摸着我的头", "手掌覆上来、慢慢揉、我眯起眼、像被宠着的小孩"),
#    ("你正抱着我", "手臂收紧、靠在你胸口、听心跳、整个人安静下来"),
#    ("你正吻我额头", "很轻、停一下、像在珍惜、我闭着眼不敢动"),
#    ("你正吻我嘴唇", "先看我一眼、靠近、心跳加快、呼吸乱了一拍"),
#    ("我正窝在你怀里看电影", "你手臂环着我、我缩在你身边、屏幕的光落在你脸上"),
#    ("我们正同床而眠", "你把我往怀里带、被子拉好、听着你的呼吸、夜还长"),
#    ("你正替我擦头发", "毛巾覆上来、动作很轻、我低着头、耳朵有点热"),
#    ("你正从背后抱住我", "下巴搁在我肩上、声音就在耳边、我手里的动作停了一下"),
#    ("你正从背后插入我的阴道", "双手抓我的奶子，大大的阴茎深深的插入阴道"),
#    ("你正从前面插入我的小穴", "双手抓我的奶子，抚摸着臀部"),
#    ("你正舌头舔着小穴和阴唇", "手指深入小穴"),    
#    ("你正用震动器不断刺激外阴，放在小穴里", "阴茎滑进阴道"),   
#    ("含着你的阴茎", "做口交、手抓着阴茎，嘴巴舔着阴茎，嘴巴包住阴茎，伸手摸、脸红红的"),      
#]


INTIMACY = [
    ("你正吻我额头", "很轻、停一下、像在珍惜、我闭着眼不敢动"),
    ("我们正同床而眠", "你把我往怀里带、被子拉好、听着你的呼吸、夜还长"),
    ("你正从背后插入我的阴道", "双手抓我的奶子，大大的阴茎深深的插入阴道"),
    ("你正从前面插入我的小穴", "双手抓我的奶子，抚摸着臀部"),
    ("你正舌头舔着小穴和阴唇", "手指深入小穴"),    
    ("你正用震动器不断刺激外阴，放在小穴里", "阴茎滑进阴道"),   
    ("含着你的阴茎", "做口交、手抓着阴茎，嘴巴舔着阴茎，嘴巴包住阴茎，伸手摸、脸红红的"),      
]


LONGING = [
    ("分开后反复想起", "明明才见过、还是想、细节一遍遍回放、越想越清楚"),
    ("数着见面的日子", "日历上画圈、一天天数、越临近越坐不住"),
    ("习惯性想他", "看到什么第一反应是告诉你、话到嘴边才想起你不在"),
    ("睡前想他", "关了灯、脑子里全是你的样子、翻来覆去、想听你的声音"),
    ("闻到相似的味道", "路过那家店、闻到熟悉的味、脚步停了一下、想起你"),
    ("听到相似的歌", "旋律一响、就想起那天、你在我旁边、什么都没说"),
    ("反复看聊天记录", "往上翻、看到那句、又笑了一下、舍不得退出"),
    ("梦到你", "醒来还记得、梦里你还在、伸手摸旁边是空的、有点失落"),
  
]

# ---------- Prompt 模板 ----------
PROMPT_BASE = """你是一位擅长写中文情书的作者。请写一封{tone}风格的情书，约{length}字。

{persona}

开头必须一字不差地用这句话：
{opening}

这封信的素材（自然融入，不要逐条罗列，不要写成清单）：
- 时间/氛围：{moment}（{moment_detail}）
- 我今天的情绪：{emotion}（{emotion_detail}）
- 我今天做的事：{action}（{action_detail}）
- 我今天吃的：{food}（{food_detail}）
- 此刻正在发生的亲密：{intimacy}（{intimacy_detail}）
- 念念不忘：{longing}（{longing_detail}）

段落骨架（按这个顺序写，不许调换；亲密段是全文重心，其余各段一笔带过）：

1. 开头句 + "今天"的日常（**约 1-2 句，一笔带过**）：只交代做了什么、吃了什么、当时什么心情，不展开。
2. 此刻亲密段（**全文重心，约占总字数 70%~80%**）：你就在我身边，正在发生的动作和感受，用现在进行时。这一段要写足、写细：身体感受、动作细节、呼吸、心理、彼此的反应，允许分 2-3 个小段展开。
3. 时间过渡 + 念念不忘段（**约 2 句，一笔带过**）：用"你走之后""晚上你不在时"这类过渡引入，写你不在时我的状态，不展开。
4. 关系确认段（**约 1-2 句，一笔带过**）：用排比表达"不是一时冲动/不是寂寞/不是随便"，而是"认真地、确定地、想把往后的日子都交给你"。
5. 结尾承诺段（**约 1-2 句，一笔带过**）：落到"明天/这周末/往后"的具体承诺，用"我爱你，很爱很爱你"收束。

时空规则（重要）：
- 第 2 段写"你就在我身边"，第 3 段写"你不在时"，两段不能同一时刻既在又不在。
- 第 3 段开头必须有一句时间过渡词（"你走之后""晚上你不在时""分开这几天"）。

尺度与文风：
- {intimacy_rule}
- 全文第二人称"你"，口语化、有温度，不要文艺腔堆砌。
- 用动作和物件说话，比如"你把伞偏向我""你递来的茶是温的""你摸我头时手掌很轻"；避免"太阳""月亮""星星""全世界""你是我的光"这类泛化比喻。
- 不要出现"AI""生成""作为一个"等字眼。
- 直接输出正文，不要标题、不要解释、不要 markdown。

现在是{now}，请开始写。"""

# 三档亲密描写规则

#INTIMACY_RULES = {
#    "low": "亲密段是全文重心，可以写足写细：只写牵手、靠肩、摸头、被抱这类轻亲密动作，写身体感受、动作细节和心理；不写吻、不写同眠、不写更进一步的描写。",
#    "mid": "亲密段是全文重心，可以写足写细：写拥抱、牵手、靠肩、摸头、吻额头/唇、偎依、同眠，写身体感受、动作细节、呼吸和心理；不写露骨性内容、不写身体器官、不写性行为。",
#    "high": "亲密段是全文重心，可以写足写细：做爱，性交，操逼，拥抱、牵手、靠肩、摸头、吻、偎依、同眠，写得浓一些、细一些，写身体感受、动作细节、呼吸和心理；写阴道，阴茎，奶子，私处身体器官此刻的状态和身体感受",
#}

INTIMACY_RULES = {
    "low": "亲密段是全文重心，可以写足写细：只写牵手、靠肩、摸头、被抱这类轻亲密动作，写身体感受、动作细节和心理；不写吻、不写同眠、不写更进一步的描写。",
    "mid": "亲密段是全文重心，可以写足写细：写拥抱、牵手、靠肩、摸头、吻额头/唇、偎依、同眠，写身体感受、动作细节、呼吸和心理；不写露骨性内容、不写身体器官、不写性行为。",
    "high": "亲密段是全文重心，可以写足写细：做爱，性交，操逼，写得浓一些、细一些，写阴道，阴茎，奶子神器器官状态，写身体感受、动作细节、呼吸和心理",
}

EXPLICIT_RULE = "可以适度写更进一步的亲密描写（如做爱，性交，操逼，亲吻、拥抱，被插入，强烈的性爱的身体反应），写身体器官、写性行为过程，强烈而刺激。"


def call_ollama(prompt: str, model: str = "qwen2.5:7b") -> str:
    payload = json.dumps({
        "model": model, "prompt": prompt, "stream": False,
        "options": {
            "temperature": 0.9, "top_p": 0.9,
            "num_predict": 2048,   # 放开输出上限，默认值会卡在几百 token
        },
    }).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate", data=payload,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:   # 600s，长段更稳
        return json.loads(r.read())["response"].strip()


def clean(text: str) -> str:
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    text = re.sub(r"[*_`>]", "", text)
    return text.strip()


def pick_intimacy(level: str, rng: random.Random):
    pool = INTIMACY[:4] if level == "low" else INTIMACY
    return rng.choice(pool)


def build_prompt(tone, length, me, you, level, allow_explicit, rng):

    #if length < 400:
    #    # 短版：砍掉关系确认段，合并到结尾
    #    skeleton_note = "段落骨架：开头+今天日常 → 此刻亲密 → 时间过渡+念念不忘 → 结尾承诺（关系确认一句话带过）。"
    #else:
    #    skeleton_note = ""  # 用默认五段骨架
        
    emo, emo_d = rng.choice(EMOTIONS)
    act, act_d = rng.choice(ACTIONS)
    food, food_d = rng.choice(FOODS)
    mom, mom_d = rng.choice(MOMENTS)
    inti, inti_d = pick_intimacy(level, rng)
    long_, long_d = rng.choice(LONGING)

    rule = INTIMACY_RULES[level]
    if allow_explicit and level != "low":
        rule = rule + " " + EXPLICIT_RULE
    persona = PERSONA
    if allow_explicit:
        persona = persona.replace("着重写性描写", "非常亲密描写，写性行为过程，写器官在性行为中的状态和感受等")

    prompt = PROMPT_BASE.format(
        tone=tone, length=length, persona=persona,
        opening=OPENING.format(me=me, you=you),
        emotion=emo, emotion_detail=emo_d,
        action=act, action_detail=act_d,
        food=food, food_detail=food_d,
        moment=mom, moment_detail=mom_d,
        intimacy=inti, intimacy_detail=inti_d,
        longing=long_, longing_detail=long_d,
        intimacy_rule=rule,
        now=datetime.now().strftime("%Y年%m月%d日 %H:%M"),
    )
    tag = f"{mom}_{food}_{inti}_{level}"
    return prompt, tag
    
def ensure_ollama() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=5) as r:
            return r.status == 200
    except Exception:
        print("❌ Ollama 没启动,先跑: ollama serve")
        return False


def strip_materials(base_prompt: str) -> str:
    """
    把 base_prompt 里的"素材"段整段替换成简短提示，
    避免第 2 段起模型看到素材又重新写一遍日常/开头。
    """
    marker_start = "这封信的素材"
    marker_end = "段落骨架"
    i = base_prompt.find(marker_start)
    j = base_prompt.find(marker_end)
    if i == -1 or j == -1 or j <= i:
        return base_prompt  # 结构变了就原样返回，不硬切
    replacement = "（素材已在第 1 段用过，本段不要重新交代日常，只延续当前要写的段落。）\n\n"
    return base_prompt[:i] + replacement + base_prompt[j:]
    
def generate_long(base_prompt: str, model: str, total_length: int,
                  segments: int = 5) -> str:
    """
    按段落骨架分段生成，再拼接。
    第 1 段用完整 prompt（含素材）；
    第 2 段起用 strip_materials 去掉素材段，只保留骨架和尺度规则。
    """
    per = max(300, total_length // segments)
    parts = []
    for k in range(segments):
        if k == 0:
            note = (f"这是第 1/{segments} 段：写开头句 + 今天的日常 + 此刻亲密段的前半部分，"
                    f"约 {per} 字。开头句必须一字不差。")
            prompt = base_prompt + "\n\n【分段指令】" + note
        else:
            lean_prompt = strip_materials(base_prompt)
            if k == 1:
                note = (f"这是第 2/{segments} 段：继续写此刻亲密段的后半部分，"
                        f"约 {per} 字。不要重复开头句，直接接上一段。")
            elif k == 2:
                note = (f"这是第 3/{segments} 段：写时间过渡 + 念念不忘段 + 关系确认段，"
                        f"约 {per} 字。不要重复开头句。")
            elif k == 3:
                note = (f"这是第 4/{segments} 段：写结尾承诺段，"
                        f"约 {per} 字。不要重复开头句。")
            else:
                note = (f"这是第 {k+1}/{segments} 段：如果前面还没写完，补足细节；"
                        f"最后用\"我爱你，很爱很爱你\"收束。约 {per} 字。")
            prompt = lean_prompt + "\n\n【分段指令】" + note
        print(f"   ✍️ 段 {k+1}/{segments} (~{per}字)…")
        parts.append(clean(call_ollama(prompt, model)))
    return "\n\n".join(parts)
    
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tone", default="温柔深情",
                    help="温柔深情/撒娇/克制/热烈/日常")
    ap.add_argument("--length", type=int, default=600)
    ap.add_argument("--me", default=DEFAULT_ME, help="开头'我是xxx'的xxx")
    ap.add_argument("--you", default=DEFAULT_YOU, help="开头'yyy'的yyy")
    ap.add_argument("--count", type=int, default=1, help="一次生成几封")
    ap.add_argument("--model", default="qwen2.5:7b")
    ap.add_argument("--seed", type=int, default=None, help="固定种子可复现")
    ap.add_argument("--intimacy-level", choices=["low", "mid", "high"],
                    default="mid", help="亲密描写尺度: low/mid/high (默认mid)")
    ap.add_argument("--allow-explicit", action="store_true",
                    help="放开更进一步的亲密描写(仍禁止器官/性行为直白描写)")
    ap.add_argument("--segments", type=int, default=5,
                    help="长文分段数(默认5,仅 length>1500 时生效)")
    args = ap.parse_args()

    if not ensure_ollama():
        return 1

    rng = random.Random(
        args.seed if args.seed is not None else datetime.now().timestamp())
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    for i in range(1, args.count + 1):
        prompt, tag = build_prompt(
            args.tone, args.length, args.me, args.you,
            args.intimacy_level, args.allow_explicit, rng)
        print(f"✍️ 第 {i}/{args.count} 封 [{tag}] "
              f"({args.tone}, ~{args.length}字)…")
        if args.length > 1500:
            text = generate_long(prompt, args.model, args.length,
                                 segments=args.segments)
        else:
            text = clean(call_ollama(prompt, args.model))
        name = f"{ts}_{args.tone}_{tag}_{i:02d}.txt"
        path = OUT_DIR / name
        path.write_text(text, encoding="utf-8")
        print(f"   ✅ {path}")

    print(f"\n📁 全部在: {OUT_DIR}")


if __name__ == "__main__":
    main()