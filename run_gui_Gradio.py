"""ArtForge GUI 启动入口 (Gradio 多选版)
用法: python run_gui_Gradio.py

与 PWA 同步原则: 生成逻辑不复制一份, 直接复用 pwa/api.py 的 runner
(_run_generate / _run_heroine / _run_skill), PWA 更新后 Gradio 自动跟随:
- 人物 character / 模式 mode (daily/painting/pose/portrait, manga 走 CLI)
- 输出目录 output/characters/<name>/<mode>/<日期>/ (none 走 output/generic)
- 原图就地引用: source_path/source_rel 指向原图, 生成图回原图父目录,
  不复制进 input/images; 历史污染目录 output/input|images 只读引用,
  生成图改落 output/generic/<flow>/<日期>/
- 单人约束: 只传 1 张参考图 (模板/自定义同理), prompt 带 solo 约束
- 自定义指定场景/服装: LLM 实时生成场景组合 + 历史去重, 失败回退姿态池;
  自定义时 strength 自动封顶 (指定场景 0.45 / 只指定服装 0.5)
- 场景扩池去重: .scene_history.json 近期组合/类别去重, 批次内类别不重复
- 参考强度滑杆: 生图页 ref_strength 0.1-0.9 默认 0.45 (越低越像原图);
  女主页 strength 0.3-0.9 默认 0.6
"""
import asyncio
import base64
import importlib
import os
import socket
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

# 与 pwa/api.py HEROINE_MODES 一致; manga 不走 Web/GUI 生成, 用
# python scripts/heroine_manga.py --character <name> --character2 male
HEROINE_MODES = ("daily", "painting", "pose", "portrait")
_MODE_LABELS = {
    "daily": "daily 生活日常",
    "painting": "painting 绘画",
    "pose": "pose 姿态锁定",
    "portrait": "portrait 肖像",
}
_FALLBACK_CATEGORIES = ["办公室", "运动", "瑜伽", "骑行", "日常", "居家",
                        "出行", "海边", "旅行", "文化", "节日", "自然"]


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _pwa():
    """懒加载 PWA 后端, 复用其 runner 与目录/去重/单人规则。

    UI 构建阶段不导入, api.py 有问题时界面仍能打开, 错误显示在日志里。
    """
    return importlib.import_module("pwa.api")


def _run_pwa_task(store, runner, req) -> dict:
    """在 Gradio 同步回调里跑 PWA 的 async runner, 返回任务 dict。"""
    pwa = _pwa()
    tid = pwa._new_task(store, "gradio")
    asyncio.run(runner(tid, req))
    return store[tid]


def available_characters() -> list:
    try:
        from character_resolver import available_characters as _list
        chars = _list(PROJECT_ROOT)
        if chars:
            return chars
    except Exception as e:
        print(f"加载人物列表失败, 回退默认: {e}")
    return ["heroine", "male", "none"]


def life_categories() -> list:
    """生活类别与 heroine_daily.LIFE 同步 (含扩池的旅行/文化/节日/自然)。"""
    try:
        import heroine_daily as hd
        return list(hd.LIFE.keys())
    except Exception as e:
        print(f"加载生活类别失败, 回退内置列表: {e}")
        return list(_FALLBACK_CATEGORIES)


def heroine_output_dir_text(character, mode) -> str:
    """人物/mode 对应的今日输出目录 (与 PWA /api/characters 一致)。"""
    mode = mode if mode in HEROINE_MODES else "daily"
    try:
        from character_resolver import output_dir, resolve_character
        profile = resolve_character(character or "heroine", root=PROJECT_ROOT)
        return str(output_dir(profile, mode, root=PROJECT_ROOT))
    except Exception as e:
        return f"(输出目录解析失败: {e})"


def _upload_payload(image_path):
    """Gradio 上传文件 -> (base64, 文件名, 大小), 与 PWA 浏览器选文件一致。

    服务端先按文件名+大小在 output/assets 匹配原图: 唯一匹配则原地引用、
    生成图回原目录; 无匹配才按外部上传落 characters/generic。
    想确保回原目录, 优先填 source_path/source_rel。
    """
    if not image_path:
        return None, None, None
    p = Path(image_path)
    raw = p.read_bytes()
    return (base64.b64encode(raw).decode("ascii"), p.name, len(raw))


