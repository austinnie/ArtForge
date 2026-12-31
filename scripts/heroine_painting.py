#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""女主绘画流水线: 把女主表现到古今中外各种画作里。

维度: 年代/地区/流派 x 媒介 x 构图 x 场景,完全随机组合。
脸部身份由人物参考图锁定,画风随流派变化。
用法:
    python scripts/heroine_painting.py --count 6
    python scripts/heroine_painting.py --school 印象派 --count 4
    python scripts/heroine_painting.py --era 唐代
输出: 所有人物(含 heroine)=output/characters/<name>/painting/<日期>/; none=output/generic/painting/<日期>/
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

# ---- 扩池(2026-12-31): 新流派 + 姿势扩充 ----
SCHOOLS.update({
    "青绿山水": ("宋代中国", "青绿山水,石青石绿,千里江山图式", "青绿色襦裙配披帛", ["江山楼阁间", "云雾山巅", "江边渡口"]),
    "工笔重彩": ("现代中国", "工笔重彩,矿物颜料层层罩染,金线勾勒", "华丽满绣汉服", ["牡丹屏风前", "荷塘月色中", "梅花树下"]),
    "剪纸艺术": ("中国民间", "剪纸艺术,红色镂空,对称纹样", "红色袄裙配绣花鞋", ["喜鹊登梅纹样中", "窗花边框内", "灯笼纹样间"]),
    "刺绣画": ("苏州中国", "苏绣风格,丝线光泽,细腻针脚", "素色旗袍配披肩", ["绣绷花鸟间", "江南园林", "太湖石旁"]),
    "彩铅插画": ("现代", "彩色铅笔插画,柔和排线,绘本风", "碎花连衣裙", ["绘本小镇街道", "树屋旁", "花田小路"]),
    "数字绘画": ("现代", "数字绘画,厚涂,电影级光影", "现代修身长裙", ["未来都市天台", "星空观测站", "霓虹雨巷"]),
    "新艺术": ("19世纪捷克", "新艺术运动,穆夏式曲线花卉边框", "流苏长裙配花冠", ["花卉圆形边框中", "藤蔓拱门下", "剧院海报构图"]),
    "水彩写生": ("现代欧洲", "透明水彩写生,湿画法晕染,留白", "白色连衣裙配草帽", ["海边小镇", "薰衣草田", "运河桥上"]),
})
POSES.extend(["回身扬袖", "临窗梳妆", "采莲归来", "踏雪寻梅", "倚栏听雨", "举伞回眸",
              "抚琴抬眼", "提灯夜行", "凭窗望月", "花间小憩睁眼"])
# 媒介与流派一致性: 水墨系不用油画,油画系不用水墨
_MEDIUM_BY_KEYWORD = [
    (("水墨", "禅画", "元代"), ["水墨", "水彩"]),
    (("浮世绘", "年画", "剪纸", "波普"), ["版画", "海报画"]),
    (("敦煌", "拜占庭", "壁画"), ["壁画", "岩彩"]),
    (("细密画", "工笔", "日本画", "大和绘", "青绿"), ["岩彩", "细密画", "水彩"]),
    (("文艺复兴", "巴洛克", "洛可可", "新古典", "印象", "野兽", "立体", "超现实"), ["油画", "蛋彩画"]),
]


def pick_painting(rng, school="", era="", avoid_schools=None):
    names = list(SCHOOLS)
    if school:
        names = [n for n in names if school in n] or names
    if era:
        names = [n for n in names if era in SCHOOLS[n][0]] or names
    fresh = [n for n in names if n not in set(avoid_schools or [])]
    name = rng.choice(fresh or names)
    era_region, style, costume, scenes = SCHOOLS[name]
    mediums = next((m for keys, m in _MEDIUM_BY_KEYWORD
                    if any(k in name for k in keys)), MEDIUMS)
    scene = (f"{era_region}绘画作品:{style},{rng.choice(mediums)},"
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
    ap.add_argument("--seed", type=int, default=0, help="0=每次随机(避开近期流派);指定数值可复现")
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
    out = output_dir(profile, "painting", root=ROOT)
    out.mkdir(parents=True, exist_ok=True)
    print(f"输出目录: {out}")
    gen = None if args.dry_run else ImageGenerator({"output_dir": str(out)})
    seed = args.seed or (time.time_ns() % 2_000_000_000)
    rng = random.Random(seed); print(f"seed={seed}")
    from scene_history import load_history, save_history
    history_path = out.parent / ".scene_history.json"
    history = load_history(history_path)
    avoid_schools = {k.split("|")[1] for k in history if k.startswith("painting|")}

    picks, seen = [], set()
    while len(picks) < args.count:
        item = pick_painting(rng, args.school, args.era, avoid_schools=avoid_schools | seen)
        if item[0] not in seen or args.school:
            seen.add(item[0])
            picks.append(item)
    if picks and not args.dry_run:
        save_history(history_path, history + [f"painting|{n}" for n, _s, _c in picks])
    for name, scene, costume in picks:
        if profile.is_none:
            scene = scene.replace("画中人物是参考图中的同一个女人,保留她的面部特征",
                                  "画中人物为通用成年女性,不锁定具体人物身份")
        elif profile.name != "heroine":
            scene = scene.replace("画中人物是参考图中的同一个女人,保留她的面部特征",
                                  "画中人物是参考图中的同一个人,保留其面部特征")
        # submit35 第3层: scene/costume 过统一门(real_person=bool(getattr(profile, "real_person", True)),
        # ALLOW_ART_NUDE 永不接真人);拦截明确报错跳过该项,不静默
        try:
            scene, _s_info = gate_prompt(scene, real_person=bool(getattr(profile, "real_person", True)))
            costume, _o_info = gate_prompt(costume, real_person=bool(getattr(profile, "real_person", True)))
        except SafetyBlockedError as e:
            print(f"🚫 安全拦截,跳过该项 [{name}]: {e} "
                  f"({format_safety_status()})")
            continue
        _hits = _s_info["hits"] + _o_info["hits"]
        if _hits:
            print(f"[safety] [{name}] 替换命中 {len(_hits)} 处: {_hits}")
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
