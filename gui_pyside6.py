#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ArtForge PySide6 原生 GUI: 人物锁脸出图。

人物与输出目录统一走 scripts/character_resolver.py:
    人物包 assets/characters/<name>/ (heroine/male/ai_test/模板等)
    输出   output/characters/<name>/<mode>/<YYYYMMDD>/
    none   output/generic/<mode>/<YYYYMMDD>/ (不锁人物,文生图)

生成走现有锁脸逻辑 skills/image_generator/skill.py:
    ImageGenerator({"output_dir": str(out)}).generate_portrait(
        scene, outfit, strength=..., character=<人物名>)
与 scripts/heroine_daily.py / heroine_painting.py 同一接口;
默认只传 1 张参考图锁脸,none 时 0 张参考图走文生图。

注意: 本 GUI 的 pose 模式是「文字描述姿态 + 锁脸」;
姿态参考图锁定(第一张锁姿态、第二张锁脸)仍用:
    python scripts/heroine_pose.py --pose <姿态图> --character <人物名>
漫画续写仍用 scripts/heroine_manga.py,故 mode 下拉不含 manga。

用法(项目根目录):
    pip install PySide6   # 未装时启动会明确提示并退出
    python gui_pyside6.py
"""
from __future__ import annotations

import sys
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT / "scripts"
for _p in (ROOT, SCRIPTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# 本 GUI 支持的 mode -> 中文说明。均为 character_resolver.OUTPUT_MODES 子集;
# manga 需续写状态,不在此 GUI 内(见模块 docstring)。
MODES: tuple[tuple[str, str], ...] = (
    ("daily", "日常 daily"),
    ("painting", "绘画 painting"),
    ("pose", "姿态 pose（文字描述）"),
    ("portrait", "肖像 portrait"),
)
MODE_NAMES = tuple(name for name, _ in MODES)

# mode 对场景的附加前缀: 用户填了场景时只做风格提示,不改写其内容。
_MODE_SCENE_PREFIX = {
    "daily": "",
    "painting": "绘画作品风格，画中人物保留参考图面部特征，",
    "pose": "",
    "portrait": "单人肖像特写，",
}
# 各 mode 的默认 strength(与 heroine_daily=0.6 / painting,pose=0.55 对齐)。
_MODE_STRENGTH = {"daily": 0.6, "painting": 0.55, "pose": 0.55,
                  "portrait": 0.6}


# ---------------------------------------------------------------------------
# 纯逻辑层(不依赖 Qt,可在无 PySide6 环境单测;resolver 可注入桩)
# ---------------------------------------------------------------------------

class ResolverImportError(RuntimeError):
    """character_resolver 导入失败: 启动时明确提示,不静默降级。"""


def load_resolver():
    """导入 scripts/character_resolver.py,失败抛 ResolverImportError。"""
    try:
        import character_resolver
    except Exception as exc:  # ImportError / SyntaxError / 依赖缺失等
        raise ResolverImportError(
            f"无法导入人物解析层 scripts\\character_resolver.py:\n"
            f"  {type(exc).__name__}: {exc}\n"
            f"请确认在项目根目录运行,且该文件存在:\n  {SCRIPTS_DIR / 'character_resolver.py'}"
        ) from exc
    for attr in ("available_characters", "resolve_character", "output_dir"):
        if not callable(getattr(character_resolver, attr, None)):
            raise ResolverImportError(
                f"scripts\\character_resolver.py 缺少函数 {attr}(),"
                "请确认该文件为最新版。")
    return character_resolver


@dataclass(frozen=True)
class CharacterChoice:
    """人物下拉一项:name 为传给 generate_portrait(character=) 的值。"""
    name: str
    label: str
    status: str
    error: str = ""

    @property
    def display(self) -> str:
        if self.error:
            return f"{self.name} — 解析失败 [{self.status}]"
        if self.name == "none":
            return f"none — {self.label}（不锁人物）[{self.status}]"
        return f"{self.name} — {self.label} [{self.status}]"


def character_choices(resolver) -> list[CharacterChoice]:
    """人物列表: 数据源 resolver.available_characters(),含 status/label。

    单个人物解析失败不拖垮整个列表,该项标出错误、生成时再明确报错。
    """
    choices: list[CharacterChoice] = []
    for name in resolver.available_characters():
        try:
            profile = resolver.resolve_character(name)
            choices.append(CharacterChoice(
                name=name,
                label=getattr(profile, "label", "") or name,
                status=getattr(profile, "status", "") or "?",
            ))
        except Exception as exc:
            choices.append(CharacterChoice(
                name=name, label=name, status="?",
                error=f"{type(exc).__name__}: {exc}"))
    return choices


def preview_output_dir(resolver, character: str, mode: str,
                       root: Path = ROOT) -> Path:
    """输出目录预览(不创建): 随人物/mode 更新,规则见 resolver.output_dir。"""
    if mode not in MODE_NAMES:
        raise ValueError(f"未知 mode: {mode!r},可用: {', '.join(MODE_NAMES)}")
    profile = resolver.resolve_character(character)
    return Path(resolver.output_dir(profile, mode, root=root))


def effective_scene(mode: str, scene: str, profile=None) -> str:
    """最终场景文本: 空则用人物默认场景;painting/portrait 加风格前缀。"""
    text = (scene or "").strip()
    if not text and profile is not None:
        text = (getattr(profile, "default_scene", "") or "").strip()
    if not text:
        text = "自然光日常场景"
    prefix = _MODE_SCENE_PREFIX.get(mode, "")
    if prefix and not text.startswith(prefix):
        text = prefix + text
    return text


def effective_outfit(outfit: str, profile=None) -> str:
    """最终服装文本: 空则用人物默认服装。"""
    text = (outfit or "").strip()
    if not text and profile is not None:
        text = (getattr(profile, "default_outfit", "") or "").strip()
    return text or "日常合体服装"


def run_generation(resolver, *, character: str, mode: str, scene: str,
                   outfit: str, count: int, strength: float,
                   root: Path = ROOT, log=lambda _msg: None,
                   generator_factory=None) -> list[str]:
    """同步生成 count 张,返回成功图片路径列表;有失败则抛 RuntimeError。

    generator_factory(out_dir) -> 具 generate_portrait 的对象;
    默认创建 skills.image_generator.skill.ImageGenerator(锁脸逻辑)。
    单张失败不中断其余张,最后汇总报错(已成功的路径在日志中可见)。
    """
    if count < 1:
        raise ValueError(f"数量至少 1,当前: {count}")
    profile = resolver.resolve_character(character)  # 未知人物在此明确报错
    out_dir = preview_output_dir(resolver, character, mode, root=root)
    out_dir.mkdir(parents=True, exist_ok=True)
    scene_text = effective_scene(mode, scene, profile)
    outfit_text = effective_outfit(outfit, profile)
    log(f"人物={character} mode={mode} 数量={count} strength={strength}")
    log(f"场景: {scene_text}")
    log(f"服装: {outfit_text}")
    log(f"输出目录: {out_dir}")
    if getattr(profile, "is_none", False):
        log("none: 不锁人物,0 张参考图,文生图通用人物。")
    if getattr(profile, "status", "") == "template":
        log("提示: 该人物为模板(status=template),参考图较少,锁脸效果有限。")

    if generator_factory is None:
        def generator_factory(out):  # noqa: F811 - 默认工厂
            from skills.image_generator.skill import ImageGenerator
            return ImageGenerator({"output_dir": str(out)})
    gen = generator_factory(out_dir)

    saved: list[str] = []
    errors: list[str] = []
    for i in range(1, count + 1):
        log(f"[{i}/{count}] 生成中…")
        try:
            result = gen.generate_portrait(
                scene_text, outfit_text,
                strength=strength, character=character)
        except Exception as exc:
            errors.append(f"第 {i} 张异常: {type(exc).__name__}: {exc}")
            log(f"[{i}/{count}] 失败: {errors[-1]}")
            continue
        if not isinstance(result, dict) or result.get("status") != "success":
            detail = (result.get("error") if isinstance(result, dict)
                      else repr(result)) or "未知错误"
            errors.append(f"第 {i} 张失败: {detail}")
            log(f"[{i}/{count}] 失败: {detail}")
            continue
        path = (result.get("result") or {}).get("image_path") or ""
        if not path:
            errors.append(f"第 {i} 张返回成功但无 image_path: {result!r}")
            log(f"[{i}/{count}] 失败: {errors[-1]}")
            continue
        saved.append(str(path))
        log(f"[{i}/{count}] 已保存: {path}")
    if errors:
        raise RuntimeError(
            f"{len(errors)}/{count} 张生成失败"
            f"(成功 {len(saved)} 张):\n" + "\n".join(errors))
    return saved


# ---------------------------------------------------------------------------
# Qt 层: PySide6 未装时不定义 GUI 类,main() 明确提示 pip install 并退出
# ---------------------------------------------------------------------------

try:
    from PySide6.QtCore import Qt, QThread, QUrl, Signal
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
        QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
        QPushButton, QSpinBox, QVBoxLayout, QWidget,
    )
    QT_IMPORT_ERROR: Exception | None = None
except Exception as _exc:  # ModuleNotFoundError 或 Qt 运行库缺失
    QT_IMPORT_ERROR = _exc


if QT_IMPORT_ERROR is None:

    class GenerateWorker(QThread):
        """后台生成线程: 不卡界面;日志/结果经信号回主线程。"""
        log_message = Signal(str)
        succeeded = Signal(list)
        failed = Signal(str)

        def __init__(self, resolver, params: dict, parent=None):
            super().__init__(parent)
            self._resolver = resolver
            self._params = params

        def run(self) -> None:
            try:
                saved = run_generation(
                    self._resolver, log=self.log_message.emit,
                    **self._params)
            except Exception as exc:
                self.log_message.emit(traceback.format_exc())
                self.failed.emit(str(exc))
            else:
                self.succeeded.emit(saved)

    class MainWindow(QMainWindow):
        def __init__(self, resolver):
            super().__init__()
            self._resolver = resolver
            self._worker: GenerateWorker | None = None
            self.setWindowTitle("ArtForge 人物锁脸出图")
            self.resize(760, 620)
            self._build_ui()
            self._reload_characters()
            self._on_mode_changed()  # 同步 strength 默认值与输出预览

        # ---- 界面 ----
        def _build_ui(self) -> None:
            central = QWidget(self)
            layout = QVBoxLayout(central)
            form = QFormLayout()

            char_row = QHBoxLayout()
            self.character_combo = QComboBox()
            self.character_combo.currentIndexChanged.connect(
                self._update_preview)
            self.refresh_button = QPushButton("刷新人物")
            self.refresh_button.clicked.connect(self._reload_characters)
            char_row.addWidget(self.character_combo, 1)
            char_row.addWidget(self.refresh_button)
            form.addRow("人物:", char_row)

            self.mode_combo = QComboBox()
            for name, label in MODES:
                self.mode_combo.addItem(label, name)
            self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
            form.addRow("模式 mode:", self.mode_combo)

            self.scene_edit = QLineEdit()
            self.scene_edit.setPlaceholderText(
                "留空用人物默认场景,如: 咖啡馆窗边,坐着转头看向镜头")
            form.addRow("场景:", self.scene_edit)

            self.outfit_edit = QLineEdit()
            self.outfit_edit.setPlaceholderText(
                "留空用人物默认服装,如: 酒红针织连衣裙")
            form.addRow("服装:", self.outfit_edit)

            num_row = QHBoxLayout()
            self.count_spin = QSpinBox()
            self.count_spin.setRange(1, 20)
            self.count_spin.setValue(4)
            self.count_spin.setSuffix(" 张")
            self.strength_spin = QDoubleSpinBox()
            self.strength_spin.setRange(0.0, 1.0)
            self.strength_spin.setSingleStep(0.05)
            self.strength_spin.setDecimals(2)
            self.strength_spin.setValue(0.6)
            num_row.addWidget(QLabel("数量:"))
            num_row.addWidget(self.count_spin)
            num_row.addWidget(QLabel("强度 strength:"))
            num_row.addWidget(self.strength_spin)
            num_row.addStretch(1)
            form.addRow("", num_row)
            layout.addLayout(form)

            out_row = QHBoxLayout()
            self.output_label = QLabel("输出目录: —")
            self.output_label.setWordWrap(True)
            self.output_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            self.open_dir_button = QPushButton("打开输出目录")
            self.open_dir_button.clicked.connect(self._open_output_dir)
            out_row.addWidget(self.output_label, 1)
            out_row.addWidget(self.open_dir_button)
            layout.addLayout(out_row)

            self.generate_button = QPushButton("生成")
            self.generate_button.setMinimumHeight(40)
            self.generate_button.clicked.connect(self._start_generation)
            layout.addWidget(self.generate_button)

            layout.addWidget(QLabel("日志:"))
            self.log_view = QPlainTextEdit()
            self.log_view.setReadOnly(True)
            layout.addWidget(self.log_view, 1)
            self.setCentralWidget(central)
            self.statusBar().showMessage("就绪")

        # ---- 数据与预览 ----
        def _reload_characters(self) -> None:
            current = self._current_character()
            try:
                choices = character_choices(self._resolver)
            except Exception as exc:
                self._show_error("读取人物列表失败", exc)
                return
            self.character_combo.blockSignals(True)
            self.character_combo.clear()
            for choice in choices:
                self.character_combo.addItem(choice.display, choice.name)
                idx = self.character_combo.count() - 1
                tip = choice.error or f"status={choice.status}"
                self.character_combo.setItemData(
                    idx, tip, Qt.ItemDataRole.ToolTipRole)
            # 默认 heroine;刷新时尽量保持原选择
            target = current or "heroine"
            pos = self.character_combo.findData(target)
            self.character_combo.setCurrentIndex(pos if pos >= 0 else 0)
            self.character_combo.blockSignals(False)
            self._log(f"人物列表已加载: "
                      f"{', '.join(c.name for c in choices)}")
            self._update_preview()

        def _current_character(self) -> str:
            data = self.character_combo.currentData()
            return str(data) if data else ""

        def _current_mode(self) -> str:
            return str(self.mode_combo.currentData() or "daily")

        def _on_mode_changed(self) -> None:
            self.strength_spin.setValue(
                _MODE_STRENGTH.get(self._current_mode(), 0.6))
            self._update_preview()

        def _update_preview(self) -> None:
            character, mode = self._current_character(), self._current_mode()
            if not character:
                self.output_label.setText("输出目录: —(无可用人物)")
                return
            try:
                out = preview_output_dir(self._resolver, character, mode)
            except Exception as exc:
                self.output_label.setText(
                    f"输出目录: 解析失败 — {type(exc).__name__}: {exc}")
                return
            self.output_label.setText(f"输出目录: {out}")

        # ---- 动作 ----
        def _open_output_dir(self) -> None:
            try:
                out = preview_output_dir(
                    self._resolver, self._current_character(),
                    self._current_mode())
                out.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                self._show_error("打开输出目录失败", exc)
                return
            if not QDesktopServices.openUrl(
                    QUrl.fromLocalFile(str(out))):
                self._show_error(
                    "打开输出目录失败",
                    RuntimeError(f"系统未能打开目录:\n{out}"))
                return
            self._log(f"已打开输出目录: {out}")

        def _set_busy(self, busy: bool) -> None:
            for widget in (self.generate_button, self.refresh_button,
                           self.character_combo, self.mode_combo,
                           self.scene_edit, self.outfit_edit,
                           self.count_spin, self.strength_spin):
                widget.setEnabled(not busy)
            self.generate_button.setText("生成中…" if busy else "生成")
            self.statusBar().showMessage("生成中…" if busy else "就绪")

        def _start_generation(self) -> None:
            if self._worker is not None and self._worker.isRunning():
                return
            character = self._current_character()
            if not character:
                self._show_error("无法生成",
                                 RuntimeError("人物列表为空,请检查 "
                                              "assets\\characters。"))
                return
            params = dict(
                character=character,
                mode=self._current_mode(),
                scene=self.scene_edit.text(),
                outfit=self.outfit_edit.text(),
                count=self.count_spin.value(),
                strength=self.strength_spin.value(),
            )
            self._set_busy(True)
            self._log("开始生成…")
            worker = GenerateWorker(self._resolver, params, parent=self)
            worker.log_message.connect(self._log)
            worker.succeeded.connect(self._on_succeeded)
            worker.failed.connect(self._on_failed)
            worker.finished.connect(lambda: self._set_busy(False))
            self._worker = worker
            worker.start()

        def _on_succeeded(self, saved: list) -> None:
            self._log(f"生成完成,共 {len(saved)} 张。")
            self.statusBar().showMessage(f"生成完成:{len(saved)} 张")
            self._update_preview()

        def _on_failed(self, message: str) -> None:
            self._log(f"生成失败: {message}")
            self.statusBar().showMessage("生成失败,详见日志")
            QMessageBox.critical(self, "生成失败", message)

        # ---- 工具 ----
        def _log(self, message: str) -> None:
            stamp = datetime.now().strftime("%H:%M:%S")
            self.log_view.appendPlainText(f"[{stamp}] {message}")

        def _show_error(self, title: str, exc: Exception) -> None:
            message = f"{type(exc).__name__}: {exc}"
            self._log(f"{title}: {message}")
            QMessageBox.critical(self, title, message)

        def closeEvent(self, event) -> None:
            if self._worker is not None and self._worker.isRunning():
                QMessageBox.warning(
                    self, "正在生成",
                    "生成尚未完成,请等本批结束后再关闭窗口。")
                event.ignore()
                return
            event.accept()

else:
    GenerateWorker = None  # type: ignore[assignment]
    MainWindow = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 启动: 依赖缺失明确提示并退出,不静默失败
# ---------------------------------------------------------------------------

def _fatal(message: str) -> int:
    """打印致命错误并退出;pythonw 无控制台时再弹 Windows 消息框。"""
    print(message, file=sys.stderr)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
                None, message, "ArtForge GUI 启动失败", 0x10)
        except Exception:
            pass  # 控制台已打印,弹窗失败不掩盖原错误
    return 2


def main(argv: list[str] | None = None) -> int:
    if QT_IMPORT_ERROR is not None:
        return _fatal(
            "未安装 PySide6,无法启动原生 GUI。\n"
            f"导入错误: {type(QT_IMPORT_ERROR).__name__}: {QT_IMPORT_ERROR}\n\n"
            "请在项目根目录执行安装后重试:\n"
            "    pip install PySide6\n"
            "    python gui_pyside6.py")
    try:
        resolver = load_resolver()
    except ResolverImportError as exc:
        return _fatal(str(exc))
    app = QApplication(argv if argv is not None else sys.argv)
    window = MainWindow(resolver)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