def heroine_generate(character, mode, category, source, count, strength,
                     template, seed, scene, outfit):
    """女主生成: 直接走 PWA _run_heroine (LLM 自定义场景/去重/单人1图)。"""
    mode = mode if mode in HEROINE_MODES else "daily"
    out_text = heroine_output_dir_text(character, mode)
    try:
        pwa = _pwa()
        req = pwa.HeroineRequest(
            character=character or "heroine",
            mode=mode,
            category="" if category in (None, "", "随机") else category,
            source=source or "mix",
            count=max(1, min(int(count or 4), 12)),
            strength=float(strength),
            scene=(scene or "").strip(),
            outfit=(outfit or "").strip(),
            template=template if template is not None else "auto",
            seed=int(seed or 0),
        )
        task = _run_pwa_task(pwa.HEROINE_TASKS, pwa._run_heroine, req)
    except Exception as e:
        return [], f"❌ 女主生成失败: {type(e).__name__}: {e}", out_text
    if task.get("status") == "error":
        return [], f"❌ {task.get('error')}", out_text
    result = task.get("result") or {}
    images = result.get("images") or []
    logs = [f"character={result.get('character')} mode={result.get('mode')} "
            f"seed={result.get('seed')}",
            f"输出目录: {result.get('output_dir')}",
            "单人约束: 只传 1 张参考图, 画面中只能有一个人"]
    if result.get("scene_source"):
        logs.append(f"场景来源: {result['scene_source']}")
    if req.scene or req.outfit:
        logs.append("自定义指定场景/服装最高优先级; strength 自动封顶 "
                    "(指定场景≤0.45, 只指定服装≤0.5)")
    for im in images:
        logs.append(f"[{im.get('category')}] {im.get('outfit')} / "
                    f"{im.get('scene')} -> {im.get('path')}")
    logs.append(f"✅ 完成 {len(images)} 张")
    return [im["path"] for im in images if im.get("path")], \
        "\n".join(logs), str(result.get("output_dir") or out_text)


def main_generate(selected_cats, selected_presets, presets_by_cat, engine,
                  composition, seal_scheme, language, seed, aging,
                  inscription, seal, watermark, scroll, ref_image,
                  source_path, source_rel, character, mode, ref_strength):
    """生图页批量生成: 每预设走 PWA _run_generate (含原图目录规则)。"""
    if not selected_cats or not selected_presets:
        return None, "⚠️ 请至少选择一个分类和一个预设！"
    preset_cat = {}
    for cat in selected_cats:
        for preset in presets_by_cat.get(cat, []):
            preset_cat.setdefault(preset, cat)
    try:
        pwa = _pwa()
        ref_b64, ref_name, ref_size = _upload_payload(ref_image)
    except Exception as e:
        return None, f"❌ 参考图读取失败: {type(e).__name__}: {e}"
    logs, last_path = [], None
    for preset in selected_presets:
        req = pwa.GenerateRequest(
            preset=preset,
            category=preset_cat.get(preset, selected_cats[0]),
            engine=engine,
            composition=composition,
            seed=None if seed is None or int(seed) < 0 else int(seed),
            use_scroll=bool(scroll),
            use_aging=bool(aging),
            use_inscription=bool(inscription),
            use_seal=bool(seal),
            use_watermark=bool(watermark),
            seal_scheme=seal_scheme,
            language=language,
            reference_image=ref_b64,
            ref_strength=max(0.1, min(0.9, float(ref_strength))),
            source_rel=(source_rel or "").strip() or None,
            source_path=(source_path or "").strip() or None,
            source_filename=ref_name,
            source_size=ref_size,
            character=(character or "").strip() or None,
            mode=(mode or "").strip() or None,
        )
        try:
            task = _run_pwa_task(pwa.TASKS, pwa._run_generate, req)
        except Exception as e:
            logs.append(f"[{preset}] ❌ {type(e).__name__}: {e}")
            continue
        if task.get("status") == "error":
            logs.append(f"[{preset}] ❌ {task.get('error')}")
            continue
        result = task.get("result") or {}
        last_path = result.get("image_path") or last_path
        logs.append(f"[{preset}] -> {result.get('image_path')} "
                    f"(输出目录 {result.get('output_dir')}, "
                    f"origin={result.get('origin')}, "
                    f"原图={result.get('source_path')})")
    logs.append("原图规则: 有原图生成图回原图父目录 (污染目录 input/images "
                "改落 generic); 无原图填 character 落 characters, 否则 generic")
    return last_path, "\n".join(logs)


