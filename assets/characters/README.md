# 人物目录(统一:一人一目录)

所有人物只放这里,不再分 character_templates / input 两处:

```
assets/characters/<name>/
  profile.json        唯一配置(模板定义+正式配置,status: template|ready)
  references/         锁脸参考图
  input/              原始照片集(可选,prepare 默认读这里)
  dataset/10_<name>/  kohya 数据集(prepare 生成,可选)
  training/           LoRA 配置/Colab notebook(可选)
  lora/               训练权重(可选)
output/characters/<name>/<mode>/<YYYYMMDD>/   生成结果(mode=daily/painting/pose/portrait/manga)
```

- status=template:数字员工模板,参考图少;扩到 15-20 张放入 `input/` 后
  `python scripts\character_pipeline.py prepare --name <name> --i-have-authorization`
  自动转 ready(可省略 --input)。
- status=ready:正式人物包,可在 daily/painting/pose/manga 用 `--character <name>` 切换。
- heroine 默认女主、male 男主也在此目录;旧 `assets/portrait*` 已移回收站,代码仅保留 fallback,不依赖其存在。
- 输出统一 `output/characters/<name>/<mode>/<YYYYMMDD>/`(heroine 亦然);历史 `output/heroine*`、`output/manga/<日期>` 不移动。漫画状态 `output/characters/<name>/manga/story_state.json`(旧位置仅兼容读取)。
- character.json 仅旧脚本兼容副本,新配置只改 profile.json。
- 只处理本人或书面授权人物/虚构人物,不做性化生成。
