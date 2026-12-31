# skills/comics/manga_bubble_adder/skill.py
"""
对话气泡添加器
"""

import sys
from pathlib import Path
from typing import Dict, Any, List, Optional
import logging

logger = logging.getLogger(__name__)

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False
    logger.warning("PIL 未安装，对话气泡功能受限")


class MangaBubbleAdder:
    """对话气泡添加器"""
    
    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}
        self.name = "manga_bubble_adder"
        self.version = "1.0.0"
        self.output_dir = Path(__file__).parent / "output"
        self.output_dir.mkdir(exist_ok=True)
        
        logger.info(f"MangaBubbleAdder v{self.version} 初始化完成")
    
    def execute(self, **kwargs) -> Dict[str, Any]:
        """添加对话气泡。

        文字严格等于传入 dialogue/narration,一字不改,只自动换行;
        对白用圆角气泡,旁白用独立矩形框,两者不混排。
        位置从四角候选中选细节最少处,避开画面中央人物脸部区。
        注意:raw 图若已含生图乱字,叠加气泡无法修复,必须靠生图
        prompt 的 no-text 约束在源头杜绝。
        """
        image_path = kwargs.get('image_path')
        dialogues = kwargs.get('dialogues', [])
        if isinstance(dialogues, str):
            dialogues = [dialogues]
        if not dialogues and kwargs.get('text'):
            dialogues = [kwargs['text']]
        if not dialogues and kwargs.get('dialogue'):
            dialogues = [kwargs['dialogue']]
        narration = kwargs.get('narration') or ''
        positions = kwargs.get('positions', [])
        bubble_style = kwargs.get('bubble_style', 'rounded')

        if not image_path:
            return {"status": "error", "error": "image_path 是必填参数"}
        if not PIL_AVAILABLE:
            return {"status": "error", "error": "PIL 未安装"}

        try:
            img = Image.open(image_path).convert("RGB")
            draw = ImageDraw.Draw(img)
            font_size = max(28, img.width // 24)
            font = self._load_font(font_size)

            placements = []
            # 旁白在下、对白在上,互不重叠;显式 positions 仍优先。
            if narration:
                placements.append(self._add_box(
                    img, draw, narration, font, font_size,
                    top=False, style='rectangle', kind='narration'))
            for i, dialogue in enumerate(dialogues):
                if not dialogue:
                    continue
                pos = positions[i] if i < len(positions) else None
                placements.append(self._add_box(
                    img, draw, dialogue, font, font_size,
                    top=True, style=bubble_style, kind='dialogue', pos=pos))

            output_path = Path(kwargs.get('output_path') or
                               (self.output_dir / f"bubbled_{Path(image_path).name}"))
            output_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(output_path)
            return {
                "status": "success",
                "output_path": str(output_path),
                "bubbles_added": len([d for d in dialogues if d]),
                "dialogues": list(dialogues),
                "narration": narration,
                "placements": placements,
            }
        except Exception as e:
            logger.error(f"添加气泡失败: {e}")
            return {"status": "error", "error": str(e)}

    @staticmethod
    def _load_font(size):
        for path in ("C:/Windows/Fonts/msyh.ttc",
                     "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                     "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
        return ImageFont.load_default()

    @staticmethod
    def _wrap(draw, text, font, max_w):
        """只插入换行,不增删任何字符。"""
        lines, line = [], ""
        for ch in str(text):
            if ch == "\n":
                lines.append(line); line = ""; continue
            if draw.textlength(line + ch, font=font) <= max_w or not line:
                line += ch
            else:
                lines.append(line); line = ch
        if line:
            lines.append(line)
        return lines or [""]

    def _add_box(self, img, draw, text, font, font_size, top, style, kind, pos=None):
        lines = self._wrap(draw, text, font, int(img.width * 0.62))
        pad = max(16, font_size // 2)
        line_h = int(font_size * 1.35)
        text_w = max(draw.textlength(x, font=font) for x in lines)
        w = min(img.width - 24, int(text_w + pad * 2))
        h = int(len(lines) * line_h + pad * 2)
        margin = max(18, img.width // 40)
        if pos:
            x, y = int(pos[0]), int(pos[1])
        else:
            candidates = [(margin, margin),
                          (img.width - w - margin, margin)] if top else [
                (margin, img.height - h - margin),
                (img.width - w - margin, img.height - h - margin)]
            gray = img.convert("L")

            def busyness(xy):
                crop = gray.crop((xy[0], xy[1], xy[0] + w, xy[1] + h))
                crop = crop.resize((40, 24))
                px = list(crop.getdata()); mean = sum(px) / len(px)
                return sum(abs(v - mean) for v in px) / len(px)

            # 四角都在中央脸部区之外;选细节最少的一角,减少遮挡画面元素。
            x, y = min(candidates, key=busyness)
        x = max(8, min(x, img.width - w - 8))
        y = max(8, min(y, img.height - h - 8))
        if style == 'rounded':
            draw.rounded_rectangle((x, y, x + w, y + h), radius=22,
                                   fill='white', outline='black', width=3)
        else:
            draw.rectangle((x, y, x + w, y + h),
                           fill='white', outline='black', width=3)
        for i, line in enumerate(lines):
            draw.text((x + pad, y + pad + i * line_h), line,
                      fill='black', font=font)
        return {"kind": kind, "text": text, "lines": lines,
                "box": [x, y, x + w, y + h]}

    def __repr__(self):
        return f"<MangaBubbleAdder(name={self.name})>"