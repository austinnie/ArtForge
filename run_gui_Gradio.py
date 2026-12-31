
"""ArtForge GUI 启动入口 (Gradio 多选版)
用法: python run_gui_Gradio.py
"""
import sys
import socket
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

if __name__ == "__main__":
    import gradio as gr
    
    # 尝试加载预设
    presets_by_cat = {}
    try:
        from core.prompt_builder import PromptBuilder
        builder = PromptBuilder()
        presets_by_cat = builder.list_presets() or {}
    except Exception as e:
        print(f"️ 加载预设失败: {e}")

    cats = list(presets_by_cat.keys()) or ["yokai"]
    
    lan_ip = get_lan_ip()
    print()
    print("=" * 64)
    print("   ArtForge Gradio GUI (多选版)")
    print("=" * 64)
    print()
    print(f"   本机访问:   http://127.0.0.1:7860")
    print(f"   局域网访问: http://{lan_ip}:7860")
    print()
    print("=" * 64)
    print()

    # 构建支持多选的界面
    with gr.Blocks(theme=gr.themes.Soft()) as demo:
        gr.Markdown("# 🎎 ArtForge · 东方艺术生成工坊 (支持多选)")
        
        with gr.Row():
            with gr.Column(scale=1):
                # 多选分类
                cat_dropdown = gr.Dropdown(
                    choices=cats, 
                    value=[cats[0]] if cats else [], 
                    label="主题分类 (多选)", 
                    multiselect=True
                )
                # 多选预设
                preset_dropdown = gr.Dropdown(
                    choices=[], 
                    value=[], 
                    label="预设 (多选，根据分类自动更新)", 
                    multiselect=True
                )
                engine = gr.Dropdown(choices=["pollinations", "agnes", "siliconflow"], value="pollinations", label="引擎")
                composition = gr.Radio(choices=["vertical", "horizontal", "byobu", "fan", "album"], value="vertical", label="画幅")
                seal_scheme = gr.Dropdown(choices=["classic", "contrast", "luxury", "minimal"], value="contrast", label="印章方案")
                language = gr.Dropdown(choices=["auto", "chinese", "japanese"], value="auto", label="题词语言")
                seed = gr.Number(value=-1, label="随机种子 (-1=随机)")
                
                aging = gr.Checkbox(value=True, label="做旧")
                inscription = gr.Checkbox(value=True, label="题词")
                seal = gr.Checkbox(value=True, label="印章")
                watermark = gr.Checkbox(value=True, label="水印")
                scroll = gr.Checkbox(value=True, label="装")
                
                btn = gr.Button(" 批量生成", variant="primary")
            
            with gr.Column(scale=2):
                output_img = gr.Image(label="预览 (显示最后一张)", type="filepath")
                log_box = gr.Textbox(label="执行日志", lines=10, interactive=False)

        # 联动逻辑：分类改变时更新预设列表
        def update_presets(selected_cats):
            if not selected_cats:
                return gr.update(choices=[], value=[])
            # 收集所有选中分类下的预设
            all_presets = set()
            for cat in selected_cats:
                all_presets.update(presets_by_cat.get(cat, []))
            return gr.update(choices=list(all_presets), value=list(all_presets)[:1] if all_presets else [])

        cat_dropdown.change(fn=update_presets, inputs=cat_dropdown, outputs=preset_dropdown)

        # 生成逻辑 (简化版，实际需调用你的核心模块)
        def generate(selected_cats, selected_presets, engine, composition, seal_scheme, language, seed, aging, inscription, seal, watermark, scroll):
            if not selected_cats or not selected_presets:
                return None, "⚠️ 请至少选择一个分类和一个预设！"
            
            log = f"开始批量生成\n分类: {selected_cats}\n预设: {selected_presets}\n"
            # 这里需要接入你实际的生成逻辑 (参考 Tkinter 版中的 _generate_worker)
            # 由于 Gradio 是 Web 界面，批量生成建议返回最后一张图的路径
            log += "✅ 生成逻辑待接入 (请参考 Tkinter 版的批量生成代码)\n"
            return None, log

        btn.click(fn=generate, inputs=[cat_dropdown, preset_dropdown, engine, composition, seal_scheme, language, seed, aging, inscription, seal, watermark, scroll], outputs=[output_img, log_box])

        # ===== 女主生成页签 =====
        with gr.Tab("女主生成"):
            with gr.Row():
                with gr.Column(scale=1):
                    try:
                        sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
                        from character_resolver import available_characters
                        _chars = available_characters(PROJECT_ROOT)
                    except Exception:
                        _chars = ["heroine", "male", "none"]
                    h_character = gr.Dropdown(choices=_chars, value="heroine",
                                              label="人物 (character)")
                    h_category = gr.Dropdown(
                        choices=["随机", "办公室", "运动", "瑜伽", "骑行", "日常", "居家", "出行", "海边"],
                        value="随机", label="生活类别")
                    h_source = gr.Radio(choices=["life", "preset", "mix"], value="mix",
                                        label="来源 (life=生活 preset=预设 mix=混合)")
                    h_count = gr.Slider(1, 12, value=4, step=1, label="张数")
                    h_strength = gr.Slider(0.3, 0.9, value=0.6, step=0.05, label="strength (越低越像)")
                    h_scene = gr.Textbox(label="指定场景 (可选,填了忽略随机)", placeholder="夜晚茶室窗边撩头发看向镜头")
                    h_outfit = gr.Textbox(label="指定服装 (可选)", placeholder="白色修身衬衫配黑色高腰包臀裙")
                    h_btn = gr.Button("生成女主图", variant="primary")
                with gr.Column(scale=2):
                    h_gallery = gr.Gallery(label="生成结果", columns=4)
                    h_log = gr.Textbox(label="日志", lines=8, interactive=False)

            def heroine_generate(character, category, source, count, strength, scene, outfit):
                import random
                from datetime import date
                sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
                import heroine_daily as hd
                from character_resolver import output_dir, resolve_character
                from skills.image_generator.skill import ImageGenerator
                profile = resolve_character(character or "heroine",
                                            root=PROJECT_ROOT)
                out = output_dir(profile, "daily", root=PROJECT_ROOT)
                out.mkdir(parents=True, exist_ok=True)
                gen = ImageGenerator({"output_dir": str(out)})
                rng = random.Random()
                presets = hd.load_presets() if source != "life" else []
                logs, imgs = [f"character={profile.name} 输出目录: {out}"], []
                if scene:
                    picks = [("自定义", scene, outfit or "日常修身服装")]
                else:
                    picks, seen = [], set()
                    while len(picks) < int(count):
                        if presets and (source == "preset" or rng.random() < 0.5):
                            item = hd.pick_preset(rng, presets)
                        else:
                            item = hd.pick(rng, "" if category == "随机" else category)
                        if item not in seen:
                            seen.add(item)
                            picks.append(item)
                for cat, sc, of in picks:
                    r = gen.generate_portrait(sc, of or "与场景搭配的服装", strength=float(strength), character=profile.name)
                    path = r.get("result", {}).get("image_path")
                    logs.append(f"[{cat}] {of} / {sc} -> {path or r.get('error')}")
                    if path:
                        imgs.append(path)
                return imgs, "\n".join(logs)

            h_btn.click(fn=heroine_generate,
                        inputs=[h_character, h_category, h_source, h_count, h_strength, h_scene, h_outfit],
                        outputs=[h_gallery, h_log])


        with gr.Tab("技能中心"):
            _skills = sorted(d.name for d in (PROJECT_ROOT/"skills").iterdir() if d.is_dir() and (d/"skill.py").exists())
            sk_dd = gr.Dropdown(choices=_skills, label=f"选择技能 (共 {len(_skills)} 个)")
            sk_img = gr.Image(type="filepath", label="输入图片(可选)")
            sk_prompt = gr.Textbox(label="提示词(可选)")
            sk_params = gr.Code(label="参数 JSON", language="json", value="{}")
            sk_btn = gr.Button("🚀 执行", variant="primary")
            sk_out = gr.Textbox(label="结果", lines=10)
            def _run_skill(name, img, prompt, params):
                import json as _j
                kw = _j.loads(params or "{}")
                if prompt: kw.setdefault("prompt", prompt)
                if img: kw.update(image_path=img, input_path=img, image=img)
                from markflow.cli.commands import execute_skill
                return str(execute_skill(name, **kw))[:4000]
            sk_btn.click(fn=_run_skill, inputs=[sk_dd, sk_img, sk_prompt, sk_params], outputs=sk_out)
    demo.launch(
        server_name="0.0.0.0",
        server_port=int(__import__("os").environ.get("GRADIO_SERVER_PORT",7860)),
        inbrowser=True,
        show_error=True,
    )

