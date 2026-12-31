#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主生活场景图生成: portrait 建模参考 + image_generator reference 模式。

服装 x 场景 x 姿势 x 时间/季节 多维组合;默认每次随机且避开近期历史,--seed 可复现。
用法:
    python scripts/heroine_daily.py                  # 随机 4 张
    python scripts/heroine_daily.py --count 8
    python scripts/heroine_daily.py --category 运动   # 只出某类
    python scripts/heroine_daily.py --scene "..." --outfit "..."
输出: 所有人物(含 heroine)=output/characters/<name>/daily/<日期>/; none=output/generic/daily/<日期>/
"""
import argparse
import random
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from core.safety import SafetyBlockedError, format_safety_status, gate_prompt

# 类别 -> (场景库, 服装库, 姿势库)
LIFE = {
    "办公室": (
        ["办公室落地窗边", "办公桌前", "会议室里", "办公室走廊", "茶水间", "公司楼下大堂", "电梯口"],
        ["白衬衫配黑色高腰包臀裙", "浅蓝衬衫配深灰西装裙", "米色针织衫配黑色长裤",
         "黑色修身西装套装", "条纹衬衫配白色阔腿裤", "酒红雪纺衬衫配黑色铅笔裙"],
        ["站立看向镜头", "坐着转头看向镜头", "走路时回头看向镜头", "靠窗站立微笑", "抱着文件夹站立"],
    ),
    "运动": (
        ["健身房里", "公园跑道上", "网球场边", "河边步道", "羽毛球馆", "游泳馆池边", "泳池边躺椅", "登山步道"],
        ["黑色运动套装", "白色网球裙套装", "灰色运动卫衣配瑜伽裤", "粉色速干T恤配黑色短裤",
         "深蓝运动连体泳衣", "泳帽配运动泳衣",
         "蓝色运动背心配灰色瑜伽裤", "白色羽毛球服"],
        ["拉伸动作看向镜头", "慢跑中回头看向镜头", "拿着水瓶站立微笑", "做深蹲动作", "擦汗时看向镜头"],
    ),
    "瑜伽": (
        ["瑜伽垫上", "落地窗前的瑜伽垫上", "海边草坪瑜伽垫上", "阳台瑜伽垫上", "公园草坪上",
         "瑜伽馆镜子前", "湖边木平台上", "山间露台上"],
        ["黑色无袖瑜伽上衣配黑色高腰瑜伽裤", "酒红瑜伽套装", "雾蓝瑜伽套装", "白色瑜伽上衣配灰色瑜伽裤",
         "淡粉瑜伽套装", "墨绿瑜伽套装", "裸色瑜伽套装", "条纹瑜伽上衣配黑色瑜伽裤"],
        ["做树式动作", "做三角式动作", "做侧平板动作", "盘腿冥想睁眼看向镜头", "做舞者式动作", "做鸽子式动作",
         "做新月式伸展", "做战士二式", "做坐姿扭转", "双手合十站立", "做猫牛式伸展", "仰卧抱膝放松"],
    ),
    "骑行": (
        ["河边自行车道", "海边公路", "公园林荫道", "小镇街道", "湖边环湖路", "樱花树下车道"],
        ["修身骑行服配头盔", "日常休闲装配棒球帽", "防晒外套配紧身牛仔裤", "白色T恤配牛仔短裤"],
        ["推着自行车回头看向镜头", "坐在自行车上单脚撑地微笑", "骑行中侧头看向镜头", "扶着车把站立"],
    ),
    "日常": (
        ["咖啡馆窗边", "花店里", "书店书架前", "超市货架前", "厨房里", "阳台上", "面包店里", "菜市场摊位前",
         "茶室里", "琴房钢琴前", "画室画架前", "陶艺工作室", "花园里浇花", "图书馆阅览室"],
        ["酒红针织连衣裙", "小碎花连衣裙", "米色修身风衣配紧身牛仔裤", "浅灰修身毛衣配长裙",
         "白色连衣裙", "牛仔外套配白色T恤和短裙", "格纹衬衫配黑色长裤", "碎花吊带长裙配薄开衫",
         "黑色修身连衣裙", "浅粉针织连衣裙", "牛仔背带裙配白T恤", "百褶裙配修身针织上衣"],
        ["坐着喝咖啡看向镜头", "挑花时转头看向镜头", "拿着书抬头看向镜头", "站立微笑", "拎着购物袋回头", "单手叉腰站立", "侧身站立回眸", "踮脚伸手够书架",
         "撩头发微笑", "双手捧花看向镜头", "试戴帽子照镜子", "弹钢琴时侧头"],
    ),
    "居家": (
        ["客厅沙发上", "书房书桌前", "卧室窗边", "厨房灶台前", "阳台躺椅上", "落地窗边地毯上",
         "卧室梳妆台前", "书房书架前", "茶室榻榻米上", "厨房餐桌旁", "玄关镜子前"],
        ["浅灰家居服套装", "白色宽松毛衣配家居长裤", "条纹睡衣套装", "米色针织开衫配长裙",
         "粉色棉质睡衣套装", "白色睡裙配薄外搭", "格纹家居裤配白色T恤"],
        ["抱着抱枕看向镜头", "看书时抬头微笑", "端着茶杯侧坐", "伸懒腰看向镜头", "靠在沙发上转头",
         "撩头发看向镜头", "扎头发时侧头", "系围裙回头", "端着果盘走来", "擦窗户时回头"],
    ),
    "出行": (
        ["海边长椅", "宫岛神社前", "车站站台", "老街石板路", "茶室窗边", "湖边栈道",
         "山顶观景台", "古镇桥上", "美术馆展厅", "夜市摊位前"],
        ["日常休闲装", "墨绿旗袍", "华丽满绣汉服", "和服", "白色长裙配草帽", "牛仔外套配碎花裙"],
        ["侧坐转头看向镜头", "站立回头看向镜头", "走路时侧头微笑", "扶着栏杆看向镜头",
         "转身裙摆轻扬", "单腿微曲靠墙站立", "伸展手臂迎风"],
    ),
    "海边": (
        ["沙滩上", "海边礁石旁", "海滨栈道", "灯塔下", "渔港码头"],
        ["白色沙滩长裙", "条纹海军风上衣配白色短裤", "浅蓝连衣裙", "防晒衬衫配牛仔短裤",
         "深蓝运动连体泳衣配防晒外套", "黑色连体泳衣配沙滩巾", "花色连体泳衣配草帽"],
        ["赤脚踩沙回头微笑", "扶着草帽看向镜头", "坐在礁石上侧头", "张开双臂迎海风"],
    ),
}

# ---- 扩池(2026-12-31 场景优化): 新类别 + 既有类别补场景/服装/姿势 ----
LIFE["旅行"] = (
    ["京都古街", "奈良公园鹿群旁", "富士山湖畔", "北海道花田", "冲绳海岛公路", "箱根温泉街",
     "神户港夜景前", "镰仓电车站旁", "白川乡合掌村", "广岛和平公园河畔", "尾道坡道老街", "松山城下町"],
    ["米色风衣配牛仔裤", "碎花长裙配草帽", "白色针织衫配格纹长裙", "牛仔外套配白色连衣裙",
     "华丽满绣汉服", "访问着和服", "墨绿旗袍", "防晒衬衫配阔腿裤"],
    ["站在观景台回眸", "沿石板路走来回头", "扶着栏杆看远方转头", "坐在长椅上侧头微笑",
     "举起相机拍照后转头", "裙摆被风吹起时回眸", "靠在老街墙边站立"],
)
LIFE["文化"] = (
    ["美术馆画作前", "博物馆展柜旁", "古琴教室", "书法教室宣纸前", "茶道教室", "花道教室",
     "剧院大厅", "音乐厅座位旁", "旧书店二楼", "民俗村织布机旁", "陶艺拉坯机前", "围棋对弈桌旁"],
    ["素色改良汉服", "墨绿旗袍", "米色针织套装裙", "黑色修身连衣裙", "白色衬衫配马面裙",
     "淡紫雪纺长裙", "藏青西装套装", "酒红丝绒长裙"],
    ["欣赏画作时侧头", "提笔书写时抬头", "端茶碗微笑", "插花时转头", "抱着画册站立",
     "坐在琴前侧身回眸", "翻书页时抬眼"],
)
LIFE["节日"] = (
    ["樱花祭摊位前", "夏日祭灯笼下", "圣诞市集木屋前", "新年神社参道", "红叶祭枫树下",
     "花火大会河堤", "中秋庭院月下", "生日蛋糕桌旁", "情人节花店橱窗前", "万圣节南瓜灯旁"],
    ["浴衣配腰带", "访问着和服", "红色针织连衣裙", "白色毛衣配格纹裙", "华丽满绣汉服",
     "墨绿旗袍", "香槟色礼服裙", "米色大衣配围巾"],
    ["提着小吃回头微笑", "双手合十许愿后睁眼", "捧着热饮看向镜头", "仰头看烟花回眸",
     "站在灯笼下侧身", "吹生日蜡烛前微笑"],
)
LIFE["自然"] = (
    ["竹林小径", "向日葵花田", "薰衣草田", "枫叶林间", "雪地松林", "瀑布观景台",
     "梯田田埂", "湖畔芦苇荡", "山间溪流石上", "草原木栅栏旁", "梅林树下", "银杏大道"],
    ["白色长裙配草帽", "浅蓝连衣裙", "米色针织衫配长裙", "防晒外套配牛仔裤",
     "红色毛衣配白色长裙", "碎花吊带长裙配薄开衫", "驼色大衣配围巾"],
    ["站在花田中回眸", "伸手触碰花瓣转头", "坐在溪边石上侧头", "张开双臂迎风",
     "沿小径走来回头", "靠在树干旁微笑"],
)
_EXTRA = {
    "办公室": (["公司天台花园", "共享办公区", "培训教室", "客户接待室"],
                ["藏青西装套装", "白色衬衫配黑色西装裤", "淡粉雪纺衬衫配灰色铅笔裙"],
                ["站在白板前讲解转头", "端着咖啡走过走廊回头", "坐在会议桌边托腮微笑"]),
    "运动": (["攀岩馆岩壁前", "乒乓球馆", "高尔夫练习场", "滑雪场雪道边", "骑行驿站", "晨跑河堤"],
             ["白色高尔夫套装", "滑雪服配雪镜挂头顶", "黑色速干衣配运动短裤"],
             ["握着球拍准备发球", "系鞋带时抬头", "举起奖牌式微笑", "伸展手臂热身"]),
    "日常": (["花艺市场", "文具店货架前", "唱片店", "宠物店橱窗前", "烘焙教室", "阳台花架旁"],
             ["鹅黄针织开衫配白裙", "藏青条纹衫配牛仔裤", "淡紫雪纺连衣裙"],
             ["试听耳机侧头微笑", "抱着盆栽回头", "系围裙端烤盘", "蹲下看橱窗小猫抬头"]),
    "居家": (["飘窗坐垫上", "阳台秋千椅", "衣帽间镜前", "餐厅长桌旁"],
             ["燕麦色针织家居套装", "浅蓝棉质家居裙"],
             ["坐在飘窗上抱书回眸", "整理衣架时转头", "摆餐具时微笑"]),
    "出行": (["机场出发大厅", "高铁站台", "渡轮甲板", "缆车站观景台", "高速公路服务区"],
             ["驼色大衣配围巾", "白色羽绒服配牛仔裤"],
             ["拖着行李箱回头", "扶着甲板栏杆迎风转头", "举着车票微笑"]),
    "海边": (["海岛浮桥", "礁石潮汐池旁", "海边咖啡馆露台", "帆船码头"],
             ["白色防晒衬衫配碎花长裙", "藏青条纹海军裙"],
             ["踩着浪花回头", "坐在浮桥边晃脚转头", "扶着帆船桅杆微笑"]),
    "骑行": (["樱花隧道车道", "田园乡间小路", "跨海大桥自行车道"],
             ["浅色防晒衣配运动短裤"],
             ["停在桥边扶车看海转头", "推车穿过花田回眸"]),
    "瑜伽": (["竹林瑜伽平台", "屋顶花园瑜伽垫上"],
             ["淡紫瑜伽套装"],
             ["做弓式动作", "做肩倒立前的准备姿势"]),
}
for _cat, (_sc, _ou, _po) in _EXTRA.items():
    LIFE[_cat][0].extend(_sc); LIFE[_cat][1].extend(_ou); LIFE[_cat][2].extend(_po)


# 全局修饰维度: 时间 / 天气季节 / 发型 / 表情 / 镜头
# 时间加权: 白天为主,夜晚只占一小部分(旧版夜晚双条目权重过高)
TIMES = ["清晨", "上午", "上午", "午后", "午后", "黄昏", "黄昏", "夜晚"]
SEASON_WEATHERS = {
    "春": ["晴天", "微风", "樱花季", "雨后", "多云"],
    "夏": ["晴天", "盛夏", "微风", "雨后", "多云"],
    "秋": ["晴天", "深秋落叶", "微风", "多云", "雨后"],
    "冬": ["晴天", "初雪", "多云", "微风"],
}
SEASON_OUTFIT_HINT = {"春": "春装", "夏": "夏装", "秋": "秋装", "冬": "冬装"}


def current_season(today=None) -> str:
    m = (today or date.today()).month
    return "春" if m in (3, 4, 5) else "夏" if m in (6, 7, 8) else "秋" if m in (9, 10, 11) else "冬"
HAIRSTYLES = ["长发披肩", "低马尾", "高马尾", "丸子头", "侧编发", "半扎发"]
EXPRESSIONS = ["微笑", "浅笑", "认真专注", "放松惬意", "俏皮眨眼"]
ANGLES = ["近距离陪伴视角", "平视近景", "稍远全身照", "侧前方视角"]
# 氛围光影: 美而不色情,靠光线和情绪
AMBIENCE = [
    "窗边柔和逆光", "烛光暖黄氛围", "雨夜窗外霓虹光晕", "清晨金色阳光洒落",
    "月光清冷氛围", "壁炉火光映照", "夕阳余晖勾勒轮廓", "台灯暖光",
    "樱花花瓣飘落", "雪花纷飞氛围", "海风吹动发丝", "薄雾朦胧氛围",
]
# 脸朝向: 正面/四分之三/侧面/背面/回眸/俯视/仰视,真实生活抓拍感
FACE_DIRS = [
    "正面看向镜头", "四分之三侧脸看向镜头", "左侧脸轮廓", "右侧脸轮廓",
    "背对镜头回眸", "完全背影看向远方", "低头看手机", "抬头看天空",
    "侧头看向窗外", "回头微笑", "俯视镜头", "仰头大笑",
]


# ---- presets 人物相关分类接入 ----
PRESET_CATS = ["figure", "costume", "dance", "musician", "opera", "modern", "dynasty"]

def load_presets():
    """扫描 presets/ 人物分类,返回 [(分类, 名称, layers)]。"""
    import importlib.util
    out = []
    for cat in PRESET_CATS:
        d = ROOT / "presets" / cat
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.py")):
            if f.stem == "__init__":
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"preset_{cat}_{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                preset = getattr(mod, "PRESET", {})
                if preset.get("layers"):
                    out.append((cat, preset.get("name", f.stem), preset["layers"]))
            except Exception as e:
                print(f"preset 加载失败 {f}: {e}")
    return out

def pick_preset(rng, presets):
    """从 preset 抽场景/画风/光影,人物换成女主(身份由参考图锁定)。"""
    cat, name, layers = rng.choice(presets)
    scene = rng.choice(layers.get("scene", [""]))
    style = rng.choice(layers.get("style", [""]))
    lighting = rng.choice(layers.get("lighting", [""]))
    subject = rng.choice(layers.get("subject", [""]))
    # 单人过滤:preset subject 若含双人/群体描述,丢弃只保留场景画风
    _multi = ("双人", "两人", "二人", "情侣", "夫妻", "合影", "群体",
              "couple", "two people", "two women", "two men", "group")
    if any(w in subject.lower() for w in _multi):
        subject = "solo woman, exactly one person"
    desc = (f"{scene}, {lighting}, {style}; outfit and pose inspired by: {subject}; "
            f"{rng.choice(FACE_DIRS)}")
    return f"preset:{cat}/{name}", desc, ""


# ---- 服装组合生成器: 颜色 x 面料/纹样 x 款式 x 配饰,避免固定几套 ----
COLORS = ["白色", "黑色", "酒红", "雾蓝", "浅粉", "米色", "墨绿", "藏青", "浅灰", "驼色",
          "鹅黄", "淡紫", "砖红", "湖蓝", "奶茶色", "橄榄绿", "香槟金", "天蓝"]
PATTERNS = ["纯色", "小碎花", "条纹", "格纹", "波点", "扎染", "刺绣", "蕾丝边", "印花"]
TOPS = ["衬衫", "针织上衣", "雪纺上衣", "修身T恤", "针织开衫", "卫衣", "吊带上衣配薄外搭", "泡泡袖上衣",
        "修身衬衫袖口挽起", "宽松衬衫下摆打结", "衬衫配细腰带", "丝质衬衫"]
BOTTOMS = ["高腰包臀裙", "百褶裙", "A字裙", "鱼尾裙", "紧身牛仔裤", "阔腿裤", "西装裤", "牛仔短裤", "长裙",
           "修身短裙", "牛仔短裙", "针织短裙", "高腰短裤"]
DRESSES = ["修身连衣裙", "碎花连衣裙", "针织连衣裙", "吊带长裙", "衬衫裙", "旗袍式连衣裙", "茶歇裙",
           "修身短款连衣裙", "针织修身套装裙", "西装套装裙"]
ACCESSORIES = ["", "配细腰带", "配丝巾", "配草帽", "配棒球帽", "配珍珠耳钉", "配斜挎小包", "配墨镜挂头顶"]

def random_outfit(rng):
    """随机拼一套日常服装,颜色款式不再固定。"""
    color, pattern = rng.choice(COLORS), rng.choice(PATTERNS)
    if rng.random() < 0.45:
        base = f"{color}{pattern}{rng.choice(DRESSES)}"
    else:
        base = (f"{color}{pattern}{rng.choice(TOPS)}配"
                f"{rng.choice(COLORS)}{rng.choice(BOTTOMS)}")
    return base + rng.choice(ACCESSORIES)


_INDOOR_WORDS = ("办公室", "会议室", "茶水间", "大堂", "电梯", "健身房", "馆", "咖啡馆", "书店",
                 "超市", "厨房", "茶室", "琴房", "画室", "工作室", "图书馆", "客厅", "书房",
                 "卧室", "玄关", "教室", "美术馆", "博物馆", "剧院", "音乐厅", "面包店", "花店")


def _coherent_ambience(rng, time, scene_core, season=""):
    indoor = any(w in scene_core for w in _INDOOR_WORDS)
    pool = []
    for a in AMBIENCE:
        if time in ("清晨", "上午", "午后") and any(w in a for w in ("烛光", "月光", "霓虹", "壁炉")):
            continue
        if "清晨" in a and time != "清晨":
            continue
        if "夕阳" in a and time != "黄昏":
            continue
        if "月光" in a and time != "夜晚":
            continue
        if indoor and any(w in a for w in ("樱花花瓣", "雪花", "海风", "薄雾")):
            continue
        if not indoor and any(w in a for w in ("台灯", "壁炉", "烛光")):
            continue
        if "樱花" in a and season != "春":
            continue
        if "雪花" in a and season != "冬":
            continue
        pool.append(a)
    return rng.choice(pool or AMBIENCE)


def _coherent_face_dir(rng, pose):
    # 姿势已写看向镜头/微笑时,脸朝向只用正面系,避免"背影+微笑看镜头"矛盾
    if any(w in pose for w in ("看向镜头", "微笑", "回眸", "回头")):
        return rng.choice(["正面看向镜头", "四分之三侧脸看向镜头", "回头微笑"])
    return rng.choice(FACE_DIRS)


def pick_with_key(rng: random.Random, category: str = "",
                  avoid_keys=None, avoid_cats=None):
    """抽一组组合并返回去重 key;avoid_keys/avoid_cats 为近期历史,尽量避开。"""
    avoid_keys = set(avoid_keys or [])
    avoid_cats = set(avoid_cats or [])
    season = current_season()
    best = None
    for attempt in range(80):
        cats = [category] if category else [c for c in LIFE if c not in avoid_cats] or list(LIFE)
        cat = rng.choice(cats)
        scenes, outfits, poses = LIFE[cat]
        scene_core, pose = rng.choice(scenes), rng.choice(poses)
        outfit = rng.choice(outfits)
        if cat in ("日常", "出行", "居家", "办公室", "旅行", "文化", "自然") and rng.random() < 0.6:
            outfit = random_outfit(rng)
        key = f"{cat}|{scene_core}|{outfit}"
        if key in avoid_keys and attempt < 79:
            best = best or (cat, scene_core, pose, outfit, key)
            continue
        time = rng.choice(TIMES)
        weather = rng.choice(SEASON_WEATHERS[season])
        scene = (f"{time}{weather}，{scene_core}{pose}，{rng.choice(HAIRSTYLES)}，"
                 f"{rng.choice(EXPRESSIONS)}，{rng.choice(ANGLES)}，"
                 f"{_coherent_face_dir(rng, pose)}，{_coherent_ambience(rng, time, scene_core, season)}，"
                 f"{SEASON_OUTFIT_HINT[season] + '，' if cat in ('日常','办公室','旅行','文化','节日','自然','出行') else ''}"
                 f"氛围感优雅")
        return cat, scene, outfit, key
    cat, scene_core, pose, outfit, key = best
    return cat, f"午后晴天，{scene_core}{pose}，氛围感优雅", outfit, key


def pick(rng: random.Random, category: str = ""):
    cat, scene, outfit, _key = pick_with_key(rng, category)
    return cat, scene, outfit

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=4)
    ap.add_argument("--strength", type=float, default=0.6)
    ap.add_argument("--category", default="", choices=[""] + list(LIFE))
    ap.add_argument("--scene", default="")
    ap.add_argument("--outfit", default="")
    ap.add_argument("--source", default="mix", choices=["life", "preset", "mix"], help="life=生活场景 preset=预设 mix=混合")
    ap.add_argument("--outfit-group", default="", choices=["", "睡衣", "泳衣", "居家", "礼服"], help="服饰特征组")
    ap.add_argument("--seed", type=int, default=0, help="0=每次随机(避开近期历史);指定数值可复现")
    ap.add_argument("--character", default="heroine",
                    help="人物: heroine(默认女主) / 人物包名如 linxiaoman / none(不锁人物)")
    ap.add_argument("--list-characters", action="store_true", help="列出可用人物后退出")
    ap.add_argument("--dry-run", action="store_true", help="只打印 prompt/参考图,不生图")
    args = ap.parse_args()

    from character_resolver import (format_character_list, output_dir,
                                    resolve_character, select_refs,
                                    build_solo_prompt)
    if args.list_characters:
        print(format_character_list()); return
    try:
        profile = resolve_character(args.character)
    except ValueError as e:
        ap.error(str(e))
    print(f"[safety] {format_safety_status()} · "
          f"{getattr(profile, 'chain_label', profile.name)}")

    from skills.image_generator.skill import ImageGenerator
    out = output_dir(profile, "daily", root=ROOT)
    out.mkdir(parents=True, exist_ok=True)
    print(f"输出目录: {out}")
    gen = None if args.dry_run else ImageGenerator({"output_dir": str(out)})
    seed = args.seed or (date.today().toordinal() * 1_000_000_007
                         + abs(hash(args.character)) % 1_000_000 + time.time_ns() % 1_000_000)
    rng = random.Random(seed)
    print(f"seed={seed}")
    from scene_history import load_history, save_history, recent_categories
    history_path = out.parent / ".scene_history.json"
    history = load_history(history_path)
    new_keys = []

    if args.outfit_group:
        from outfit_features import pick_outfit
        picks, seen = [], set()
        tries = 0
        while len(picks) < args.count and tries < args.count * 50:
            tries += 1
            g, name, desc, scene = pick_outfit(rng, args.outfit_group)
            item = (f"{g}-{name}", scene, desc)
            key = f"outfit|{g}|{name}"
            if item not in seen and key not in history:
                seen.add(item); picks.append(item); new_keys.append(key)
    elif args.scene:
        picks = [("自定义", args.scene, args.outfit or "日常修身服装")]
    else:
        presets = load_presets() if args.source != "life" else []
        if args.source == "preset" and not presets:
            print("presets 人物分类为空,回退生活场景")
        picks, seen, used_cats = [], set(), set()
        avoid_cats = recent_categories(history, 3) if not args.category else set()
        tries = 0
        while len(picks) < args.count and tries < args.count * 80:
            tries += 1
            if presets and (args.source == "preset" or rng.random() < 0.35):
                item = pick_preset(rng, presets)
                key = f"preset|{item[0]}|{item[1][:40]}"
                cat = item[0]
            else:
                cat, scene, outfit, key = pick_with_key(
                    rng, args.category, avoid_keys=set(history) | set(new_keys),
                    avoid_cats=(avoid_cats | used_cats) if not args.category else set())
                item = (cat, scene, outfit)
            if item in seen or key in history:
                continue
            # 批次内类别不重复(指定 category / preset 时除外)
            if not args.category and cat in used_cats and len(used_cats) < len(LIFE):
                continue
            seen.add(item); used_cats.add(cat); picks.append(item); new_keys.append(key)

    if new_keys and not args.dry_run:
        save_history(history_path, history + new_keys)
    for cat, scene, outfit in picks:
        outfit = outfit or "与场景搭配的服装"
        # submit35 第3层: scene/outfit 过统一门(real_person=bool(getattr(profile, "real_person", True)),
        # ALLOW_ART_NUDE 永不接真人);拦截明确报错跳过该项,不静默
        try:
            scene, _s_info = gate_prompt(scene, real_person=bool(getattr(profile, "real_person", True)))
            outfit, _o_info = gate_prompt(outfit, real_person=bool(getattr(profile, "real_person", True)))
        except SafetyBlockedError as e:
            print(f"🚫 安全拦截,跳过该项 [{cat}]: {e} "
                  f"({format_safety_status()})")
            continue
        _hits = _s_info["hits"] + _o_info["hits"]
        if _hits:
            print(f"[safety] [{cat}] 替换命中 {len(_hits)} 处: {_hits}")
        if args.dry_run:
            prompt = build_solo_prompt(profile, scene=scene, outfit=outfit)
            ref_list = select_refs(profile, scene=scene, outfit=outfit)
            print(f"[{cat}] character={profile.name} refs={[str(x) for x in ref_list]}")
            print(f"prompt: {prompt}")
            continue
        r = gen.generate_portrait(scene, outfit, strength=args.strength,
                                  character=args.character)
        path = r.get("result", {}).get("image_path") or r.get("error")
        print(f"[{cat}] {outfit} / {scene} -> {path}")


if __name__ == "__main__":
    main()
