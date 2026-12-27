# 女主建模数据集（日常装）

触发词: heroine
图片: 9 张已认可参考图（脸部标准/瑜伽/和服/长椅侧身/办公装四图）
每图同名 .txt 为打标。

## 本地 LoRA 训练（kohya sd-scripts 示例参数）
- 底模: 任意 SD1.5/SDXL 写实底模（与本地 SD 一致）
- resolution 1024, batch 1, lr 1e-4 (unet) / 5e-5 (text encoder)
- epoch 10, save every 2 epoch, network dim 32, alpha 16
- 数据目录指向本文件夹，文件夹名 10_heroine 表示每图重复 10 次

## 不训练也能用
scripts/portrait_reference.py 提供参考图路径与提示词拼装，
配合 image_generator 的 reference 模式或本地 IP-Adapter 直接出图。
