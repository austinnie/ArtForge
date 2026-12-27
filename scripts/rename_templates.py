#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""style模板改名: media-generation长名 -> 有意义中文名。
用法: python scripts/rename_templates.py
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STYLE = ROOT / "assets" / "templates" / "style"

NAMES = {
    "img2img_03_20261227_134050": "波普瑜伽",
    "img2img_14_20261227_141055": "海边泳衣张臂",
    "img2img_15_20261227_141112": "瑜伽侧板海边",
    "media-generation-0-00fe1bed-b4e3-447e-9795-5d792e61431f": "泳衣扶栏微侧",
    "media-generation-0-1a8bc68b-542c-4f5e-9f7a-1c56e27261da": "沙滩行走",
    "media-generation-0-2cacca00-4a97-445e-b7cd-373eae7c5a9a": "办公室坐姿",
    "media-generation-0-2ce9b877-716a-4a1a-87ea-8d9084a41ac0": "咖啡馆针织裙坐",
    "media-generation-0-2d48b9bb-4c32-44c5-bb6d-2feea00b3a3f": "办公室衬衫裙坐",
    "media-generation-0-2de0e775-003d-4d30-a438-2810b8c85a65": "雨街撑伞背面",
    "media-generation-0-2ed6fa93-5261-4d07-b94c-e236060d3cf9": "动漫办公室",
    "media-generation-0-366e533f-d97d-4731-b316-e8906c330eeb": "秋日街道风衣",
    "media-generation-0-3adf022a-b594-4d0d-8559-837af78432bc": "动漫汉服",
    "media-generation-0-43cff0c1-07fb-4f76-a4e1-9721b85d308c": "汉服月洞门回眸",
    "media-generation-0-4b107363-f785-4165-8102-016a711a9b34": "海边瑜伽站",
    "media-generation-0-538db998-27a9-4507-b28f-bf5f3f953a3f": "办公室落地窗侧身",
    "media-generation-0-5e95093b-c677-4e66-89b7-cc59d442a5fa": "海边泳衣回眸",
    "media-generation-0-6bee9aa6-d936-4e47-9426-4861908e23cc": "毛衣沙发",
    "media-generation-0-7bcd54dd-7232-4d4e-aa34-e23fe1c84a11": "仿生都市夜景",
    "media-generation-0-8dc79383-fa15-4711-bae9-dc86f033ec3f": "侧身看海标准",
    "media-generation-0-8fadbdec-a72f-447f-b9a2-a84820950e35": "白衬衫站立",
    "media-generation-0-c7d67967-eb54-43b2-98a5-e359330a63f2": "仿生实验室",
    "media-generation-0-c9daa2e3-67f6-4dac-820b-6a5c6a28a6bf": "办公室走廊回眸",
    "media-generation-0-cafa0d15-a5c0-4f47-bfe3-0a7c2618e0f3": "夜街回眸",
    "media-generation-0-d1992df0-b43a-4810-a0bf-d400cc30d7de": "白衬衫近景",
    "media-generation-0-d7271716-ce95-44a6-bd68-b3fb8a3a4c1d": "汉服石桥背面",
    "media-generation-0-d97916db-5fee-4031-83f3-098d76cae6ce": "办公室回眸",
    "media-generation-0-de2a3cd3-3fce-4107-ba2b-a2e05c3514b7": "码头回眸",
    "media-generation-0-dea9e9a9-9788-4a3d-bfbb-add5b0e2c1fa": "海边瑜伽背面",
    "media-generation-0-e5ffe212-46ad-4f3c-a0c9-eb7a4f53a092": "汉服园林侧身",
    "media-generation-0-f90e8242-b1c2-49f4-b9b1-a303b1b33a8d": "办公室落地窗背面",
    "media-generation-0-fafc1cf7-2d4a-4f2c-862d-6357b438ba5d": "咖啡馆针织裙侧身",
    "media-generation-3d-cg-0-023e0b0f-bfd4-4d5b-9eb0-075ba0f57e89": "FF爱丽丝式",
    "media-generation-3d-cg-0-09b34659-1e52-4bab-a6ef-0dac482d7377": "FF尤娜式",
    "media-generation-3d-cg-0-195f513f-e882-46b8-ba44-e6092c77cab8": "FF蒂法正面",
    "media-generation-3d-cg-0-7159649a-7f8a-4891-9f8e-66dba67c895e": "FF雷霆式旧",
    "media-generation-3d-cg-0-e28accc6-44e3-43eb-94f4-f99916ff02f4": "FF蒂法式旧",
    "media-generation-3d-cg-0-ee37ffc7-a9b2-43e3-a99d-8dbc90197cef": "FF雷霆重做",
    "media-generation-3d-cg-0-f1ac4d97-0794-4760-935e-28f399bb323e": "FF蒂法重做",
    "media-generation-3d-cg-0-f315c78c-4fee-47a3-8171-013782c92337": "FF蒂法侧身回眸",
}

done = 0
for f in sorted(STYLE.glob("*.png")):
    new = NAMES.get(f.stem)
    if new:
        f.rename(STYLE / f"{new}.png")
        print(f"{f.name} -> {new}.png")
        done += 1
print(f"改名 {done} 张")
