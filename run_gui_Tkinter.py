"""
ArtForge Tkinter GUI（桌面版 - 支持多选批量生成）
用法: python run_gui_Tkinter.py

与 PWA 同步(2026-12-31):
- 人物/mode 下拉 + 统一输出目录 output/characters/<name>/<mode>/<date>
  (none 走 output/generic/<mode>/<date>)
- 指定场景/指定服装(最高优先级,prompt 首尾重复)+ LLM 实时场景规划
  (复用 pwa.api._plan_custom_picks_smart,失败明确打日志回退原文)
- 参考强度 strength 滑杆 0.10-0.90 默认 0.45(越低越像参考图;
  自定义场景上限 0.45,只指定服装上限 0.5,同 PWA _custom_strength)
- 单人约束 SOLO_CONSTRAINT + 只传 1 张参考图(防克隆成两个人)
- 原图就地引用:生成图回原图父目录,不复制进 input/images;
  原图在历史污染 output/input|images 时生成图走 output/generic,
  原图不动;无原图才走 characters/generic;不覆盖原图/已有文件
"""
from __future__ import annotations
import os
import sys
import threading
import subprocess
import tempfile
import random
from pathlib import Path
from datetime import datetime
import tkinter as tk
from tkinter import (
    Tk, ttk, StringVar, IntVar, BooleanVar, DoubleVar,
    Frame, Label, Button, Text, Canvas, Scrollbar,
    END, BOTH, LEFT, RIGHT, TOP, BOTTOM, X, Y,
    DISABLED, NORMAL, filedialog, messagebox, EXTENDED,
)
from tkinter.constants import NW

# -------- 项目路径 --------
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# -------- .env --------
try:
    from dotenv import load_dotenv
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file)
    else:
        load_dotenv()
except ImportError:
    pass

# -------- PIL（图片预览） --------
try:
    from PIL import Image, ImageTk
    PIL_OK = True
except ImportError:
    PIL_OK = False

# ============================================================
# 元数据
# ============================================================
COMPOSITIONS = {
    "vertical":   "立轴 9:16 ",
    "horizontal": "横卷 16:9 ",
    "byobu":      "屏风 4:3 ",
    "fan":        "团扇 1:1 ",
    "album":      "册页 3:4 ",
}
SEAL_SCHEMES = {
    "classic":   "传统经典（朱文方 + 朱文长方） ",
    "contrast":  "对比鲜明（白文方 + 朱文长方） ",
    "luxury":    "华丽大气（双边框 + 长方 + 圆印） ",
    "minimal":   "简洁（只有右下朱文方印） ",
}
LANGUAGES = {
    "auto":     "自动",
    "chinese":  "中文",
    "japanese": "日文",
}
ENGINES = ["pollinations", "agnes", "siliconflow"]
CHARACTER_MODES = ["daily", "painting", "pose", "portrait"]