def skill_generate(name, img, source_path, source_rel, character, mode,
                   prompt, params, use_strength, strength):
    """技能中心: 走 PWA _run_skill (原图就地/输出目录/参数保护同 PWA)。"""
    import json as _json
    if not name:
        return "⚠️ 请先选择技能"
    try:
        kw = _json.loads(params or "{}")
        if not isinstance(kw, dict):
            return "❌ 参数 JSON 必须是对象, 如 {\"strength\": 0.6}"
    except Exception as e:
        return f"❌ 参数 JSON 解析失败: {e}"
    if use_strength:
        kw.setdefault("strength", float(strength))
    try:
        pwa = _pwa()
        img_b64, img_name, img_size = _upload_payload(img)
        req = pwa.SkillRequest(
            skill=name,
            image=img_b64,
            prompt=prompt or "",
            source_rel=(source_rel or "").strip() or None,
            source_path=(source_path or "").strip() or None,
            source_filename=img_name,
            source_size=img_size,
            character=(character or "").strip() or None,
            mode=(mode or "").strip() or None,
            params=kw,
        )
        task = _run_pwa_task(pwa.SKILL_TASKS, pwa._run_skill, req)
    except Exception as e:
        return f"❌ 技能执行失败: {type(e).__name__}: {e}"
    if task.get("status") == "error":
        return f"❌ {task.get('error')}"
    result = task.get("result") or {}
    lines = [f"技能: {result.get('skill')}",
             f"原图: {result.get('source_path')}",
             f"输出目录: {result.get('output_dir')} "
             f"(origin={result.get('origin')})",
             f"生成图: {result.get('image_path')}"]
    for extra in (result.get("image_paths") or [])[1:]:
        lines.append(f"  另有: {extra}")
    lines.append(f"原始结果: {str(result.get('raw'))[:3000]}")
    return "\n".join(lines)


