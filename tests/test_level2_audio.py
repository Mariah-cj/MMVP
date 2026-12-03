"""Level 2 音乐时间轴（纯文本/LRC解析、拼音DP强制对齐、乐句切镜）与底座配置单元测试。"""

from __future__ import annotations

import pytest

from singsing.audio.align import align_units_dp, parse_lyrics_input
from singsing.audio.splitter import split_lyrics_into_shots
from singsing.config import get_canvas_preset
from singsing.engines.liveportrait import AvatarDrivePreset, LivePortraitOptions
from singsing.schemas import FramePosition, LyricLine


def test_parse_plain_text_lyrics_cleans_comments_and_sections() -> None:
    raw = """
    # 测试注释
    [主歌]
    1. 我带着比身体重的行李
    游入尼罗河底

    [副歌]
    不确定 是不是这里
    """
    lines, lrc = parse_lyrics_input(lyrics_text=raw)
    assert lrc is None
    assert lines == ["我带着比身体重的行李", "游入尼罗河底", "不确定 是不是这里"]


def test_parse_lrc_lyrics_extracts_sorted_timestamps() -> None:
    raw = "[00:05.50]游入尼罗河底\n[00:01.20]我带着比身体重的行李\n"
    lines, lrc = parse_lyrics_input(lyrics_text=raw, total_duration=12.0)
    assert lines == ["我带着比身体重的行李", "游入尼罗河底"]
    assert lrc is not None and len(lrc) == 2
    assert lrc[0].start == pytest.approx(1.2, abs=0.01)
    assert lrc[1].start == pytest.approx(5.5, abs=0.01)
    assert lrc[0].end < lrc[1].start


def test_dp_forced_alignment_handles_homophones_and_missing_hum() -> None:
    lines = [
        "hu hu hu",
        "我带着比身体重的行李",
        "游入尼罗河底",
        "不确定是不是这里",
    ]
    # 模拟 ASR：漏掉轻唱 "hu hu hu"，且把「游入」误识为同音/近音「流入」、「这里」误识为「这理」
    asr_words = [
        ("我带着", 1.8, 3.0),
        ("比身体", 3.0, 4.1),
        ("重的行李", 4.1, 5.4),
        ("流入", 6.0, 6.9),
        ("尼罗河底", 6.9, 8.6),
        ("不确定", 11.5, 12.7),
        ("是不是", 12.7, 13.8),
        ("这理", 13.8, 14.9),
    ]
    aligned, matched, total = align_units_dp(lines, asr_words, audio_duration=16.0)
    assert len(aligned) == 4
    # 零错别字：正文必须 100% 保持原稿
    assert [ln.text for ln in aligned] == lines
    # 严格单调不重叠且在 [0, 16] 范围内
    for i, ln in enumerate(aligned):
        assert 0.0 <= ln.start < ln.end <= 16.0
        if i > 0:
            assert aligned[i - 1].end <= ln.start + 1e-6
    # 「游入」「这理」经拼音容错命中，命中率应很高
    assert matched >= 18
    assert aligned[1].start == pytest.approx(1.74, abs=0.25)
    assert aligned[2].start == pytest.approx(5.94, abs=0.25)
    assert aligned[3].start == pytest.approx(11.44, abs=0.25)


def test_shot_splitter_covers_full_duration_and_detects_interlude() -> None:
    lyrics = [
        LyricLine(index=0, start=0.3, end=3.2, text="第一句歌词"),
        LyricLine(index=1, start=3.6, end=6.0, text="第二句歌词"),
        # 6.0s -> 9.2s 存在 3.2s 间奏空镜
        LyricLine(index=2, start=9.2, end=12.4, text="副歌第一句"),
        LyricLine(index=3, start=12.8, end=15.6, text="副歌收尾句"),
    ]
    shots = split_lyrics_into_shots(lyrics, total_duration=16.0, dynamic_frame=True)
    assert len(shots) >= 3
    assert shots[0].start == 0.0
    assert shots[-1].end == 16.0
    # 验证无缝衔接
    for i in range(len(shots) - 1):
        assert shots[i].end == pytest.approx(shots[i + 1].start, abs=1e-6)
    # 间奏空镜自动隐藏相框，最后演唱镜切到 CENTER_FOCUS
    assert any(s.frame_position == FramePosition.HIDDEN for s in shots)
    assert shots[-1].frame_position == FramePosition.CENTER_FOCUS


def test_opening_intro_gets_stage_center_before_frame() -> None:
    lyrics = [
        LyricLine(index=0, start=5.0, end=9.8, text="我带着比身体重的行李 游入尼罗河底"),
        LyricLine(index=1, start=10.2, end=14.0, text="经过几道闪电 看到一堆光圈"),
        LyricLine(index=2, start=14.5, end=18.0, text="不确定 是不是这里"),
    ]
    shots = split_lyrics_into_shots(lyrics, total_duration=19.0, dynamic_frame=True)
    assert shots[0].frame_position == FramePosition.STAGE_CENTER
    assert shots[0].start == 0.0 and shots[0].end == pytest.approx(5.0, abs=0.01)
    assert shots[1].frame_position == FramePosition.BOTTOM_LEFT


def test_enlarged_polaroid_and_liveportrait_presets() -> None:
    p916 = get_canvas_preset("9:16").polaroid
    assert p916.inner_w == p916.inner_h == 472
    assert p916.card_w >= 522 and p916.card_h >= 645

    opts = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD)
    assert opts.enable_coupled_rig is True
    assert opts.fallback_pt5_norm is not None and len(opts.fallback_pt5_norm) == 5
