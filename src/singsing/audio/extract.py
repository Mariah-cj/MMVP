"""音频提取与人声对齐预处理（成片 100% 保留原始无损主音轨，对齐仅使用临时人声增强轨）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from rich.console import Console

console = Console()


def probe_media_duration(media_path: Path | str) -> float:
    """使用 ffprobe 获取音频/视频精确时长（秒）。"""
    path = Path(media_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"找不到媒体文件: {path}")
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"ffprobe 无法解析时长 ({path}): {res.stderr}")
    return round(float(res.stdout.strip()), 3)


def extract_master_audio(
    input_media: Path | str,
    out_wav: Path | str,
    *,
    start: float = 0.0,
    duration: float | None = None,
) -> tuple[Path, float]:
    """提取 48kHz 立体声无损 PCM WAV 作为成片主音轨（绝不劣化用户原修音音质）。"""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("未在 PATH 中找到 ffmpeg。")

    src = Path(input_media).resolve()
    if not src.exists():
        raise FileNotFoundError(f"找不到输入媒体: {src}")

    dst = Path(out_wav).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start > 0.001:
        cmd.extend(["-ss", f"{start:.3f}"])
    cmd.extend(["-i", str(src)])
    if duration is not None and duration > 0.0:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-vn", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", str(dst)])

    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"主音轨提取失败:\n{res.stderr}")

    actual_dur = probe_media_duration(dst)
    return dst, actual_dur


def prepare_vocal_track_for_alignment(
    audio_path: Path | str,
    out_16k_wav: Path | str,
    *,
    separate_vocals: bool = False,
) -> Path:
    """准备供本地 Whisper 强制对齐使用的 16kHz 单声道人声增强轨（临时文件，不影响成片音轨）。"""
    src = Path(audio_path).resolve()
    dst = Path(out_16k_wav).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    vocal_input = src
    if separate_vocals:
        try:
            from audio_separator.separator import Separator  # type: ignore[import-not-found]

            console.print("[cyan]检测到 audio-separator，正在分离纯人声轨辅助对齐...[/cyan]")
            sep_dir = dst.parent / "_vocal_sep"
            sep_dir.mkdir(parents=True, exist_ok=True)
            sep = Separator(output_dir=str(sep_dir), output_single_stem="Vocals")
            sep.load_model()
            out_files = sep.separate(str(src))
            if out_files:
                candidate = Path(out_files[0])
                if not candidate.is_absolute():
                    candidate = sep_dir / candidate
                if candidate.exists():
                    vocal_input = candidate
        except ImportError:
            console.print(
                "[yellow]未安装 audio-separator，自动回退为 FFmpeg 轻量人声频段增强过滤（零额外显存）[/yellow]"
            )

    # 16kHz 单声道 + 人声核心频段增强 (100Hz~4800Hz) + 柔和动态归一化，提升轻唱/气声识别率
    af = "highpass=f=100,lowpass=f=4800,dynaudnorm=f=150:g=15:m=8.0"
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(vocal_input),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-af",
        af,
        "-acodec",
        "pcm_s16le",
        str(dst),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"人声预处理失败:\n{res.stderr}")
    return dst
