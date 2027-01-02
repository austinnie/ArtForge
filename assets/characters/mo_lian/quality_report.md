# mo_lian 人物包质量报告

- trigger: `mo_lian`  保留 11 张 / 拒绝 2 张
- 参考图 4 张,dataset `dataset/10_mo_lian`
- 摄入上限 --max-images: 30(保留 11 / 拒绝 2)
- 已有 references 优先保留: 06_autumn_park.png, 08_city_night.png

## references 入选(评分制)
- 06_autumn_park.png: 930.0 分(已有profile references优先保留;脸部/半身近景(肖像);清晰度百分位90)
- 08_city_night.png: 726.0 分(已有profile references优先保留;脸部/半身近景(肖像);清晰度百分位70)
- 03_champagne_dress.png: 32.0 分(脸部/半身近景(肖像);清晰度百分位100)
- 04_wool_dress.png: 28.0 分(脸部/半身近景(肖像);清晰度百分位80)

## 拒绝
- 10_cafe_smile.png: 近重复(同一画面)
- 11_autumn_street.png: 完全重复