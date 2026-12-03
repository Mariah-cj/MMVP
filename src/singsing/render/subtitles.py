"""日系治愈风 ASS 动态字幕生成器（对标系列 03：真衬线/手写字体 + 抖音/Shorts 安全区 + 柔光呼吸感）。"""

from __future__ import annotations

from pathlib import Path

from singsing.config import CanvasPreset
from singsing.schemas import LyricLine, StyleConfig


def _fmt_ass_time(seconds: float) -> str:
    """将秒数格式化为 ASS 时间戳 H:MM:SS.cc（百分之一秒）。"""
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_ass_subtitles(
    lyrics: list[LyricLine],
    preset: CanvasPreset,
    style: StyleConfig,
    out_path: Path,
) -> Path:
    """根据歌词时间轴与平台安全区预设生成空气感 ASS 字幕文件。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    font_size = style.font_size or preset.lyric_font_size
    font_name = style.font_name
    spacing = style.lyric_spacing
    blur = style.lyric_blur
    fade_ms = style.lyric_fade_ms

    # ASS 颜色为 &HAABBGGRR（注意 BGR 顺序）：
    # PrimaryColour: 暖象牙白 #FFF8EE -> &H00EEF8FF
    # OutlineColour: 适度加强暖深棕描边 #1B120C -> &H3C0C121B，确保深色水面/夜景背景对比度 >= 4.5:1
    # BackColour:    柔光暖深阴影 #120A06 -> &H58060A12
    header = "\n".join(
        [
            "[Script Info]",
            "Title: Singsing Healing Lyrics",
            "ScriptType: v4.00+",
            f"PlayResX: {preset.width}",
            f"PlayResY: {preset.height}",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            (
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
                "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding"
            ),
            (
                f"Style: HealingLyric,{font_name},{font_size},"
                f"&H00EEF8FF,&H00D4E6FF,&H3C0C121B,&H58060A12,"
                f"0,0,0,0,100,100,{spacing},0,1,2.2,2.2,2,"
                f"{preset.lyric_margin_l},{preset.lyric_margin_r},{preset.lyric_margin_v},1"
            ),
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )

    events: list[str] = []
    # 非对称呼吸淡入淡出：入场柔和 (fade_ms)，退场干脆 (约 48% 时长)，避免淡出尾段在深色水域背景上发灰难辨
    fade_in_ms = fade_ms
    fade_out_ms = min(240, max(120, int(round(fade_ms * 0.48)))) if fade_ms > 0 else 0
    override_tag = f"{{\\blur{blur:.1f}\\fad({fade_in_ms},{fade_out_ms})}}"
    for line in lyrics:
        start_str = _fmt_ass_time(line.start)
        end_str = _fmt_ass_time(line.end)
        safe_text = line.text.replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")
        events.append(
            f"Dialogue: 0,{start_str},{end_str},HealingLyric,,0,0,0,,{override_tag}{safe_text}"
        )

    content = header + "\n" + "\n".join(events) + "\n"
    out_path.write_text(content, encoding="utf-8-sig")
    return out_path
