# synthetic_lin_xiaoman input 测试集

完全虚构的成年女性人物「林小满」测试图，由 AI 生成，不对应任何真人，无真人授权问题。

## 图片
- `01_cafe_front.webp` — 咖啡馆正面半身，浅色针织衫
- `02_library_turn.webp` — 图书馆侧身转头，酒红针织连衣裙
- `03_seaside_bench_full.webp` — 海边长椅全身，风衣配长裙
- `04_office_window_45.webp` — 办公室落地窗 45 度侧脸，白衬衫配长裙

`captions.json` 与图片一一对应，只写服装、场景、姿势和构图。

## 说明
只有 4 张，是最小测试集，用于验证 character_pipeline 的 prepare / check / generate --dry-run 流程。正式训练建议扩到 15-20 张：补左右侧脸、45 度侧脸、不同表情、日常休闲装、非办公室场景、不同季节服装，以及更多半身/全身构图。

## PC 复跑命令
```bat
cd /d E:\SD_OpenVINO\ArtForge
python scripts\character_pipeline.py prepare --input input\synthetic_lin_xiaoman --name linxiaoman --trigger linxiaoman --glasses never --i-have-authorization
python scripts\character_pipeline.py check --name linxiaoman
python scripts\character_pipeline.py generate --name linxiaoman --scene "咖啡馆" --outfit "浅色针织衫配长裙" --pose "正面半身看镜头" --dry-run
```

注意：`--i-have-authorization` 在这里表示虚构人物、无真人肖像授权问题；换真人照片时必须本人或书面授权。input 图片不要默认提交 git。
