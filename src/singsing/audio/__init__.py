"""Level 2 音乐与歌词时间轴引擎（本地离线强制对齐 + 乐句停顿自动切镜）。"""

from singsing.audio.align import AlignmentResult, align_lyrics_local, parse_lyrics_input
from singsing.audio.extract import (
    extract_master_audio,
    prepare_vocal_track_for_alignment,
    probe_media_duration,
)
from singsing.audio.splitter import split_lyrics_into_shots

__all__ = [
    "AlignmentResult",
    "align_lyrics_local",
    "extract_master_audio",
    "parse_lyrics_input",
    "prepare_vocal_track_for_alignment",
    "probe_media_duration",
    "split_lyrics_into_shots",
]