def _load_character_options():
    """人物下拉数据源: scripts.character_resolver(统一目录+旧路径 fallback)。"""
    try:
        scripts_dir = str(PROJECT_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from character_resolver import available_characters, resolve_character
        options = []
        for name in available_characters(PROJECT_ROOT):
            if name == "none":
                options.append(("none [none] 不锁人物", "none"))
                continue
            try:
                profile = resolve_character(name, root=PROJECT_ROOT)
                options.append((f"{name} [{profile.status}] {profile.label}", name))
            except Exception:
                options.append((name, name))
        return options
    except Exception as e:
        print(f"⚠️ 加载人物列表失败: {e}")
        return [("none [none] 不锁人物", "none"), ("heroine [ready] 女主", "heroine")]

def _character_output_dir(character: str, mode: str) -> Path:
    """统一输出目录 output/characters/<name>/<mode>/<date>(none 走 generic)。"""
    try:
        scripts_dir = str(PROJECT_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from character_resolver import output_dir, resolve_character
        return output_dir(resolve_character(character, root=PROJECT_ROOT),
                          mode, root=PROJECT_ROOT)
    except Exception:
        day = datetime.now().strftime("%Y%m%d")
        if character == "none":
            return PROJECT_ROOT / "output" / "generic" / mode / day
        return PROJECT_ROOT / "output" / "characters" / character / mode / day

# ============================================================
# 与 PWA 同步的纯逻辑(原图目录 / strength / 单人 / 自定义)
# ============================================================
_POLLUTED_OUTPUT_DIRS = ("input", "images")  # 历史污染目录:只读引用,不回写

def _solo_constraint() -> str:
    """单人约束:优先用 character_resolver 的统一文本。"""
    try:
        scripts_dir = str(PROJECT_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from character_resolver import SOLO_CONSTRAINT
        return SOLO_CONSTRAINT
    except Exception:
        return ("exactly one person, solo portrait, only one person in "
                "the frame, no clones, no twins, no duplicate person, "
                "no second person, no group photo, no collage, "
                "no split screen. 画面中只能有一个人,单人肖像,"
                "禁止克隆、双胞胎、重复人物、合影和拼图。")

def _is_polluted_output_dir(directory: Path) -> bool:
    """父目录是 output/input、output/images 或其子目录(历史污染)。"""
    try:
        d = Path(directory).resolve()
    except Exception:
        return False
    for name in _POLLUTED_OUTPUT_DIRS:
        root = (PROJECT_ROOT / "output" / name).resolve()
        if d == root or root in d.parents:
            return True
    return False

def _resolve_source_output(source_path, character: str, mode: str):
    """统一解析原图与输出目录,返回 (source|None, out_dir, origin)。

    同 PWA _resolve_source_output:显式原图不存在直接报错不静默回退,
    原图就地引用不复制不移动;有原图生成图回原父目录,父目录是
    output/input|images 污染目录时走 output/generic/<mode>/<date>;
    无原图走 characters(none 走 generic)。
    """
    source = None
    if source_path and str(source_path).strip():
        p = Path(str(source_path).strip()).expanduser()
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        p = p.resolve()
        if not p.is_file():
            raise ValueError(f"原图不存在或不是文件: {p}")
        source = p
    if source is not None:
        if _is_polluted_output_dir(source.parent):
            day = datetime.now().strftime("%Y%m%d")
            return (source,
                    PROJECT_ROOT / "output" / "generic" / mode / day,
                    "source_polluted_generic")
        return source, source.parent, "source_path"
    return None, _character_output_dir(character, mode), (
        "character" if character not in (None, "", "none") else "generic")

def _custom_strength(requested: float, has_scene: bool,
                     has_outfit: bool = False) -> float:
    """同 PWA:自定义场景 strength 上限 0.45,只指定服装上限 0.5;
    非自定义钳制到滑杆范围 0.10-0.90。越低越像参考图。"""
    value = max(0.10, min(0.90, float(requested)))
    if has_scene:
        return min(value, 0.45)
    if has_outfit:
        return min(value, 0.50)
    return value

def _face_crop_ref(ref_path) -> Path:
    """裁参考图上部中央脸部(横向中央 62%、纵向顶部 52%,同 PWA),
    去掉椅子/背景牵引。裁剪图进系统临时目录,不污染原图目录;
    失败明确打印并回退原图。调用方负责删除临时文件。"""
    from PIL import Image
    src = Path(ref_path)
    try:
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            cw, ch = int(w * 0.62), int(h * 0.52)
            x0 = max(0, (w - cw) // 2)
            crop = im.crop((x0, 0, x0 + cw, ch))
            fd, name = tempfile.mkstemp(prefix="artforge_face_",
                                         suffix=".jpg")
            os.close(fd)
            crop.save(name, quality=92)
            return Path(name)
    except Exception as e:
        print(f"⚠️ 脸部裁剪失败,回退原参考图 {src}: {e}")
        return src

def _unique_out_path(out_dir: Path, stem: str, source=None) -> Path:
    """保存路径不覆盖已有文件,更不覆盖原图(同 PWA _2 后缀规则)。"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"{stem}_{ts}.png"
    n = 2
    while out_path.exists() or (
            source is not None and out_path.resolve() == Path(source)):
        out_path = out_dir / f"{stem}_{ts}_{n}.png"
        n += 1
    return out_path

def _plan_custom_scene_llm(scene: str, outfit: str, count: int,
                           history: list):
    """LLM 实时场景规划:复用 PWA 的 _plan_custom_picks_smart
    (大模型实时生成+近期历史去重,内部失败回退预设姿态池)。
    返回 (picks, new_keys, expanded);导入/调用失败抛异常,
    由调用方打日志回退指定场景原文,不静默。"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from pwa.api import _plan_custom_picks_smart
    rng = random.Random()
    return _plan_custom_picks_smart(scene, outfit, count, rng, history)

# ============================================================
# 主窗口
# ============================================================
class ArtForgeApp:
    def __init__(self, root: Tk):
        self.root = root
        self.root.title("ArtForge · 东方艺术生成工坊 (多选版)")
        self.root.geometry("1200x880")
        self.root.minsize(1000, 760)

        # 缓存
        self._presets_by_cat: dict = {}
        self._preview_img = None       # 防止 GC
        self._current_image_path = None

        self._character_options = _load_character_options()
        self._character_by_label = {label: name for label, name in self._character_options}
        # 加载预设
        self._load_presets()
        # 构建 UI
        self._build_menu()
        self._build_body()
        # 状态
        self._set_status("就绪")

    # ---------- 加载预设 ----------
    def _load_presets(self):
        try:
            from core.prompt_builder import PromptBuilder
            builder = PromptBuilder()
            self._presets_by_cat = builder.list_presets() or {}
        except Exception as e:
            self._presets_by_cat = {}
            print(f"⚠️ 加载预设失败: {e}")

    # ---------- 菜单栏 ----------
    def _build_menu(self):
        menubar = ttk.Frame(self.root)
        menubar.pack(side=TOP, fill=X)
        title = Label(
            menubar, text="🎎 ArtForge · 东方艺术生成工坊 (支持多选)",
            font=("Microsoft YaHei", 14, "bold"), fg="#333", pady=8,
        )
        title.pack(side=TOP)
        char_frame = ttk.Frame(menubar)
        char_frame.pack(side=TOP, fill=X, padx=12, pady=(0, 6))
        Label(char_frame, text="人物").pack(side=LEFT, padx=(0, 4))
        # Tkinter 是东方艺术预设 GUI,默认 none 保持原行为;选人物后身份写入 prompt
        # 并保存到统一人物输出目录。真锁脸生成请用 Web/Gradio 或 heroine_* 脚本。
        self.var_character = StringVar(value="none [none] 不锁人物")
        self.combo_character = ttk.Combobox(
            char_frame, textvariable=self.var_character,
            values=[label for label, _ in self._character_options],
            state="readonly", width=34)
        self.combo_character.pack(side=LEFT, padx=(0, 10))
        self.combo_character.bind("<<ComboboxSelected>>", self._on_character_change)
        Label(char_frame, text="mode").pack(side=LEFT, padx=(0, 4))
        self.var_mode = StringVar(value="daily")
        self.combo_mode = ttk.Combobox(
            char_frame, textvariable=self.var_mode, values=CHARACTER_MODES,
            state="readonly", width=12)
        self.combo_mode.pack(side=LEFT, padx=(0, 10))
        self.combo_mode.bind("<<ComboboxSelected>>", self._on_character_change)
        self.var_output_dir = StringVar(value="")
        Label(char_frame, textvariable=self.var_output_dir, anchor="w",
              font=("Microsoft YaHei", 9), fg="#555").pack(side=LEFT, fill=X, expand=True)
        # --- 与 PWA 同步:指定场景/服装 + LLM 实时场景 + 参考强度 ---
        custom_frame = ttk.Frame(menubar)
        custom_frame.pack(side=TOP, fill=X, padx=12, pady=(0, 4))
        Label(custom_frame, text="指定场景").pack(side=LEFT, padx=(0, 4))
        self.var_custom_scene = StringVar(value="")
        ttk.Entry(custom_frame, textvariable=self.var_custom_scene,
                  width=30).pack(side=LEFT, padx=(0, 10))
        Label(custom_frame, text="指定服装").pack(side=LEFT, padx=(0, 4))
        self.var_custom_outfit = StringVar(value="")
        ttk.Entry(custom_frame, textvariable=self.var_custom_outfit,
                  width=24).pack(side=LEFT, padx=(0, 10))
        self.var_llm_scene = BooleanVar(value=True)
        ttk.Checkbutton(custom_frame, text="LLM实时场景",
                        variable=self.var_llm_scene).pack(
                            side=LEFT, padx=(0, 10))
        Label(custom_frame, text="参考强度").pack(side=LEFT, padx=(0, 4))
        self.var_strength = DoubleVar(value=0.45)
        self.var_strength_label = StringVar(value="0.45")
        ttk.Scale(custom_frame, from_=0.10, to=0.90, orient="horizontal",
                  variable=self.var_strength, length=150,
                  command=lambda v: self.var_strength_label.set(
                      f"{float(v):.2f}")).pack(side=LEFT)
        Label(custom_frame, textvariable=self.var_strength_label,
              width=5).pack(side=LEFT)
        Label(custom_frame, text="(越低越像参考图)",
              fg="#555", font=("Microsoft YaHei", 9)).pack(side=LEFT)
        # --- 原图就地引用:生成图回原目录,不进 input/images ---
        source_frame = ttk.Frame(menubar)
        source_frame.pack(side=TOP, fill=X, padx=12, pady=(0, 6))
        Label(source_frame, text="原图(就地引用)").pack(
            side=LEFT, padx=(0, 4))
        self.var_source_path = StringVar(value="")
        ttk.Entry(source_frame, textvariable=self.var_source_path).pack(
            side=LEFT, fill=X, expand=True, padx=(0, 6))
        self.var_source_path.trace_add(
            "write", lambda *_: self._on_character_change())
        Button(source_frame, text="选择原图",
               command=self._on_pick_image).pack(side=LEFT, padx=(0, 4))
        Button(source_frame, text="清除",
               command=lambda: self.var_source_path.set("")).pack(
                   side=LEFT)
        self._on_character_change()
        Button(
            menubar, text="🔄 刷新预设",
            command=self._on_refresh_presets,
            relief="flat", bg="#f0f0f0",
        ).pack(side=RIGHT, padx=8, pady=4)

    # ---------- 主体 ----------
    def _build_body(self):
        body = ttk.Frame(self.root)
        body.pack(side=TOP, fill=BOTH, expand=True)
        left = ttk.Frame(body, width=320)
        left.pack(side=LEFT, fill=Y)
        left.pack_propagate(False)
        right = ttk.Frame(body)
        right.pack(side=RIGHT, fill=BOTH, expand=True)
        self._build_left_panel(left)
        self._build_right_panel(right)

    # ---------- 左侧参数 (改造为多选) ----------
    def _build_left_panel(self, parent):
        # 主题分类 (多选)
        Label(parent, text="主题分类 (按住 Ctrl/Shift 多选)", anchor="w").pack(
            fill=X, padx=12, pady=(12, 2))
        
        cat_frame = ttk.Frame(parent)
        cat_frame.pack(fill=X, padx=12)
        cat_scroll = Scrollbar(cat_frame, orient="vertical")
        cat_scroll.pack(side=RIGHT, fill=Y)
        
        self.list_category = tk.Listbox(
            cat_frame, selectmode=EXTENDED, height=6,
            yscrollcommand=cat_scroll.set,
            font=("Microsoft YaHei", 10)
        )
        self.list_category.pack(side=LEFT, fill=BOTH, expand=True)
        cat_scroll.config(command=self.list_category.yview)
        
        cats = list(self._presets_by_cat.keys()) or ["yokai"]
        for c in cats:
            self.list_category.insert(END, c)
        self.list_category.selection_set(0) # 默认选中第一个
        self.list_category.bind("<<ListboxSelect>>", self._on_category_change)

        # 预设 (多选)
        Label(parent, text="预设 (按住 Ctrl/Shift 多选)", anchor="w").pack(
            fill=X, padx=12, pady=(10, 2))
        
        preset_frame = ttk.Frame(parent)
        preset_frame.pack(fill=X, padx=12)
        preset_scroll = Scrollbar(preset_frame, orient="vertical")
        preset_scroll.pack(side=RIGHT, fill=Y)
        
        self.list_preset = tk.Listbox(
            preset_frame, selectmode=EXTENDED, height=6,
            yscrollcommand=preset_scroll.set,
            font=("Microsoft YaHei", 10)
        )
        self.list_preset.pack(side=LEFT, fill=BOTH, expand=True)
        preset_scroll.config(command=self.list_preset.yview)
        
        presets = self._presets_by_cat.get(cats[0], [])
        for p in presets:
            self.list_preset.insert(END, p)
        if presets:
            self.list_preset.selection_set(0)

        # 引擎 (单选)
        Label(parent, text="引擎", anchor="w").pack(fill=X, padx=12, pady=(10, 2))
        self.var_engine = StringVar(value="pollinations")
        ttk.Combobox(parent, textvariable=self.var_engine, values=ENGINES, state="readonly").pack(fill=X, padx=12)

        # 画幅 (单选)
        Label(parent, text="画幅", anchor="w").pack(fill=X, padx=12, pady=(10, 2))
        self.var_composition = StringVar(value="vertical")
        comp_frame = ttk.Frame(parent)
        comp_frame.pack(fill=X, padx=12)
        for i, (k, v) in enumerate(COMPOSITIONS.items()):
            ttk.Radiobutton(comp_frame, text=v, value=k, variable=self.var_composition).grid(row=i // 2, column=i % 2, sticky="w", padx=4)

        # 印章方案 (单选)
        Label(parent, text="印章方案", anchor="w").pack(fill=X, padx=12, pady=(10, 2))
        self.var_seal_scheme = StringVar(value="contrast")
        ttk.Combobox(parent, textvariable=self.var_seal_scheme, values=list(SEAL_SCHEMES.keys()), state="readonly").pack(fill=X, padx=12)

        # 语言 (单选)
        Label(parent, text="题词语言", anchor="w").pack(fill=X, padx=12, pady=(10, 2))
        self.var_language = StringVar(value="auto")
        ttk.Combobox(parent, textvariable=self.var_language, values=list(LANGUAGES.keys()), state="readonly").pack(fill=X, padx=12)

        # 功能开关
        Label(parent, text="处理步骤", anchor="w").pack(fill=X, padx=12, pady=(10, 2))
        self.var_aging = BooleanVar(value=True)
        self.var_inscription = BooleanVar(value=True)
        self.var_seal = BooleanVar(value=True)
        self.var_watermark = BooleanVar(value=True)
        self.var_scroll = BooleanVar(value=True)
        switch_frame = ttk.Frame(parent)
        switch_frame.pack(fill=X, padx=12)
        ttk.Checkbutton(switch_frame, text="做旧", variable=self.var_aging).pack(anchor="w")
        ttk.Checkbutton(switch_frame, text="题词", variable=self.var_inscription).pack(anchor="w")
        ttk.Checkbutton(switch_frame, text="印章", variable=self.var_seal).pack(anchor="w")
        ttk.Checkbutton(switch_frame, text="水印", variable=self.var_watermark).pack(anchor="w")
        ttk.Checkbutton(switch_frame, text="装", variable=self.var_scroll).pack(anchor="w")

        # 种子
        Label(parent, text="随机种子（-1=随机）", anchor="w").pack(fill=X, padx=12, pady=(10, 2))
        self.var_seed = StringVar(value="-1")
        ttk.Entry(parent, textvariable=self.var_seed).pack(fill=X, padx=12)

        # 按钮
        btn_frame = ttk.Frame(parent)
        btn_frame.pack(fill=X, padx=12, pady=16)
        self.btn_generate = Button(
            btn_frame, text="🚀 批量生成 (选中项)",
            command=self._on_generate,
            bg="#4CAF50", fg="white", font=("Microsoft YaHei", 11, "bold"), relief="raised", bd=2,
        )
        self.btn_generate.pack(fill=X, pady=4)
        Button(btn_frame, text=" 打开输出目录", command=self._on_open_output).pack(fill=X, pady=4)
        Button(btn_frame, text="📁 选择原图(就地引用)", command=self._on_pick_image).pack(fill=X, pady=4)

    # ---------- 右侧 ----------
    def _build_right_panel(self, parent):
        preview_frame = ttk.LabelFrame(parent, text="图片预览")
        preview_frame.pack(fill=BOTH, expand=True, padx=8, pady=(8, 4))
        self.canvas = Canvas(preview_frame, bg="#f0f0f0", width=600, height=600)
        self.canvas.pack(fill=BOTH, expand=True, padx=4, pady=4)
        self.canvas.create_text(300, 300, text="（还没生成图片）\n\n点击左侧「🚀 批量生成」", fill="#999", font=("Microsoft YaHei", 12), tags="placeholder")
        self.canvas.bind("<Configure>", self._on_canvas_resize)

        log_frame = ttk.LabelFrame(parent, text="执行日志")
        log_frame.pack(fill=BOTH, expand=False, padx=8, pady=(4, 8))
        self.text_log = Text(log_frame, height=10, wrap="word", font=("Consolas", 10))
        self.text_log.pack(fill=BOTH, expand=True, padx=4, pady=4)

        self.status_var = StringVar(value="就绪")
        Label(self.root, textvariable=self.status_var, anchor="w", relief="sunken", bd=1, font=("Microsoft YaHei", 9)).pack(side=BOTTOM, fill=X)

    # ============================================================
    # 事件
    # ============================================================
    def _selected_character(self) -> str:
        return self._character_by_label.get(self.var_character.get(), "none")

    def _selected_output_dir(self) -> Path:
        source = (self.var_source_path.get()
                  if hasattr(self, "var_source_path") else "")
        _src, out_dir, _origin = _resolve_source_output(
            source, self._selected_character(), self.var_mode.get())
        return out_dir

    def _on_character_change(self, event=None):
        try:
            source = (self.var_source_path.get().strip()
                      if hasattr(self, "var_source_path") else "")
            _src, out_dir, origin = _resolve_source_output(
                source, self._selected_character(), self.var_mode.get())
            note = {"source_path": " (原图回原目录)",
                    "source_polluted_generic":
                        " (原图在 input/images,生成走 generic)"}.get(
                            origin, "")
            self.var_output_dir.set(f"输出: {out_dir}{note}")
        except Exception as e:
            self.var_output_dir.set(f"输出目录解析失败: {e}")

    def _on_category_change(self, event=None):
        # 更新预设列表（基于第一个选中的分类）
        sel = self.list_category.curselection()
        if not sel:
            return
        first_cat = self.list_category.get(sel[0])
        presets = self._presets_by_cat.get(first_cat, [])
        
        self.list_preset.delete(0, END)
        for p in presets:
            self.list_preset.insert(END, p)
        if presets:
            self.list_preset.selection_set(0)

    def _on_refresh_presets(self):
        self._load_presets()
        cats = list(self._presets_by_cat.keys()) or ["yokai"]
        self.list_category.delete(0, END)
        for c in cats:
            self.list_category.insert(END, c)
        self.list_category.selection_set(0)
        self._on_category_change()
        self._set_status(f"✅ 已刷新预设（{len(cats)} 个分类）")

    def _on_canvas_resize(self, event=None):
        if self._preview_img is None:
            w = self.canvas.winfo_width()
            h = self.canvas.winfo_height()
            self.canvas.delete("placeholder")
            self.canvas.create_text(w // 2, h // 2, text="（还没生成图片）\n\n点击左侧「🚀 批量生成」", fill="#999", font=("Microsoft YaHei", 12), tags="placeholder")

    def _on_open_output(self):
        out_dir = self._selected_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32": os.startfile(str(out_dir))
            elif sys.platform == "darwin": subprocess.Popen(["open", str(out_dir)])
            else: subprocess.Popen(["xdg-open", str(out_dir)])
            self._set_status(f"📂 已打开: {out_dir}")
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    def _on_pick_image(self):
        path = filedialog.askopenfilename(title="选择图片", filetypes=[("图片", "*.png *.jpg *.jpeg *.webp"), ("所有文件", "*.*")], initialdir=str(self._selected_output_dir() if self._selected_output_dir().exists() else PROJECT_ROOT / "output"))
        if not path: return
        # 选图即设为原图:就地引用不复制,生成图回原目录
        # (原图在 output/input|images 时生成走 generic,见输出行提示)
        self.var_source_path.set(path)
        self._show_image(path)
        self._current_image_path = path
        self._set_status(f"📁 原图(就地引用): {path}")

    # ============================================================
    # 生成（后台线程 - 支持多选批量）
    # ============================================================
    def _on_generate(self):
        # 获取多选的分类和预设
        selected_cats = [self.list_category.get(i) for i in self.list_category.curselection()]
        selected_presets = [self.list_preset.get(i) for i in self.list_preset.curselection()]
        
        if not selected_cats or not selected_presets:
            messagebox.showwarning("提示", "请至少选择一个分类和一个预设！")
            return

        # 收集其他参数
        params = {
            "categories": selected_cats,
            "presets": selected_presets,
            "engine": self.var_engine.get(),
            "composition": self.var_composition.get(),
            "seal_scheme": self.var_seal_scheme.get(),
            "language": self.var_language.get(),
            "use_aging": self.var_aging.get(),
            "use_inscription": self.var_inscription.get(),
            "use_seal": self.var_seal.get(),
            "use_watermark": self.var_watermark.get(),
            "use_scroll": self.var_scroll.get(),
            "character": self._selected_character(),
            "mode": self.var_mode.get(),
            "custom_scene": self.var_custom_scene.get().strip(),
            "custom_outfit": self.var_custom_outfit.get().strip(),
            "llm_scene": bool(self.var_llm_scene.get()),
            "strength": max(0.10, min(0.90, float(
                self.var_strength.get()))),
            "source_path": self.var_source_path.get().strip(),
        }
        # 原图显式给出但不存在:直接报错,不静默回退(同 PWA)
        try:
            _src, _out, _origin = _resolve_source_output(
                params["source_path"], params["character"],
                params["mode"])
        except Exception as e:
            messagebox.showerror("原图无效", str(e))
            return
        params["output_dir"] = str(_out)
        params["source_origin"] = _origin
        seed_str = self.var_seed.get().strip()
        try:
            seed_val = int(seed_str)
            params["seed"] = seed_val if seed_val >= 0 else None
        except ValueError:
            params["seed"] = None

        self.text_log.delete("1.0", END)
        self._log("=" * 60)
        self._log(f"开始批量生成")
        self._log(f"  选中分类: {params['categories']}")
        self._log(f"  选中预设: {params['presets']}")
        self._log(f"  引擎: {params['engine']}")
        self._log(f"  人物/mode: {params['character']} / {params['mode']}")
        self._log(f"  指定场景: {params['custom_scene'] or '(无)'}"
                  f" / 指定服装: {params['custom_outfit'] or '(无)'}"
                  f" / LLM实时场景: {params['llm_scene']}")
        self._log(f"  参考强度 strength: {params['strength']:.2f}"
                  f"(越低越像参考图,自定义场景上限 0.45)")
        self._log(f"  原图: {params['source_path'] or '(无)'}"
                  f" [{params['source_origin']}]")
        self._log(f"  输出目录: {params['output_dir']}")
        self._log("=" * 60)

        self.btn_generate.config(state=DISABLED, text="⏳ 批量生成中...")
        self._set_status("⏳ 批量生成中，请稍候...")

        threading.Thread(target=self._generate_worker, args=(params,), daemon=True).start()

    def _generate_worker(self, params):
        """后台执行批量生成"""
        try:
            from core.prompt_builder import PromptBuilder
            from api_engines import create_engine
            from compose_artwork import InscriptionRenderer, pick_size, theme_from_preset, load_config, ARTIST_NAME
            
            builder = PromptBuilder()
            engine = create_engine(params["engine"], load_config())
            
            # 笛卡尔积：遍历所有选中的分类和预设组合
            tasks = []
            for cat in params["categories"]:
                cat_presets = self._presets_by_cat.get(cat, [])
                for preset in params["presets"]:
                    if preset in cat_presets: # 确保预设属于该分类
                        tasks.append((cat, preset))
            
            if not tasks:
                self._log("⚠️ 选中的预设与分类不匹配，无任务可执行。")
                self.root.after(0, self._on_generate_done, None)
                return

            # --- 与 PWA 同步:自定义/LLM/原图/strength 上下文 ---
            custom_scene = (params.get("custom_scene") or "").strip()
            custom_outfit = (params.get("custom_outfit") or "").strip()
            is_custom = bool(custom_scene or custom_outfit)
            source_obj, _out_dir, _origin = _resolve_source_output(
                params.get("source_path"), params.get("character"),
                params.get("mode"))
            planned_picks = None
            if custom_scene and params.get("llm_scene"):
                # LLM 实时场景:复用 PWA 规划(实时生成+历史去重,
                # 内部失败回退姿态池);有原图时不往原图父目录写历史
                history, history_path = [], None
                if source_obj is None:
                    history_path = (Path(params["output_dir"]).parent
                                    / ".scene_history.json")
                    try:
                        scripts_dir = str(PROJECT_ROOT / "scripts")
                        if scripts_dir not in sys.path:
                            sys.path.insert(0, scripts_dir)
                        from scene_history import load_history
                        history = load_history(history_path)
                    except Exception as e:
                        self._log(f"⚠️ 场景历史读取跳过: {e}")
                try:
                    self._log("🤖 LLM 实时生成场景组合…")
                    planned_picks, new_keys, expanded = \
                        _plan_custom_scene_llm(
                            custom_scene, custom_outfit,
                            len(tasks), history)
                    self._log(f"🤖 自定义场景规划来源: {expanded}")
                    if history_path is not None and new_keys:
                        from scene_history import save_history
                        _nk = set(new_keys)
                        save_history(
                            history_path,
                            [k for k in history if k not in _nk]
                            + new_keys)
                except Exception as e:
                    planned_picks = None
                    self._log(f"⚠️ LLM实时场景规划失败,回退指定场景"
                              f"原文生成: {e}")

            total = len(tasks)
            for idx, (category, preset) in enumerate(tasks):
                self._log(f"\n[{idx+1}/{total}] 生成: {category} / {preset}")

                seed = params["seed"]
                prompt, detail = builder.compose_preset(preset, category=category, return_detail=True)
                theme = theme_from_preset(preset, category)

                comp_map = {"vertical": "vertical hanging scroll, kakemono", "horizontal": "horizontal handscroll, emaki", "byobu": "folding screen, byobu, multi-panel", "fan": "round fan, circular composition", "album": "square album leaf"}
                detail["composition"] = comp_map.get(params["composition"], comp_map["vertical"])
                detail.pop("inscription", None)
                parts = [detail[k] for k in builder.LAYER_ORDER if detail.get(k)]
                prompt = ", ".join(parts)

                # 本张的指定场景/服装(LLM 规划优先,否则用户原文)
                planned = (planned_picks[idx % len(planned_picks)]
                           if planned_picks else None)
                eff_scene = planned[1] if planned else custom_scene
                eff_outfit = planned[2] if planned else custom_outfit
                outfit_text = eff_outfit
                if any(w in outfit_text for w in ("性感", "紧身")):
                    outfit_text += ",合体修身、优雅得体、美而不色情"

                # 人物身份 + 只选 1 张参考图(单人1图,防克隆);
                # 选了人物却解析/选图失败直接报错,不静默降级成无人物
                profile = None
                identity_text = ""
                ref_path = source_obj  # 原图优先作唯一参考,就地读
                if params.get("character") not in (None, "", "none"):
                    scripts_dir = str(PROJECT_ROOT / "scripts")
                    if scripts_dir not in sys.path:
                        sys.path.insert(0, scripts_dir)
                    from character_resolver import (resolve_character,
                                                    select_refs)
                    profile = resolve_character(
                        params["character"], root=PROJECT_ROOT)
                    identity_text = (f"{profile.label}, "
                                     f"{profile.identity}, "
                                     f"{profile.body}, ")
                    if ref_path is None:
                        refs = select_refs(
                            profile, scene=eff_scene or category,
                            outfit=eff_outfit, pose=preset, count=1)
                        ref_path = refs[0]
                    self._log(f"👤 人物 {profile.name} 参考图(只传1张): "
                              f"{ref_path}")

                # 单人约束:选人物或指定场景/服装时首尾重复(同 PWA)
                solo_needed = profile is not None or is_custom
                solo = (_solo_constraint() + " ") if solo_needed else ""
                priority = ""
                if is_custom:
                    priority = (
                        f"最高优先级指定内容,必须原样呈现:"
                        f"场景是「{eff_scene or '按预设场景'}」,服装是"
                        f"「{outfit_text or '与场景搭配的服装'}」。"
                        f"参考图只用于锁定人物身份与脸,不要复制参考图"
                        f"的姿态、椅子、服装和背景。不要改成其他场景"
                        f"或服装,不要泳池泳装。")
                if custom_scene:
                    # 指定场景时预设只作画风参考,不让预设场景稀释指定内容
                    base = (identity_text
                            + f"画风参考:{category}/{preset}。")
                else:
                    base = identity_text + prompt
                if is_custom:
                    prompt = solo + priority + base + priority + solo
                elif solo_needed:
                    prompt = solo + base + solo
                else:
                    prompt = base
                negative = builder.get_negative() + ", calligraphy, text, chinese characters, japanese text, kanji, kana, seal, stamp, signature, watermark, logo, letters, words"
                if solo_needed:
                    negative += (", second person, clone, twin, "
                                 "duplicate person, group photo, "
                                 "collage, split screen")

                width, height = pick_size(detail)
                eff_strength = _custom_strength(
                    params.get("strength", 0.45), bool(custom_scene),
                    bool(custom_outfit))
                if ref_path is not None:
                    # 参考图生成:只传 1 张,strength 真生效;
                    # 自定义时只传脸部裁剪图,避免姿态/背景锁死画面
                    use_ref = ref_path
                    temp_ref = None
                    if is_custom:
                        use_ref = _face_crop_ref(ref_path)
                        if Path(use_ref) != Path(ref_path):
                            temp_ref = Path(use_ref)
                    if source_obj is not None and not is_custom:
                        ref_prompt = (
                            "严格保留参考图的人物、脸、姿态、服装和场景"
                            "构图,只按以下风格重新渲染,不要改变场景"
                            "不要添加无关物体: " + prompt)
                    else:
                        ref_prompt = prompt
                    self._log(
                        f"🎨 参考图出图(只传1张 {Path(use_ref).name}, "
                        f"strength {params.get('strength', 0.45):.2f}"
                        f"->{eff_strength:.2f};引擎选择仅文本生成生效,"
                        f"此路走 ImageGenerator)...")
                    try:
                        from PIL import Image as PILImage
                        if str(PROJECT_ROOT) not in sys.path:
                            sys.path.insert(0, str(PROJECT_ROOT))
                        from skills.image_generator.skill import \
                            ImageGenerator
                        with tempfile.TemporaryDirectory(
                                prefix="artforge_ref_") as td:
                            gen = ImageGenerator({"output_dir": td})
                            r = gen.generate_from_image(
                                ref_prompt, [str(use_ref)],
                                strength=eff_strength)
                            gen_path = (r.get("result", {})
                                        .get("image_path")
                                        if isinstance(r, dict) else None)
                            if not gen_path:
                                raise RuntimeError(
                                    (r.get("error") if isinstance(r, dict)
                                     else None) or "参考图生成失败")
                            with PILImage.open(gen_path) as im:
                                image = im.convert("RGB").copy()
                    finally:
                        if temp_ref is not None:
                            try:
                                temp_ref.unlink()
                            except Exception:
                                pass
                else:
                    if is_custom:
                        self._log("⚠️ 已指定场景/服装但无人物/原图参考,"
                                  "strength 不生效,走文本生成")
                    self._log(f"🎨 出图中 ({width}x{height})...")
                    image = engine.generate_single(prompt=prompt, negative=negative, width=width, height=height, seed=seed)
                if image.mode != "RGBA": image = image.convert("RGBA")
                width, height = image.size

                # 做旧
                if params["use_aging"]:
                    try:
                        from services.aging_processor import AgingProcessor
                        image = AgingProcessor(seed=seed).apply(image.convert("RGB"), texture="xuan_paper", strength=0.55).convert("RGBA")
                    except Exception as e: self._log(f"⚠️ 做旧跳过: {e}")
                
                # 题词
                if params["use_inscription"]:
                    try:
                        from services.inscription_generator import InscriptionGenerator
                        ig = InscriptionGenerator(seed=seed)
                        lang = params["language"] if params["language"] != "auto" else None
                        inscription_text, meta = ig.generate(theme=theme, format="auto", return_meta=True, backend=params["engine"] if params["engine"] in ("agnes", "pollinations") else "auto", category=category, language=lang)
                        renderer = InscriptionRenderer()
                        fs = max(24, int(min(width, height) * 0.045))
                        image = renderer.render(image, inscription_text, font_size=fs, color=(45, 40, 35), position="top_right", margin=int(min(width, height) * 0.055), max_chars_per_col=8)
                    except Exception as e: self._log(f"⚠️ 题词跳过: {e}")
                
                # 印章
                if params["use_seal"]:
                    try:
                        from services.seal_generator import SealGenerator
                        image = SealGenerator().apply_scheme(image, ARTIST_NAME, scheme=params["seal_scheme"], margin_ratio=0.05)
                    except Exception as e: self._log(f"⚠️ 印章跳过: {e}")
                
                # 装裱
                if params["use_scroll"]:
                    try:
                        from services.scroll_composer import ScrollComposer
                        image = ScrollComposer(seed=seed).compose(image.convert("RGB"), composition=params["composition"]).convert("RGBA")
                    except Exception as e: self._log(f"⚠️ 装跳过: {e}")
                
                # 水印
                if params["use_watermark"]:
                    try:
                        from services.watermark import WatermarkProcessor
                        image = WatermarkProcessor(seed=seed).add_subtle_watermark(image, text=ARTIST_NAME, opacity=30, font_size=40, angle=-30, spacing_x=180, spacing_y=180)
                        if image.mode != "RGBA": image = image.convert("RGBA")
                    except Exception as e: self._log(f"⚠️ 水印跳过: {e}")
                
                # 保存
                out_dir = Path(params["output_dir"])
                out_dir.mkdir(parents=True, exist_ok=True)
                stem = f"custom_{preset}" if custom_scene else preset
                out_path = _unique_out_path(out_dir, stem,
                                            source=source_obj)
                image.convert("RGB").save(out_path, quality=95)
                self._log(f"✅ 保存: {out_path.name}")
                
                # 更新预览（显示最后一张）
                self.root.after(0, self._show_image, str(out_path))

            self._log("\n" + "=" * 60)
            self._log("✅ 批量生成全部完成")
            self.root.after(0, self._on_generate_done, str(out_path))
            
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            self.root.after(0, self._on_generate_error, str(e), tb)

    def _on_generate_done(self, path: str):
        self._set_status(f"✅ 批量完成")
        self.btn_generate.config(state=NORMAL, text="🚀 批量生成 (选中项)")
        if path: self._current_image_path = path

    def _on_generate_error(self, err: str, tb: str):
        self._log(f"\n 失败: {err}\n{tb}")
        self._set_status(f"❌ 失败: {err[:60]}")
        self.btn_generate.config(state=NORMAL, text="🚀 批量生成 (选中项)")
        messagebox.showerror("生成失败", err)

    # ============================================================
    # 工具
    # ============================================================
    def _set_status(self, text: str): self.status_var.set(text)
    def _log(self, text: str):
        def _do():
            self.text_log.insert(END, text + "\n")
            self.text_log.see(END)
        self.root.after(0, _do)
    def _show_image(self, path: str):
        if not PIL_OK: return
        try:
            img = Image.open(path)
            self.canvas.update_idletasks()
            cw = self.canvas.winfo_width() or 600
            ch = self.canvas.winfo_height() or 600
            iw, ih = img.size
            scale = min(cw / iw, ch / ih, 1.0)
            new_size = (int(iw * scale), int(ih * scale))
            img_resized = img.resize(new_size, Image.Resampling.LANCZOS)
            self._preview_img = ImageTk.PhotoImage(img_resized)
            self.canvas.delete("all")
            self.canvas.create_image(cw // 2, ch // 2, image=self._preview_img, anchor="center")
        except Exception as e: self._set_status(f"⚠️ 预览失败: {e}")

# ============================================================
# 入口
# ============================================================
def main():
    root = Tk()
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception: pass
    app = ArtForgeApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()