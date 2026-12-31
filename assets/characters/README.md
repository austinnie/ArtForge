# 人物专属画像流水线

换一个人物即可用。只处理本人或书面授权人物,不做性化/人体艺术生成。

现有女主是「参考图锁脸 + kohya 格式数据集」,没有已训练 LoRA 权重;
本流水线把同一机制抽成通用人物包,LoRA 为可选增强(云端训练)。

## 准备照片

- 10-30 张,多角度(正/侧/转头)、多服装、多场景,脸清晰、无遮挡
- 短边 >= 512px;重复/近重复/低清会被自动拒绝并写入质量报告
- 可选 `captions.json` 放在照片目录:`{"文件名.jpg": "服装, 场景, 姿势"}`
  (只写服装/场景/姿势,不写身份特征)

## 命令(ArtForge 根目录)

```bat
python scripts\character_pipeline.py prepare --input D:\photos\alice --name alice --trigger aliceperson --glasses never --i-have-authorization
python scripts\character_pipeline.py check --name alice
python scripts\character_pipeline.py generate --name alice --scene "海边长椅,黄昏" --outfit "浅色针织衫配长裙" --pose "侧身转头看镜头" --dry-run
python scripts\character_pipeline.py generate --name alice --scene "咖啡馆" --outfit "酒红针织连衣裙"
python scripts\character_pipeline.py train-config --name alice
python scripts\character_pipeline.py list
```

`--glasses`:`never` 无眼镜 / `always` 细框眼镜 / `as_reference` 与参考图一致。

## 人物包结构

```
assets/characters/<name>/
  character.json          trigger/特征/默认服装场景/禁止项/眼镜规则
  references/             锁脸参考图
  dataset/10_<name>/      kohya 数据集(jpg + caption txt)
  quality_report.md       筛选/去重报告
  training/               kohya 配置 + Colab notebook + dataset.zip
  lora/                   训练好的权重(可选)
```

## LoRA 训练(可选)

本地无独显,不要本机训练。`train-config` 后把
`training/train_colab.ipynb` 与 `training/dataset.zip` 上传 Colab(T4),
逐格运行,下载 `<name>_lora.safetensors` 放回 `lora/`,
再把 `character.json` 的 `lora_path` 填上。云端 Agnes 参考图锁脸不依赖 LoRA,
不训练也能生成专属画像。
