#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""批量生成姿态库: 每种姿态生成一张干净背景的姿态源图,存 assets/poses/。

之后 heroine_pose.py --pose-dir assets\\poses 随机抽姿态出图。
用法:
    python scripts/heroine_pose_library.py            # 全部姿态各1张
    python scripts/heroine_pose_library.py --only 瑜伽 # 只生成某组
    python scripts/heroine_pose_library.py --force    # 已有也重生成
"""
import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

POSE_GROUPS = {
    "日常": [
        ("站立回眸", "站立,身体微侧,回头看向镜头,单手撩头发"),
        ("行走抓拍", "自然行走中,裙摆微扬,看向镜头微笑"),
        ("倚墙站立", "倚靠墙壁站立,双臂自然垂放,侧脸看向远方"),
        ("坐椅交腿", "坐在椅子上,双腿交叠,单手托腮看向镜头"),
        ("蹲下系鞋带", "蹲下系鞋带,抬头看向镜头"),
        ("伸懒腰", "双手高举伸懒腰,闭眼微笑"),
        ("撑伞回头", "撑伞行走,回头看向镜头"),
        ("抱书站立", "双手抱书于胸前,站立微笑"),
    ],
    "瑜伽": [
        ("树式", "瑜伽树式,单腿站立,双手合十举过头顶"),
        ("下犬式", "瑜伽下犬式,身体呈倒V形"),
        ("战士二式", "瑜伽战士二式,双臂平展,弓步"),
        ("鸽子式", "瑜伽鸽子式,坐姿后弯,单腿前屈"),
        ("坐姿扭转", "瑜伽坐姿扭转,上身转向一侧"),
        ("猫牛式", "瑜伽猫牛式,四点跪姿拱背"),
        ("侧板式", "瑜伽侧板式,单臂支撑,身体侧直"),
        ("冥想坐姿", "盘腿冥想,双手结印放膝上,闭眼"),
    ],
    "舞蹈": [
        ("水袖扬起", "古典舞水袖扬起,身体旋转"),
        ("芭蕾阿拉贝斯克", "芭蕾阿拉贝斯克,单腿后抬,双臂展开"),
        ("爵士舞定格", "爵士舞动作定格,单手叉腰,身体律动"),
        ("扇子舞", "手持折扇半遮面,古典舞姿态"),
    ],
    "生活": [
        ("凭栏远眺", "双手扶栏杆,看向远方,侧影"),
        ("临水照影", "蹲在水边,手指轻触水面"),
        ("捧花回眸", "双手捧花,回眸微笑"),
        ("骑行回头", "骑自行车,回头看向镜头"),
        ("抚琴侧坐", "侧坐抚琴,低头专注"),
        ("举杯邀月", "举杯向月,仰头"),
        ("撒花瓣", "扬手撒花瓣,花瓣飘落中微笑"),
        ("插花侧坐", "侧坐插花,手持花枝"),
    ],
    "运动": [
        ("跑步冲刺", "跑步冲刺姿态,双臂摆动,双腿腾空"),
        ("跳绳", "跳绳腾空瞬间,绳子在脚下"),
        ("拉伸压腿", "站立压腿拉伸,单腿抬高扶栏杆"),
        ("拳击出拳", "拳击出拳姿态,戴拳击手套"),
        ("滑板滑行", "踩滑板滑行,双臂平衡"),
        ("攀岩", "攀岩姿态,手抓岩点,身体贴墙"),
        ("射箭", "拉弓射箭姿态,侧身瞄准"),
        ("高尔夫挥杆", "高尔夫挥杆完成姿态"),
    ],
    "职场": [
        ("抱文件行走", "抱文件快步行走,职业装"),
        ("白板讲解", "站在白板前讲解,手持记号笔指向图表"),
        ("打电话站立", "站立打电话,单手插兜"),
        ("推行李箱", "拉行李箱行走,回头微笑"),
        ("端咖啡", "端咖啡杯站立,另一手拿手机"),
    ],
    "动态": [
        ("跳跃腾空", "跳跃腾空,双腿弯曲,双臂高举"),
        ("转圈裙摆", "原地转圈,裙摆飞扬"),
        ("踢腿", "高踢腿动作,芭蕾式"),
        ("下腰", "舞蹈下腰动作,身体后弯"),
        ("跪坐", "跪坐姿态,双手放膝上"),
        ("侧躺", "侧躺姿态,单手撑头"),
        ("爬楼梯回头", "上楼梯回头看向镜头"),
        ("荡秋千", "坐秋千荡起,双腿前伸"),
    ],
    "季节": [
        ("雪地捧雪", "雪地中双手捧雪,哈气微笑"),
        ("海边踏浪", "海边赤脚踏浪,裙摆沾水"),
        ("樱花下仰头", "樱花树下仰头,花瓣落在发间"),
        ("枫叶林行走", "枫叶林中行走,手接落叶"),
        ("雨中伸手", "雨中伸手接雨滴,仰头微笑"),
    ],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="只生成某组: 日常/瑜伽/舞蹈/生活")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    from skills.image_generator.skill import ImageGenerator
    poses_dir = ROOT / "assets" / "poses"
    poses_dir.mkdir(parents=True, exist_ok=True)
    tmp_out = ROOT / "output" / "pose_library_tmp"
    tmp_out.mkdir(parents=True, exist_ok=True)
    gen = ImageGenerator({"output_dir": str(tmp_out)})

    for group, poses in POSE_GROUPS.items():
        if args.only and group != args.only:
            continue
        for name, desc in poses:
            dest = poses_dir / f"{group}_{name}.png"
            if dest.exists() and not args.force:
                print(f"跳过(已有) {dest.name}")
                continue
            scene = f"干净纯色背景前,{desc},全身照,从头到脚完整入镜,脚部清晰可见,人物占画面高度九成,竖构图,不要裁切身体"
            outfit = "修身运动服" if group == "瑜伽" else "日常修身服装"
            r = gen.generate_portrait(scene, outfit, strength=0.6)
            path = r.get("result", {}).get("image_path")
            if path:
                from PIL import Image
                Image.open(path).convert('RGB').save(dest)  # 真png,不是改名
                print(f"生成 {dest.name}")
            else:
                print(f"失败 {name}: {r.get('error')}")


if __name__ == "__main__":
    main()
