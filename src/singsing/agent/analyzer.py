"""素材感知分析器：从音视频时长、歌词情感与创作者意图中提取导演规划依据。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from singsing.config import AspectRatioLiteral
from singsing.schemas import Project

_STAGE_KEYWORDS = ("演唱会", "舞台", "舞美", "灯光", "霓虹", "荧光", "live", "燃", "摇滚", "电音", "律动")
_LIVE_ACTION_KEYWORDS = ("纯实拍", "不要虚拟", "不用虚拟", "不用猪", "真人出镜", "关闭虚拟")


class MaterialAnalysis(BaseModel):
    """当前工程素材状态与感知推荐摘要。"""

    duration: float = 0.0
    has_audio: bool = False
    has_video: bool = False
    lyric_count: int = 0
    has_timed_lyrics: bool = False
    suggested_mode: Literal["story_narrative", "stage_atmosphere"] = "story_narrative"
    suggested_aspect_ratio: AspectRatioLiteral = "9:16"
    suggested_virtual: bool = True
    key_themes: list[str] = Field(default_factory=list)
    summary_zh: str = ""


def _detect_aspect_ratio(text: str, default_ratio: AspectRatioLiteral) -> AspectRatioLiteral:
    if "16:9" in text or "16：9" in text or "横屏" in text:
        return "16:9"
    if "3:4" in text or "3：4" in text:
        return "3:4"
    if "4:3" in text or "4：3" in text:
        return "4:3"
    if "9:16" in text or "9：16" in text or "竖屏" in text:
        return "9:16"
    return default_ratio


def analyze_project_materials(
    proj_dir: Path | str,
    project: Project,
    user_intent: str = "",
) -> MaterialAnalysis:
    """扫描现有音视频、歌词与用户输入意图，生成结构化素材感知分析。"""
    p_dir = Path(proj_dir).resolve()
    has_audio = bool(project.audio_path and (p_dir / project.audio_path).exists())
    has_video = bool(
        (project.singer.source_video and (p_dir / project.singer.source_video).exists())
        or (project.raw_media_path and (p_dir / project.raw_media_path).exists())
    )

    combined_text = " ".join(
        [
            project.title,
            project.story_concept,
            user_intent,
            " ".join(l.text for l in project.lyrics[:12]),
        ]
    )
    low = combined_text.lower()

    suggested_mode: Literal["story_narrative", "stage_atmosphere"] = (
        "stage_atmosphere" if any(k in low for k in _STAGE_KEYWORDS) else "story_narrative"
    )
    suggested_virtual = project.virtual_module_enabled
    if any(k in user_intent for k in _LIVE_ACTION_KEYWORDS):
        suggested_virtual = False
    elif "虚拟" in user_intent or "猪猪侠" in user_intent:
        suggested_virtual = True

    suggested_aspect = _detect_aspect_ratio(user_intent, project.aspect_ratio)

    themes: list[str] = []
    for kw, tag in (
        ("母", "亲情回忆"),
        ("童年", "童年叙事"),
        ("星", "星空夜色"),
        ("雨", "雨夜微光"),
        ("海", "海风远行"),
        ("夕阳", "暖金色黄昏"),
        ("舞台", "舞美氛围"),
        ("灯光", "光影律动"),
    ):
        if kw in combined_text and tag not in themes:
            themes.append(tag)
    if not themes:
        themes.append("治愈绘本叙事" if suggested_mode == "story_narrative" else "抒情光影舞台")

    summary = (
        f"音频{'就绪' if has_audio else '待补充'}，时长 {project.duration:.1f}s，"
        f"歌词 {len(project.lyrics)} 句；倾向「{'演唱会舞美氛围' if suggested_mode == 'stage_atmosphere' else '故事绘本叙事'}」，"
        f"推荐画幅 {suggested_aspect}，{'启用虚拟歌手相框' if suggested_virtual else '纯实拍直入相框'}。"
    )
    return MaterialAnalysis(
        duration=project.duration,
        has_audio=has_audio,
        has_video=has_video,
        lyric_count=len(project.lyrics),
        has_timed_lyrics=bool(project.lyrics),
        suggested_mode=suggested_mode,
        suggested_aspect_ratio=suggested_aspect,
        suggested_virtual=suggested_virtual,
        key_themes=themes,
        summary_zh=summary,
    )
