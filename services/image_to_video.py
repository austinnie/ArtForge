# services/image_to_video.py
"""
图片 → 视频 合成器（供 AI MV 脚本调用）
用 ffmpeg 把多张图合成带淡入淡出转场的视频
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional


class ImageToVideo:
    def __init__(self, ffmpeg: Optional[str] = None):
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg")
        if not self.ffmpeg:
            raise RuntimeError("未找到 ffmpeg，请先安装")

    def build(
        self,
        images: List[Path],
        output: Path,
        per_image: float = 4.0,
        size: str = "1920x1080",
        bgm: Optional[Path] = None,
        fade: float = 0.5,
        durations: Optional[List[float]] = None,
        ken_burns: bool = True,
    ) -> Path:
        """
        合成视频。
        - per_image: 每张停留秒数
        - fade: 每张的淡入淡出（不跨图，只做单张淡入淡出）
        """
        if not images:
            raise ValueError("images 为空")

        W, H = map(int, size.split("x"))
        output.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="af_i2v_") as tmp:
            tmp_dir = Path(tmp)
            segs = []

            durs = list(durations) if durations else [per_image] * len(images)
            if len(durs) < len(images):
                durs += [per_image] * (len(images) - len(durs))
            for i, img in enumerate(images):
                dur = max(1.0, float(durs[i]))
                seg = tmp_dir / f"seg_{i:03d}.mp4"
                if ken_burns:
                    # Ken Burns:预放大2倍后 zoompan 推/拉/摇,交替运镜
                    frames = max(30, int(dur * 30))
                    mode = i % 4
                    if mode == 0:  # 推近
                        z = f"min(1+0.18*on/{frames},1.18)"
                        x = "iw/2-(iw/zoom/2)"; y = "ih/2-(ih/zoom/2)"
                    elif mode == 1:  # 拉远
                        z = f"max(1.18-0.18*on/{frames},1.0)"
                        x = "iw/2-(iw/zoom/2)"; y = "ih/2-(ih/zoom/2)"
                    elif mode == 2:  # 左摇到右
                        z = "1.12"
                        x = f"(iw-iw/zoom)*on/{frames}"; y = "ih/2-(ih/zoom/2)"
                    else:  # 右摇到左
                        z = "1.12"
                        x = f"(iw-iw/zoom)*(1-on/{frames})"; y = "ih/2-(ih/zoom/2)"
                    vf = (
                        f"scale={W*2}:{H*2}:force_original_aspect_ratio=increase,"
                        f"crop={W*2}:{H*2},"
                        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:"
                        f"s={W}x{H}:fps=30,setsar=1,"
                        f"fade=t=in:st=0:d={fade},"
                        f"fade=t=out:st={max(0.0, dur-fade)}:d={fade},"
                        f"format=yuv420p"
                    )
                else:
                    vf = (
                        f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,"
                        f"setsar=1,"
                        f"fade=t=in:st=0:d={fade},"
                        f"fade=t=out:st={max(0.0, dur-fade)}:d={fade},"
                        f"format=yuv420p"
                    )
                # zoompan d=frames 已把单帧展开为 frames 帧;若再 -loop 1 -t dur
                # 喂入 dur*30 帧,每帧都被展开,时长膨胀约 frames 倍(实测
                # 5 秒补段变 159.5 秒)。Ken Burns 只喂单帧。
                input_args = (["-i", str(img)] if ken_burns else
                              ["-loop", "1", "-t", str(dur), "-i", str(img)])
                subprocess.run([
                    self.ffmpeg, "-y",
                    *input_args,
                    "-vf", vf,
                    "-r", "30",
                    "-c:v", "libx264", "-preset", "medium",
                    "-crf", "20", "-pix_fmt", "yuv420p",
                    str(seg),
                ], capture_output=True, check=True)
                segs.append(seg)

            # 合并:多段用 xfade 交叉转场(重叠 fade 秒),失败回退 concat
            merged = tmp_dir / "merged.mp4"
            merged_ok = False
            if len(segs) > 1:
                xf = min(float(fade), 0.5)
                inputs = []
                for s_ in segs:
                    inputs += ["-i", str(s_)]
                filt = []
                offset = float(durs[0]) - xf
                prev = "[0:v]"
                for i in range(1, len(segs)):
                    out_lbl = f"[v{i}]" if i < len(segs) - 1 else "[vout]"
                    filt.append(
                        f"{prev}[{i}:v]xfade=transition=fade:"
                        f"duration={xf}:offset={max(0.0, offset):.3f}{out_lbl}")
                    prev = out_lbl
                    offset += float(durs[i]) - xf
                r = subprocess.run([
                    self.ffmpeg, "-y", *inputs,
                    "-filter_complex", ";".join(filt),
                    "-map", "[vout]", "-r", "30",
                    "-c:v", "libx264", "-preset", "medium",
                    "-crf", "20", "-pix_fmt", "yuv420p", str(merged),
                ], capture_output=True)
                merged_ok = (r.returncode == 0 and merged.exists()
                             and merged.stat().st_size > 0)
            if not merged_ok:
                concat = tmp_dir / "concat.txt"
                concat.write_text(
                    "\n".join(f"file '{s.as_posix()}'" for s in segs),
                    encoding="utf-8")
                subprocess.run([
                    self.ffmpeg, "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat),
                    "-c", "copy", str(merged),
                ], capture_output=True, check=True)

            # 加 BGM:显式 -t 目标时长,不靠 -shortest(音频流可能拉长)
            if bgm and Path(bgm).exists():
                total_dur = sum(float(x) for x in durs[:len(images)])
                if len(segs) > 1:
                    total_dur -= min(float(fade), 0.5) * (len(segs) - 1)
                subprocess.run([
                    self.ffmpeg, "-y",
                    "-i", str(merged),
                    "-stream_loop", "-1", "-i", str(bgm),
                    "-t", f"{max(0.1, total_dur):.3f}", "-shortest",
                    "-af", "volume=0.6,afade=t=in:st=0:d=1",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    str(output),
                ], capture_output=True, check=True)
            else:
                shutil.copy2(merged, output)

        return output