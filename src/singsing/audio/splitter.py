"""乐句停顿自动切镜引擎（将精确歌词时间轴切分为 4~8 秒治愈叙事分镜 + 动态相框槽位编排）。"""

from __future__ import annotations

from singsing.schemas import CameraMotion, FramePosition, LyricLine, Shot

# 日系治愈手绘 4 色情绪循环色板（淡青蓝 → 暖杏夕阳 → 柔米暖光 → 暮蓝星河）
DEFAULT_MOOD_PALETTE: list[str] = [
    "#B8C8E8",
    "#F6CFA0",
    "#E8CEAA",
    "#6E82B4",
]

DEFAULT_MOTIONS: list[CameraMotion] = [
    CameraMotion.ZOOM_IN,
    CameraMotion.PAN_RIGHT,
    CameraMotion.ZOOM_OUT,
    CameraMotion.PAN_LEFT,
]


def _choose_frame_positions(n_shots: int, is_instrumental: list[bool], dynamic_frame: bool) -> list[FramePosition]:
    """为每个分镜编排有呼吸感的独立相框槽位轨迹。

    规则：
    - 片头前奏（idx == 0 且纯伴奏） -> STAGE_CENTER（空白/序幕居中主角神态大特写，随后转场进入相框）；
    - 中段间奏/片尾纯空镜 -> HIDDEN（纯水彩意境故事呼吸）；
    - 普通演唱分镜 -> BOTTOM_LEFT 与 BOTTOM_RIGHT 优雅交替；
    - 情感高潮收尾（最后一段有歌词的镜头，且总镜数 >= 3） -> CENTER_FOCUS（居中特写聚焦）。
    """
    if not dynamic_frame:
        return [FramePosition.BOTTOM_LEFT] * n_shots

    positions: list[FramePosition] = []
    vocal_indices = [i for i, inst in enumerate(is_instrumental) if not inst]
    climax_idx = (
        vocal_indices[-1]
        if (len(vocal_indices) >= 3 or (len(vocal_indices) >= 2 and any(is_instrumental)))
        else -1
    )

    side_toggle = 0
    for i in range(n_shots):
        if is_instrumental[i]:
            positions.append(FramePosition.STAGE_CENTER if i == 0 else FramePosition.HIDDEN)
        elif i == climax_idx:
            positions.append(FramePosition.CENTER_FOCUS)
        else:
            pos = FramePosition.BOTTOM_LEFT if side_toggle % 2 == 0 else FramePosition.BOTTOM_RIGHT
            positions.append(pos)
            side_toggle += 1
    return positions


