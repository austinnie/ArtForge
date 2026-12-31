# Heroine Input 示例集

这是从现有女主资产自动提取的 `character_pipeline.py --input` 示例集。图片为原文件复制，未压缩、未转码；原资产保留不动。

## 来源

- 图片来源：`E:\SD_OpenVINO\ArtForge\assets\portrait\*.png`（9 张参考 PNG）
- Caption 依据：`assets\portrait\dataset\10_heroine\*.txt` 与 `assets\portrait\portrait.json`
- 未放入 `dataset\10_heroine` 的同名 JPG，避免同一图片 PNG/JPG 重复。
- `captions.json` 只记录服装、场景、姿势与构图，不写身份推测。

## 图片清单与用途

| 文件 | 尺寸 | 大小（字节） | 用途 |
|---|---:|---:|---|
| `01_face_standard.png` | 1152x2048 | 1577059 | 正面标准脸、主锁脸参考 |
| `02_face_yoga.png` | 917x2048 | 138675 | 正面脸型辅助参考 |
| `03_face_kimono.png` | 911x2048 | 1242782 | 和服造型与正面脸参考 |
| `04_angle_bench_turn.png` | 1152x2048 | 2123124 | 海边长椅侧身转头角度 |
| `05_angle_office.png` | 1152x2048 | 2064810 | 办公装角度参考 |
| `06_office_1_window.png` | 1152x2048 | 2243145 | 办公装全身、落地窗站姿 |
| `07_office_2_desk.png` | 1152x2048 | 2380645 | 办公桌前坐姿 |
| `08_office_3_corridor.png` | 1152x2048 | 2416942 | 走廊行走回头 |
| `09_office_4_meeting.png` | 1152x2048 | 2163107 | 会议室站姿 |

验证结果：共 9 张，短边均不低于 911px，MD5 互不重复，`captions.json` 与 9 张图片一一对应。

## 当前缺口

推荐 input 为 15-20 张；本示例只有 9 张，还差约 6-11 张。主要缺口：

- 左侧脸、右侧脸、45 度侧脸近照各至少 1 张
- 自然微笑、平静、大笑等不同表情
- 日常休闲装、针织衫/长裙、风衣、运动装等非办公服装
- 咖啡馆、街道、公园、海边、居家等非办公室场景
- 不同季节服装与室内外光线
- 更多半身和全身构图，避免办公装同服装占比过高

下一人物照此准备：新建一个独立 input 文件夹，放同一人的 15-20 张授权照片，角度、服装、场景、表情和构图尽量丰富；脸清晰、无遮挡、短边至少 512px；不要多人合影、墨镜、口罩、强滤镜或几乎相同的连拍。可选放入同格式 `captions.json`。

## 运行 prepare

确认本人或书面授权后，由使用者自行加上 `--i-have-authorization`：

```bat
cd /d E:\SD_OpenVINO\ArtForge
python scripts\character_pipeline.py prepare --input input\heroine_input --name heroine --trigger heroine --glasses never --i-have-authorization
python scripts\character_pipeline.py check --name heroine
```

注意：本目录只是 input 示例集。不要在未确认授权时运行 prepare；不要用它覆盖现有女主包。input 图片包含人物照片，不应默认提交到 Git。
