#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主生活场景图生成: portrait 建模参考 + image_generator reference 模式。

服装 x 场景 x 姿势 三维随机组合,按日期种子可复现。
用法:
    python scripts/heroine_daily.py                  # 随机 4 张
    python scripts/heroine_daily.py --count 8
    python scripts/heroine_daily.py --category 运动   # 只出某类
    python scripts/heroine_daily.py --scene "..." --outfit "..."
输出: output/heroine/<日期>/
"""
import argparse
import random
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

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

# 全局修饰维度: 时间 / 天气季节 / 发型 / 表情 / 镜头
TIMES = ["清晨", "上午", "午后", "黄昏", "夜晚", "夜晚灯光下"]
WEATHERS = ["晴天", "多云", "微风", "雨后", "樱花季", "盛夏", "深秋落叶", "初雪"]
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


def pick(rng: random.Random, category: str = ""):
    cat = category or rng.choice(list(LIFE))
    scenes, outfits, poses = LIFE[cat]
    time = rng.choice(TIMES)
    amb_pool = [a for a in AMBIENCE
                if not (time in ("夜晚", "夜晚灯光下") and "清晨" in a)
                and not (time in ("清晨", "上午") and ("烛光" in a or "月光" in a or "霓虹" in a))]
    scene = (f"{time}{rng.choice(WEATHERS)}，{rng.choice(scenes)}"
             f"{rng.choice(poses)}，{rng.choice(HAIRSTYLES)}，{rng.choice(EXPRESSIONS)}，"
             f"{rng.choice(ANGLES)}，{rng.choice(FACE_DIRS)}，{rng.choice(amb_pool)}，氛围感优雅")
    outfit = rng.choice(outfits)
    if cat in ("日常", "出行", "居家", "办公室") and rng.random() < 0.6:
        outfit = random_outfit(rng)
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
    ap.add_argument("--seed", type=int, default=0, help="0=按日期")
    ap.add_argument("--character", default="heroine",
                    help="人物: heroine(默认女主) / 人物包名如 linxiaoman / none(不锁人物)")
    ap.add_argument("--list-characters", action="store_true", help="列出可用人物后退出")
    ap.add_argument("--dry-run", action="store_true", help="只打印 prompt/参考图,不生图")
    args = ap.parse_args()

    from character_resolver import (format_character_list, resolve_character,
                                    select_refs, build_solo_prompt)
    if args.list_characters:
        print(format_character_list()); return
    try:
        profile = resolve_character(args.character)
    except ValueError as e:
        ap.error(str(e))

    from skills.image_generator.skill import ImageGenerator
    if profile.name == "heroine":
        out = ROOT / "output" / "heroine" / f"{date.today():%Y%m%d}"
    elif profile.is_none:
        out = ROOT / "output" / "generic" / f"{date.today():%Y%m%d}"
    else:
        out = ROOT / "output" / "characters" / profile.name / f"{date.today():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    gen = None if args.dry_run else ImageGenerator({"output_dir": str(out)})
    rng = random.Random(args.seed or date.today().toordinal())

    if args.outfit_group:
        from outfit_features import pick_outfit
        picks, seen = [], set()
        while len(picks) < args.count:
            g, name, desc, scene = pick_outfit(rng, args.outfit_group)
            item = (f"{g}-{name}", scene, desc)
            if item not in seen:
                seen.add(item); picks.append(item)
    elif args.scene:
        picks = [("自定义", args.scene, args.outfit or "日常修身服装")]
    else:
        presets = load_presets() if args.source != "life" else []
        if args.source == "preset" and not presets:
            print("presets 人物分类为空,回退生活场景")
        picks, seen = [], set()
        while len(picks) < args.count:
            if presets and (args.source == "preset" or rng.random() < 0.5):
                item = pick_preset(rng, presets)
            else:
                item = pick(rng, args.category)
            if item not in seen:
                seen.add(item)
                picks.append(item)

    for cat, scene, outfit in picks:
        outfit = outfit or "与场景搭配的服装"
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