def split_lyrics_into_shots(
    lyrics: list[LyricLine],
    total_duration: float,
    *,
    min_shot_sec: float = 3.2,
    target_shot_sec: float = 5.2,
    max_shot_sec: float = 8.2,
    interlude_threshold_sec: float = 2.4,
    dynamic_frame: bool = True,
) -> list[Shot]:
    """根据歌词停顿/换气点与时长阈值，将整首歌自动切分为无缝衔接的 Shot 时间轴。"""
    dur = round(float(total_duration), 3)
    if dur <= 0:
        raise ValueError("total_duration 必须大于 0。")

    if not lyrics:
        return [
            Shot(
                id="shot_01",
                start=0.0,
                end=dur,
                lyric_text="",
                scene_description_zh="全片意境空镜",
                mood_color=DEFAULT_MOOD_PALETTE[0],
                camera_motion=CameraMotion.ZOOM_IN,
                frame_position=FramePosition.BOTTOM_LEFT,
            )
        ]

    # 1. 先按乐句停顿把歌词分组（每组对应一个连续演唱分镜），同时识别较长前奏/间奏/尾奏
    raw_segments: list[tuple[float, float, list[LyricLine], bool]] = []  # (start, end, lines, is_instrumental)

    # 1.1 检查前奏空镜
    first_start = lyrics[0].start
    cur_t = 0.0
    if first_start >= interlude_threshold_sec:
        raw_segments.append((0.0, first_start, [], True))
        cur_t = first_start

    # 1.2 动态规划 / 贪心停顿优先切分连续乐句
    group: list[LyricLine] = [lyrics[0]]
    group_start = cur_t

    def _flush_group(end_time: float) -> None:
        nonlocal group, group_start
        if group:
            raw_segments.append((group_start, end_time, list(group), False))
            group = []

    for i in range(1, len(lyrics)):
        prev_ln = lyrics[i - 1]
        cur_ln = lyrics[i]
        gap = max(0.0, cur_ln.start - prev_ln.end)
        group_dur_if_cut = prev_ln.end - group_start
        group_dur_if_merge = cur_ln.end - group_start

        # 遇到明显间奏停顿：直接切分并插入纯故事空镜
        if gap >= interlude_threshold_sec:
            mid_cut = prev_ln.end + min(0.35, gap * 0.2)
            _flush_group(mid_cut)
            raw_segments.append((mid_cut, cur_ln.start, [], True))
            group = [cur_ln]
            group_start = cur_ln.start
            continue

        # 决定是否在 prev_ln 与 cur_ln 的换气间隙切镜
        should_cut = False
        if group_dur_if_merge > max_shot_sec and group_dur_if_cut >= min_shot_sec * 0.7:
            should_cut = True
        elif group_dur_if_cut >= target_shot_sec * 0.85 and gap >= 0.25:
            should_cut = True
        elif group_dur_if_cut >= target_shot_sec and (group_dur_if_merge - target_shot_sec) > (
            target_shot_sec - group_dur_if_cut
        ):
            should_cut = True

        if should_cut:
            cut_t = prev_ln.end + gap * 0.5
            _flush_group(cut_t)
            group = [cur_ln]
            group_start = cut_t
        else:
            group.append(cur_ln)

    # 1.3 收尾与尾奏检查
    last_end = lyrics[-1].end
    if dur - last_end >= interlude_threshold_sec:
        outro_start = last_end + 0.3
        _flush_group(outro_start)
        raw_segments.append((outro_start, dur, [], True))
    else:
        _flush_group(dur)

    # 2. 清理极短碎片（<1.2s 的非空镜并入相邻镜）并强制首尾无缝严丝合缝
    cleaned: list[tuple[float, float, list[LyricLine], bool]] = []
    for seg in raw_segments:
        s0, s1, seg_lines, is_inst = seg
        if s1 - s0 < 1.0 and cleaned and not is_inst and not cleaned[-1][3]:
            p0, _p1, p_lines, p_inst = cleaned[-1]
            cleaned[-1] = (p0, s1, p_lines + seg_lines, p_inst)
        else:
            cleaned.append(seg)

    # 精确对齐边界：首镜从 0.0 开始，末镜到 dur 结束，相邻镜严密相接
    final_segs: list[tuple[float, float, list[LyricLine], bool]] = []
    for idx, (s0, s1, seg_lines, is_inst) in enumerate(cleaned):
        ns0 = 0.0 if idx == 0 else final_segs[-1][1]
        ns1 = dur if idx == len(cleaned) - 1 else round(s1, 3)
        if ns1 <= ns0 + 0.05:
            ns1 = min(dur, round(ns0 + 0.2, 3))
        final_segs.append((round(ns0, 3), round(ns1, 3), seg_lines, is_inst))

    is_inst_flags = [seg[3] for seg in final_segs]
    positions = _choose_frame_positions(len(final_segs), is_inst_flags, dynamic_frame=dynamic_frame)

    shots: list[Shot] = []
    for idx, (s0, s1, seg_lines, is_inst) in enumerate(final_segs):
        lyric_joined = " / ".join(ln.text for ln in seg_lines)
        desc = "纯意境水彩空镜（间奏/呼吸留白）" if is_inst else f"歌词乐句分镜：{lyric_joined}"
        shots.append(
            Shot(
                id=f"shot_{idx + 1:02d}",
                start=s0,
                end=s1,
                lyric_text=lyric_joined,
                scene_description_zh=desc,
                mood_color=DEFAULT_MOOD_PALETTE[idx % len(DEFAULT_MOOD_PALETTE)],
                camera_motion=DEFAULT_MOTIONS[idx % len(DEFAULT_MOTIONS)],
                frame_position=positions[idx],
            )
        )
    return shots
