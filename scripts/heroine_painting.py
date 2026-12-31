#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主绘画流水线: 把女主表现到古今中外各种画作里。

维度: 年代/地区/流派 x 媒介 x 构图 x 场景,完全随机组合。
脸部身份由 portrait 参考图锁定,画风随流派变化。
用法:
    python scripts/heroine_painting.py --count 6
    python scripts/heroine_painting.py --school 印象派 --count 4
    python scripts/heroine_painting.py --era 唐代
输出: output/heroine_painting/<日期>/
"""
import argparse
import random
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

# 流派库: 名称 -> (年代地区, 画风描述, 服饰, 典型场景)
SCHOOLS = {
    # ---- 中国 ----
    "唐代仕女": ("唐代中国", "唐人仕女画,周昉张萱风格,丰腴华贵,矿物颜料", "高腰襦裙配披帛", ["宫苑牡丹旁", "莲池边", "屏风前"]),
    "宋代工笔": ("宋代中国", "宋人工笔花鸟仕女,细腻线条,淡雅设色", "素色褙子配长裙", ["庭院梅树下", "书斋窗边", "湖边亭中"]),
    "元代水墨": ("元代中国", "元人水墨写意,枯笔淡墨,留白", "宽袍大袖", ["山水之间", "竹林深处", "江边茅亭"]),
    "明代仕女": ("明代中国", "唐寅仇英仕女画,清丽婉约", "明制袄裙", ["园林回廊", "芭蕉叶旁", "月下庭院"]),
    "清代宫廷": ("清代中国", "清宫廷画,郎世宁中西合璧,精细写实", "清宫旗装配钿子", ["宫殿花园", "御花园亭中", "窗边观雪"]),
    "敦煌壁画": ("唐代敦煌", "敦煌莫高窟壁画,飞天飘带,矿物色彩,斑驳做旧", "飞天装束配飘带", ["祥云之间", "莲花座旁", "壁画藻井下"]),
    "水墨写意": ("现代中国", "大写意水墨,泼墨,飞白", "素色长裙", ["荷塘边", "山峦云雾中", "江面小舟"]),
    "年画": ("清代民间", "杨柳青年画,鲜艳喜庆,木版套印", "红色袄裙", ["牡丹花丛", "庭院门前", "灯笼下"]),
    # ---- 日本 ----
    "浮世绘美人": ("江户日本", "浮世绘美人画,喜多川歌麿风格,木版画线条", "和服配腰带", ["樱花树下", "茶屋窗边", "河边柳树下"]),
    "日本画": ("明治日本", "日本画,岩彩,金箔背景,细腻优雅", "访问着和服", ["枫叶庭院", "雪景窗边", "菖蒲花畔"]),
    "大和绘": ("平安日本", "大和绘绘卷,引目钩鼻,金云缭绕", "十二单", ["宫廷御帘后", "赏樱宴上", "月下回廊"]),
    "水墨禅画": ("室町日本", "禅宗水墨,一笔描,极简留白", "素色和服", ["枯山水庭院", "松树下", "茶室中"]),
    # ---- 西方 ----
    "文艺复兴": ("15世纪意大利", "文艺复兴油画,达芬奇式晕涂法,古典构图", "文艺复兴长裙", ["托斯卡纳山丘", "大理石回廊", "窗边侧光"]),
    "巴洛克": ("17世纪荷兰", "巴洛克油画,伦勃朗光影,深色背景", "深色天鹅绒长裙配珍珠", ["烛光室内", "窗边读书", "镜前梳妆"]),
    "洛可可": ("18世纪法国", "洛可可绘画,粉彩色调,华丽柔美", "蓬蓬裙配蕾丝", ["花园秋千旁", "宫廷沙龙", "玫瑰丛中"]),
    "新古典": ("19世纪法国", "新古典主义,安格尔式线条,大理石质感", "白色希腊式长袍", ["神庙柱廊", "大理石台阶", "泉水边"]),
    "印象派": ("19世纪法国", "印象派,莫奈雷诺阿,外光色彩斑点", "白色连衣裙配草帽", ["睡莲池边", "花田中", "河边野餐"]),
    "后印象": ("19世纪法国", "后印象派,梵高式旋转笔触,强烈色彩", "蓝色长裙", ["星空下麦田", "向日葵花丛", "咖啡馆露台"]),
    "野兽派": ("20世纪法国", "野兽派,马蒂斯式大色块,鲜艳对比", "红色长裙", ["窗边绿植旁", "舞蹈中", "彩色房间"]),
    "立体派": ("20世纪西班牙", "立体主义,毕加索式几何分解,多视角", "几何图案服装", ["抽象空间", "吉他旁", "窗前"]),
    "超现实": ("20世纪西班牙", "超现实主义,达利式梦境,荒诞空间", "白色长裙", ["沙漠时钟旁", "漂浮岛屿", "无尽楼梯"]),
    "波普艺术": ("20世纪美国", "波普艺术,安迪沃霍尔式丝网印刷,高饱和", "波点连衣裙", ["霓虹背景前", "漫画网点背景", "都市街头"]),
    "装饰艺术": ("1920年代法国", "Art Deco装饰艺术,金色几何,穆夏海报风", "流苏长裙配头饰", ["金色拱门下", "花卉边框中", "剧院舞台"]),
    # ---- 世界其他 ----
    "拜占庭圣像": ("中世纪拜占庭", "拜占庭镶嵌画,金底,庄严正面", "华丽长袍配头巾", ["金色马赛克背景前", "教堂穹顶下"]),
    "波斯细密画": ("16世纪波斯", "波斯细密画,精细纹样,平面装饰", "波斯长袍配头饰", ["花园喷泉旁", "宫殿露台", "玫瑰园中"]),
    "印度细密画": ("17世纪印度", "印度拉杰普特细密画,鲜艳色彩,侧面人物", "纱丽配金饰", ["宫殿阳台", "莲花池边", "孔雀旁"]),
    "非洲艺术": ("非洲", "非洲部落艺术,大胆色块,几何纹样,木雕质感", "彩色蜡染长裙", ["草原夕阳下", "集市中", "金合欢树下"]),
    "拉美壁画": ("20世纪墨西哥", "墨西哥壁画,里维拉弗里达风格,浓烈色彩", "墨西哥刺绣长裙配花冠", ["仙人掌花园", "彩色小镇街道", "市场中"]),
    "俄罗斯巡回": ("19世纪俄国", "巡回展览画派,列宾式写实,忧郁氛围", "俄式长裙配披肩", ["桦树林", "雪原小屋旁", "河边黄昏"]),
    "北欧绘画": ("19世纪北欧", "北欧绘画,清冷光线,极简构图", "浅色长裙", ["峡湾边", "白色房间窗边", "夏夜草原"]),
}

POSES = [
    "正面端坐", "侧身而坐回眸", "站立回头", "背对观者看向远方", "四分之三侧脸",
    "低头抚琴", "举扇半遮面", "提篮漫步", "凭栏远眺", "翩翩起舞水袖扬起",
    "执笔作画", "捧书阅读", "举杯邀月", "撑伞行走", "临水照影",
    "仰头望月", "侧卧榻上", "回身招手", "双手合十祈祷", "扬手撒花瓣",
    "抱琵琶半遮面", "吹笛侧影", "研墨低头", "插花侧坐", "倚门而立",
]
FACE_DIRS = ["正面", "左侧脸", "右侧脸", "背影", "回眸", "低头", "仰头"]
MEDIUMS = ["油画", "水彩", "水墨", "岩彩", "蛋彩画", "粉彩", "版画", "壁画", "细密画", "海报画"]
COMPOSITIONS = ["立轴构图", "横卷构图", "圆形构图", "半身肖像", "全身像", "特写肖像", "远景小人物"]


def pick_painting(rng, school="", era=""):
    names = list(SCHOOLS)
    if school:
        names = [n for n in names if school in n] or names
    if era:
        names = [n for n in names if era in SCHOOLS[n][0]] or names
    name = rng.choice(names)
    era_region, style, costume, scenes = SCHOOLS[name]
    scene = (f"{era_region}绘画作品:{style},{rng.choice(MEDIUMS)},"
             f"{rng.choice(COMPOSITIONS)},她在{rng.choice(scenes)},"
             f"{rng.choice(POSES)},{rng.choice(FACE_DIRS)},画中人物是参考图中的同一个女人,保留她的面部特征")
    return name, scene, costume


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=6)
    ap.add_argument("--strength", type=float, default=0.55)
    ap.add_argument("--school", default="", help="指定流派关键词,如 印象派/浮世绘")
    ap.add_argument("--era", default="", help="指定年代地区关键词,如 唐代/法国")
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
        out = ROOT / "output" / "heroine_painting" / f"{date.today():%Y%m%d}"
    elif profile.is_none:
        out = ROOT / "output" / "generic_painting" / f"{date.today():%Y%m%d}"
    else:
        out = ROOT / "output" / "characters" / profile.name / "painting" / f"{date.today():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    gen = None if args.dry_run else ImageGenerator({"output_dir": str(out)})
    rng = random.Random()

    picks, seen = [], set()
    while len(picks) < args.count:
        item = pick_painting(rng, args.school, args.era)
        if item[0] not in seen or args.school:
            seen.add(item[0])
            picks.append(item)
    for name, scene, costume in picks:
        if profile.is_none:
            scene = scene.replace("画中人物是参考图中的同一个女人,保留她的面部特征",
                                  "画中人物为通用成年女性,不锁定具体人物身份")
        elif profile.name != "heroine":
            scene = scene.replace("画中人物是参考图中的同一个女人,保留她的面部特征",
                                  "画中人物是参考图中的同一个人,保留其面部特征")
        if args.dry_run:
            prompt = build_solo_prompt(profile, scene=scene, outfit=costume)
            ref_list = select_refs(profile, scene=scene, outfit=costume)
            print(f"[{name}] character={profile.name} refs={[str(x) for x in ref_list]}")
            print(f"prompt: {prompt}")
            continue
        r = gen.generate_portrait(scene, costume, strength=args.strength,
                                  character=args.character)
        path = r.get("result", {}).get("image_path") or r.get("error")
        print(f"[{name}] {costume} -> {path}")


if __name__ == "__main__":
    main()