def build_demo(gr):
    presets_by_cat = {}
    try:
        from core.prompt_builder import PromptBuilder
        presets_by_cat = PromptBuilder().list_presets() or {}
    except Exception as e:
        print(f"加载预设失败: {e}")
    cats = list(presets_by_cat.keys()) or ["yokai"]
    chars = available_characters()
    mode_choices = [(_MODE_LABELS[m], m) for m in HEROINE_MODES]
    char_choices_optional = [("(不指定)", "")] + [(c, c) for c in chars]
    mode_choices_optional = [("(不指定)", "")] + mode_choices

    with gr.Blocks(theme=gr.themes.Soft()) as demo:
        gr.Markdown("# 🎎 ArtForge · 东方艺术生成工坊 (支持多选)")
        gr.Markdown(
            "与 PWA 同步: 人物/mode、单人只传 1 张参考图、自定义场景/服装 "
            "(LLM 实时规划+去重)、原图就地引用生成回原目录。")

        with gr.Tab("生图"):
            with gr.Row():
                with gr.Column(scale=1):
                    cat_dropdown = gr.Dropdown(
                        choices=cats, value=[cats[0]],
                        label="主题分类 (多选)", multiselect=True)
                    preset_dropdown = gr.Dropdown(
                        choices=sorted(presets_by_cat.get(cats[0], [])),
                        value=sorted(presets_by_cat.get(cats[0], []))[:1],
                        label="预设 (多选，根据分类自动更新)",
                        multiselect=True)
                    engine = gr.Dropdown(
                        choices=["pollinations", "agnes", "siliconflow"],
                        value="pollinations", label="引擎")
                    composition = gr.Radio(
                        choices=["vertical", "horizontal", "byobu", "fan",
                                 "album"],
                        value="vertical", label="画幅")
                    seal_scheme = gr.Dropdown(
                        choices=["classic", "contrast", "luxury", "minimal"],
                        value="contrast", label="印章方案")
                    language = gr.Dropdown(
                        choices=["auto", "chinese", "japanese"],
                        value="auto", label="题词语言")
                    seed = gr.Number(value=-1, label="随机种子 (-1=随机)")
                    aging = gr.Checkbox(value=True, label="做旧")
                    inscription = gr.Checkbox(value=True, label="题词")
                    seal = gr.Checkbox(value=True, label="印章")
                    watermark = gr.Checkbox(value=True, label="水印")
                    scroll = gr.Checkbox(value=True, label="装裱")
                    gr.Markdown(
                        "**参考图 / 原图目录**\n\n"
                        "填 source_path/source_rel 则原图就地引用、生成图回"
                        "原图父目录, 不进 input/images; 只上传文件时按文件名"
                        "在 output/assets 匹配原图, 无匹配落 generic/characters。")
                    ref_image = gr.Image(type="filepath",
                                         label="参考图片 (可选, 指定则图生图)")
                    ref_source_path = gr.Textbox(
                        label="PC 本地绝对路径 source_path (可选)",
                        placeholder=r"如 E:\photos\xxx.png")
                    ref_source_rel = gr.Textbox(
                        label="作品库相对路径 source_rel (可选, 相对 output/)",
                        placeholder="如 characters/heroine/daily/20261231/xxx.png")
                    ref_character = gr.Dropdown(
                        choices=char_choices_optional, value="",
                        label="character (无原图时可选)")
                    ref_mode = gr.Dropdown(
                        choices=mode_choices_optional, value="",
                        label="mode (无原图时可选)")
                    ref_strength = gr.Slider(
                        0.1, 0.9, value=0.45, step=0.05,
                        label="参考强度 ref_strength (越低越像原图, "
                              "越高越按主题/预设改; 无参考图不生效)")
                    btn = gr.Button("批量生成", variant="primary")
                with gr.Column(scale=2):
                    output_img = gr.Image(label="预览 (显示最后一张)",
                                          type="filepath")
                    log_box = gr.Textbox(label="执行日志", lines=14,
                                         interactive=False)

            def update_presets(selected_cats):
                if not selected_cats:
                    return gr.update(choices=[], value=[])
                all_presets = set()
                for cat in selected_cats:
                    all_presets.update(presets_by_cat.get(cat, []))
                ordered = sorted(all_presets)
                return gr.update(choices=ordered, value=ordered[:1])

            cat_dropdown.change(fn=update_presets, inputs=cat_dropdown,
                                outputs=preset_dropdown)
            btn.click(
                fn=lambda *a: main_generate(a[0], a[1], presets_by_cat, *a[2:]),
                inputs=[cat_dropdown, preset_dropdown, engine, composition,
                        seal_scheme, language, seed, aging, inscription,
                        seal, watermark, scroll, ref_image, ref_source_path,
                        ref_source_rel, ref_character, ref_mode, ref_strength],
                outputs=[output_img, log_box])

        with gr.Tab("女主生成"):
            with gr.Row():
                with gr.Column(scale=1):
                    h_character = gr.Dropdown(
                        choices=chars,
                        value="heroine" if "heroine" in chars else chars[0],
                        label="人物 (character, none=不锁人物)")
                    h_mode = gr.Dropdown(
                        choices=mode_choices, value="daily",
                        label="模式 mode (manga 走 scripts/heroine_manga.py)")
                    h_out_dir = gr.Textbox(
                        label="输出目录 (output/characters/<人物>/<mode>/<日期>)",
                        value=heroine_output_dir_text(
                            "heroine" if "heroine" in chars else chars[0],
                            "daily"),
                        interactive=False)
                    h_category = gr.Dropdown(
                        choices=["随机"] + life_categories(), value="随机",
                        label="生活类别")
                    h_source = gr.Radio(
                        choices=["life", "preset", "mix"], value="mix",
                        label="来源 (life=生活 preset=预设 mix=混合, "
                              "预设占比 35%)")
                    h_count = gr.Slider(1, 12, value=4, step=1, label="张数")
                    h_strength = gr.Slider(
                        0.3, 0.9, value=0.6, step=0.05,
                        label="strength (越低越像; 自定义场景自动封顶 0.45, "
                              "只指定服装封顶 0.5)")
                    h_template = gr.Dropdown(
                        choices=[("自动随机", "auto"), ("泳衣", "泳衣"),
                                 ("芭蕾", "芭蕾"), ("写真", "写真"),
                                 ("全身", "全身"), ("不用模板", "")],
                        value="auto",
                        label="模板 (姿态锁定; 自定义场景/服装时自动禁用, "
                              "单人只传 1 张图)")
                    h_seed = gr.Number(value=0,
                                       label="seed (0=每次随机避开近期历史)")
                    h_scene = gr.Textbox(
                        label="指定场景 (可选, 填了按张数 LLM 实时规划多组, "
                              "忽略随机类别)",
                        placeholder="夜晚茶室窗边撩头发看向镜头")
                    h_outfit = gr.Textbox(
                        label="指定服装 (可选, 只填服装则场景随机、服装固定)",
                        placeholder="白色修身衬衫配黑色高腰包臀裙")
                    gr.Markdown("单人约束: 画面中只能有一个人, 只传 1 张"
                                "参考图防克隆/双人。")
                    h_btn = gr.Button("生成女主图", variant="primary")
                with gr.Column(scale=2):
                    h_gallery = gr.Gallery(label="生成结果", columns=4)
                    h_log = gr.Textbox(label="日志", lines=10,
                                       interactive=False)

            for _inp in (h_character, h_mode):
                _inp.change(fn=heroine_output_dir_text,
                            inputs=[h_character, h_mode],
                            outputs=h_out_dir)
            h_btn.click(
                fn=heroine_generate,
                inputs=[h_character, h_mode, h_category, h_source, h_count,
                        h_strength, h_template, h_seed, h_scene, h_outfit],
                outputs=[h_gallery, h_log, h_out_dir])

        with gr.Tab("技能中心"):
            _skills_root = PROJECT_ROOT / "skills"
            _skills = sorted(
                d.name for d in _skills_root.iterdir()
                if d.is_dir() and (d / "skill.py").exists()) \
                if _skills_root.is_dir() else []
            sk_dd = gr.Dropdown(choices=_skills,
                                label=f"选择技能 (共 {len(_skills)} 个)")
            sk_img = gr.Image(type="filepath", label="输入图片 (可选)")
            gr.Markdown(
                "原图规则同 PWA: 填 source_path/source_rel 原地引用、"
                "生成图回原目录; 只上传时按文件名在 output/assets 匹配原图, "
                "无匹配落 generic (填 character 落 characters)。")
            sk_source_path = gr.Textbox(
                label="PC 本地绝对路径 source_path (可选)",
                placeholder=r"如 E:\photos\xxx.png")
            sk_source_rel = gr.Textbox(
                label="作品库相对路径 source_rel (可选, 相对 output/)",
                placeholder="如 characters/heroine/daily/20261231/xxx.png")
            sk_character = gr.Dropdown(choices=char_choices_optional,
                                       value="",
                                       label="character (无原图时可选)")
            sk_mode = gr.Dropdown(choices=mode_choices_optional, value="",
                                  label="mode (无原图时可选)")
            sk_prompt = gr.Textbox(label="提示词 (可选)")
            sk_params = gr.Code(label="参数 JSON", language="json",
                                value="{}")
            sk_use_strength = gr.Checkbox(
                value=False,
                label="把 strength 写入参数 (仅技能支持该参数时勾选)")
            sk_strength = gr.Slider(0.1, 0.9, value=0.6, step=0.05,
                                    label="strength (越低越像原图)")
            sk_btn = gr.Button("🚀 执行", variant="primary")
            sk_out = gr.Textbox(label="结果", lines=12, interactive=False)
            sk_btn.click(
                fn=skill_generate,
                inputs=[sk_dd, sk_img, sk_source_path, sk_source_rel,
                        sk_character, sk_mode, sk_prompt, sk_params,
                        sk_use_strength, sk_strength],
                outputs=sk_out)
    return demo


if __name__ == "__main__":
    import gradio as gr

    port = int(os.environ.get("GRADIO_SERVER_PORT", 7860))
    lan_ip = get_lan_ip()
    print()
    print("=" * 64)
    print("   ArtForge Gradio GUI (多选版, 与 PWA 同步)")
    print("=" * 64)
    print()
    print(f"   本机访问:   http://127.0.0.1:{port}")
    print(f"   局域网访问: http://{lan_ip}:{port}")
    print()
    print("=" * 64)
    print()

    build_demo(gr).launch(
        server_name="0.0.0.0",
        server_port=port,
        inbrowser=True,
        show_error=True,
        # 生成图在 output/characters|generic 或原图目录, 需放行项目目录预览
        allowed_paths=[str(PROJECT_ROOT)],
    )
