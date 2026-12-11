"""FFmpeg 双主体四层独立解耦核心合成引擎（背景画面主体 + 人物相框主体）。

两大核心视觉主体与四层封装：
  1. 背景画面主体（`_build_background_layer`）：
     [shots[]]（静态 2.5D 运镜或 I2V 动态短片）─▶ 柔和溶解转场
     ─▶ 1/4 分辨率快速 Bloom ─▶ 循环暖金光尘 ─▶ 轻通透暖棕底部渐变
  2. 人物相框表现主体（`_build_singer_frame_layer`）：
     支持开场无框大特写 `stage_center` ─▶ 连续缩放位移入框转场 ─▶
     独立黑胶 + 同步 1:1 歌手 + 手绘拍立得复合相框 `[singer_card]` 动态换位与显隐
  3. 全局质感胶水与字母原声封装：
     水彩纸纹正片叠底 + 分段避让空白特写暗角 + 呼吸感强对比度 ASS 字幕 + 无损母带音频
  4. 独立透明相框复合素材导出（`render_singer_card_composite_mov`）：
     供剪映专业版草稿 Track 2 直接透明叠加并整框一键拖拽。
"""

from __future__ import annotations

import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from rich.console import Console

from singsing.config import CanvasPreset, FONTS_DIR, get_canvas_preset
from singsing.render.assets import (
    PolaroidLayerSpec,
    ensure_shared_textures,
    generate_polaroid_layer_assets,
    generate_stage_center_mask,
    generate_top_capsule,
)
from singsing.render.subtitles import build_ass_subtitles
from singsing.schemas import CameraMotion, FramePosition, Project, Shot, ShotTransitionType, StyleConfig, VisualMode

console = Console()


def resolve_active_singer_video(
    project_dir: Path | str,
    project: Project,
    *,
    strict: bool = False,
) -> Path | None:
    """按全局虚拟人物开关解析当前实际入框的歌手视频路径。

    - 虚拟人物模块开启（`virtual_module_enabled=True`）：优先 `driven_video`，缺失时回落 `source_video`。
    - 虚拟人物模块关闭（纯实拍模式 `virtual_module_enabled=False`）：强制跳过 `driven_video`，直接使用 `source_video`。
    """
    proj_dir = Path(project_dir).resolve()
    if project.virtual_module_enabled:
        rel_path = project.singer.driven_video or project.singer.source_video
    else:
        rel_path = project.singer.source_video
    if not rel_path:
        return None
    cand = (proj_dir / rel_path).resolve()
    if not cand.exists():
        if strict:
            raise FileNotFoundError(f"找不到歌手视频文件: {cand}")
        return None
    return cand


@dataclass(frozen=True)
class StageTransitionFrameState:
    """连续缩放位移入框转场在单帧时刻 `u ∈ [0, 1]` 的几何状态。"""

    u: float
    center_x: float
    center_y: float
    side_px: float
    tilt_deg: float
    feather_px: float
    card_alpha: float
    vinyl_angle_deg: float


def compute_stage_transition_geometry(
    p: float,
    t_sec: float,
    preset: CanvasPreset,
    slot_pos: FramePosition,
    layer_spec: PolaroidLayerSpec,
    style: StyleConfig,
) -> StageTransitionFrameState:
    """计算无框大特写 (`stage_center`) 平滑缩放、位移并落入拍立得相框的连续几何状态。"""
    p_clamped = max(0.0, min(1.0, float(p)))
    u = p_clamped * p_clamped * (3.0 - 2.0 * p_clamped)

    st_x, st_y, st_side = preset.stage_center_box
    src_cx = st_x + st_side / 2.0
    src_cy = st_y + st_side / 2.0

    slot = preset.get_frame_slot(slot_pos.value) or preset.frame_slots["bottom_left"]
    ox = slot.card_x - layer_spec.card_x0 * slot.scale
    oy = slot.card_y - layer_spec.card_y0 * slot.scale
    tgt_cx = ox + layer_spec.rot_inner_cx * slot.scale
    tgt_cy = oy + layer_spec.rot_inner_cy * slot.scale
    tgt_side = preset.polaroid.inner_w * slot.scale

    float_src = style.frame_float_px * math.sin(t_sec * 1.0) if style.frame_float_px > 0.01 else 0.0
    float_tgt = style.frame_float_px * math.sin(t_sec * 1.15) if style.frame_float_px > 0.01 else 0.0
    float_dy = float_src * (1.0 - u) + float_tgt * u

    cur_cx = src_cx + (tgt_cx - src_cx) * u
    cur_cy = src_cy + (tgt_cy - src_cy) * u + float_dy
    cur_side = st_side + (tgt_side - st_side) * u
    cur_tilt = style.polaroid_tilt_deg * u
    feather_px = 34.0 * (1.0 - u)
    card_alpha = min(1.0, max(0.0, (u - 0.12) / 0.88)) if u < 1.0 else 1.0
    vinyl_angle_deg = -(style.vinyl_spin_rpm * 6.0 * t_sec)
    return StageTransitionFrameState(
        u=u,
        center_x=cur_cx,
        center_y=cur_cy,
        side_px=cur_side,
        tilt_deg=cur_tilt,
        feather_px=feather_px,
        card_alpha=card_alpha,
        vinyl_angle_deg=vinyl_angle_deg,
    )


def _build_smooth_rounded_mask(side: int, feather_px: float, progress_u: float) -> Image.Image:
    """生成从柔边水彩羽化平滑收缩为清晰圆角内窗的 Alpha 遮罩。"""
    if feather_px <= 1.2:
        return Image.new("L", (side, side), 255)
    yy, xx = np.mgrid[0:side, 0:side].astype(np.float32)
    half = side / 2.0
    margin = max(1.0, float(feather_px))
    rx = max(8.0, half - margin)
    corner_r = min(72.0, side * 0.14) * max(0.05, 1.0 - progress_u * 0.85)
    inner_x = max(1.0, rx - corner_r)
    inner_y = max(1.0, rx - corner_r)

    qx = np.maximum(np.abs(xx - half) - inner_x, 0.0)
    qy = np.maximum(np.abs(yy - half) - inner_y, 0.0)
    sdf = np.sqrt(qx * qx + qy * qy) - corner_r

    alpha = np.clip(1.0 - sdf / max(1.0, margin * 0.85), 0.0, 1.0)
    alpha = (alpha * alpha * (3.0 - 2.0 * alpha)) * 255.0
    return Image.fromarray(alpha.astype(np.uint8), mode="L")


def _extract_singer_frames_rgba(
    singer_file: Path,
    clip_start: float,
    t_start: float,
    t_end: float,
    fps: int,
    side: int,
) -> list[Image.Image]:
    """用 FFmpeg 精确切片提取过渡窗口内的同步歌手帧（零漂移 + 暖色对齐）。"""
    dur = max(0.05, t_end - t_start)
    n_expected = max(2, int(round(dur * fps)))
    src_ss = max(0.0, clip_start + t_start)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{src_ss:.3f}",
        "-t",
        f"{dur + 0.15:.3f}",
        "-i",
        str(singer_file),
        "-vf",
        (
            f"fps={fps},"
            "colorbalance=rm=0.015:gm=0.0:bm=-0.01,"
            f"scale={side}:{side}:force_original_aspect_ratio=increase,"
            f"crop={side}:{side},setsar=1,format=rgba"
        ),
        "-frames:v",
        str(n_expected),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=False)
    frame_bytes = side * side * 4
    frames: list[Image.Image] = []
    if res.returncode == 0 and len(res.stdout) >= frame_bytes:
        count = len(res.stdout) // frame_bytes
        for idx in range(count):
            chunk = res.stdout[idx * frame_bytes : (idx + 1) * frame_bytes]
            frames.append(Image.frombytes("RGBA", (side, side), chunk))
    while len(frames) < n_expected:
        frames.append(frames[-1].copy() if frames else Image.new("RGBA", (side, side), (245, 240, 221, 255)))
    return frames[:n_expected]


def _render_stage_to_frame_transition_mov(
    *,
    singer_file: Path,
    preset: CanvasPreset,
    style: StyleConfig,
    layer_spec: PolaroidLayerSpec,
    slot_pos: FramePosition,
    t_start: float,
    t_end: float,
    fps: int,
    clip_start: float,
    out_mov: Path,
) -> Path:
    """生成透明 RGBA 连续缩放位移入框过渡短片（`.mov` png/rgba）。"""
    out_mov.parent.mkdir(parents=True, exist_ok=True)
    _, _, st_side = preset.stage_center_box
    singer_frames = _extract_singer_frames_rgba(singer_file, clip_start, t_start, t_end, fps, st_side)
    n_frames = len(singer_frames)

    card_base = Image.open(layer_spec.card_png).convert("RGBA")
    vinyl_base = Image.open(layer_spec.vinyl_png).convert("RGBA") if layer_spec.vinyl_png else None
    slot = preset.get_frame_slot(slot_pos.value) or preset.frame_slots["bottom_left"]
    tgt_side = preset.polaroid.inner_w * slot.scale

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{preset.width}x{preset.height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "png",
        "-pix_fmt",
        "rgba",
        str(out_mov),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    try:
        for fi in range(n_frames):
            p = fi / max(1, n_frames - 1)
            t_sec = t_start + fi / float(fps)
            st = compute_stage_transition_geometry(p, t_sec, preset, slot_pos, layer_spec, style)

            frame_canvas = Image.new("RGBA", (preset.width, preset.height), (0, 0, 0, 0))
            side_i = max(16, int(round(st.side_px)))
            scale_rel = st.side_px / max(1.0, tgt_side)
            card_scale = slot.scale * scale_rel

            # 1. 黑胶与拍立得跟随当前尺寸及中心渐显
            card_layer_patch: Image.Image | None = None
            if st.card_alpha > 0.01:
                comp = Image.new("RGBA", (layer_spec.layer_w, layer_spec.layer_h), (0, 0, 0, 0))
                if vinyl_base is not None:
                    v_rot = vinyl_base.rotate(st.vinyl_angle_deg, resample=Image.Resampling.BICUBIC, expand=False)
                    comp.alpha_composite(v_rot, dest=(layer_spec.vinyl_x, layer_spec.vinyl_y))
                comp.alpha_composite(card_base, dest=(0, 0))
                scaled_w = max(16, int(round(layer_spec.layer_w * card_scale)))
                scaled_h = max(16, int(round(layer_spec.layer_h * card_scale)))
                comp_scaled = comp.resize((scaled_w, scaled_h), Image.Resampling.BILINEAR)
                if st.card_alpha < 0.999:
                    arr = np.array(comp_scaled)
                    arr[:, :, 3] = np.clip(arr[:, :, 3].astype(np.float32) * st.card_alpha, 0, 255).astype(np.uint8)
                    comp_scaled = Image.fromarray(arr, mode="RGBA")
                card_layer_patch = comp_scaled

            # 2. 先放底层渐显相框上的黑胶部分（若不拆开，先把歌手放上、再扣切窗口；此处把黑胶先垫在歌手下面，纸框盖在歌手上面最准确）
            if st.card_alpha > 0.01 and vinyl_base is not None:
                v_comp = Image.new("RGBA", (layer_spec.layer_w, layer_spec.layer_h), (0, 0, 0, 0))
                v_rot = vinyl_base.rotate(st.vinyl_angle_deg, resample=Image.Resampling.BICUBIC, expand=False)
                v_comp.alpha_composite(v_rot, dest=(layer_spec.vinyl_x, layer_spec.vinyl_y))
                sw_v = max(16, int(round(layer_spec.layer_w * card_scale)))
                sh_v = max(16, int(round(layer_spec.layer_h * card_scale)))
                v_scaled = v_comp.resize((sw_v, sh_v), Image.Resampling.BILINEAR)
                if st.card_alpha < 0.999:
                    arr_v = np.array(v_scaled)
                    arr_v[:, :, 3] = np.clip(arr_v[:, :, 3].astype(np.float32) * st.card_alpha, 0, 255).astype(np.uint8)
                    v_scaled = Image.fromarray(arr_v, mode="RGBA")
                vx = int(round(st.center_x - layer_spec.rot_inner_cx * card_scale))
                vy = int(round(st.center_y - layer_spec.rot_inner_cy * card_scale))
                frame_canvas.alpha_composite(v_scaled, dest=(max(-sw_v, vx), max(-sh_v, vy))) if (
                    0 <= vx and 0 <= vy
                ) else frame_canvas.paste(v_scaled, (vx, vy), v_scaled)

            # 3. 歌手实时画面按平滑缓动缩小、带入倾斜角并羽化收缩
            s_patch = singer_frames[fi].resize((side_i, side_i), Image.Resampling.BILINEAR)
            s_mask = _build_smooth_rounded_mask(side_i, st.feather_px, st.u)
            s_patch.putalpha(s_mask)
            if abs(st.tilt_deg) > 0.02:
                s_patch = s_patch.rotate(-st.tilt_deg, resample=Image.Resampling.BICUBIC, expand=True)
            sx = int(round(st.center_x - s_patch.width / 2.0))
            sy = int(round(st.center_y - s_patch.height / 2.0))
            frame_canvas.paste(s_patch, (sx, sy), s_patch)

            # 4. 拍立得纸框叠在最上方包裹歌手内视窗
            if card_layer_patch is not None:
                c_only = card_base.resize(card_layer_patch.size, Image.Resampling.BILINEAR)
                if st.card_alpha < 0.999:
                    arr_c = np.array(c_only)
                    arr_c[:, :, 3] = np.clip(arr_c[:, :, 3].astype(np.float32) * st.card_alpha, 0, 255).astype(np.uint8)
                    c_only = Image.fromarray(arr_c, mode="RGBA")
                cx_card = int(round(st.center_x - layer_spec.rot_inner_cx * card_scale))
                cy_card = int(round(st.center_y - layer_spec.rot_inner_cy * card_scale))
                frame_canvas.paste(c_only, (cx_card, cy_card), c_only)

            proc.stdin.write(frame_canvas.tobytes())
    finally:
        proc.stdin.close()

    stderr_text = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"生成连续缩放位移入框过渡视频失败:\n{stderr_text}")
    return out_mov


def _escape_ffmpeg_filter_path(path: Path) -> str:
    posix = path.resolve().as_posix()
    return posix.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _build_ken_burns_filter(
    input_idx: int,
    out_label: str,
    motion: CameraMotion,
    duration: float,
    preset: CanvasPreset,
    fps: int,
    zoom_delta: float = 0.04,
) -> str:
    w, h = preset.width, preset.active_story_height
    up_w, up_h = int(w * 1.5), int(h * 1.5)
    frames = max(1, int(round(duration * fps)))
    prog = f"on/{max(1, frames - 1)}"
    zd = max(0.0, zoom_delta)
    z_max = 1.0 + zd

    if motion == CameraMotion.ZOOM_IN:
        z_expr = f"1.0+{zd:.4f}*({prog})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion == CameraMotion.ZOOM_OUT:
        z_expr = f"{z_max:.4f}-{zd:.4f}*({prog})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion == CameraMotion.PAN_LEFT:
        z_expr = f"{z_max:.4f}"
        x_expr = f"(iw-iw/zoom)*(1-({prog}))"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion == CameraMotion.PAN_RIGHT:
        z_expr = f"{z_max:.4f}"
        x_expr = f"(iw-iw/zoom)*({prog})"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion == CameraMotion.PAN_UP:
        z_expr = f"{z_max:.4f}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = f"(ih-ih/zoom)*(1-({prog}))"
    else:
        z_expr = "1.0"
        x_expr = "0"
        y_expr = "0"

    return (
        f"[{input_idx}:v]"
        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
        f"crop={up_w}:{up_h},setsar=1,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={w}x{h}:fps={fps},"
        f"format=rgba,setpts=PTS-STARTPTS"
        f"[{out_label}]"
    )


def _probe_video_duration_safe(video_path: Path) -> float | None:
    """使用 ffprobe 轻量读取动态短片实际时长，用于平滑变速铺满整个分镜区间。"""
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            val = float(res.stdout.strip())
            if val > 0.05:
                return val
    except Exception:  # noqa: BLE001
        pass
    return None


def _build_video_shot_filter(
    input_idx: int,
    out_label: str,
    duration: float,
    preset: CanvasPreset,
    fps: int,
    src_duration: float | None = None,
) -> str:
    w, h = preset.width, preset.active_story_height
    pts_expr = "PTS-STARTPTS"
    if src_duration is not None and src_duration > 0.1 and src_duration < duration:
        # 温和拉长播放速度以完整覆盖分镜，避免动态短片提前静止或截断
        factor = min(1.85, (duration + 0.08) / src_duration)
        pts_expr = f"{factor:.4f}*(PTS-STARTPTS)"
    return (
        f"[{input_idx}:v]"
        f"scale={w}:{h}:force_original_aspect_ratio=increase,"
        f"crop={w}:{h},setsar=1,"
        f"setpts={pts_expr},fps={fps},"
        f"tpad=stop_mode=clone:stop_duration=2.0,"
        f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,format=rgba"
        f"[{out_label}]"
    )


def _resolve_shot_media(project_dir: Path, shot: Shot) -> tuple[Path, bool]:
    if shot.visual_mode == VisualMode.I2V_CLIP and shot.video_path:
        vpath = (project_dir / shot.video_path).resolve()
        if vpath.exists():
            return vpath, True
    if shot.image_path:
        ipath = (project_dir / shot.image_path).resolve()
        if ipath.exists():
            return ipath, False
    raise FileNotFoundError(f"分镜 {shot.id} 缺少可用的图片或视频文件（image_path={shot.image_path}）")


def _group_visible_frame_segments(
    shots: list[Shot],
    position_override: str = "auto",
) -> list[tuple[FramePosition, float, float]]:
    """合并连续相同拍立得槽位的分镜区间，支持工作台全局位置覆盖并过滤 HIDDEN / STAGE_CENTER。"""
    if position_override == "hidden":
        return []
    forced_pos = FramePosition(position_override) if position_override != "auto" else None
    segments: list[tuple[FramePosition, float, float]] = []
    for shot in shots:
        if shot.frame_position == FramePosition.STAGE_CENTER:
            continue
        eff_pos = forced_pos if forced_pos is not None else shot.frame_position
        if eff_pos in (FramePosition.HIDDEN, FramePosition.STAGE_CENTER):
            continue
        if segments and segments[-1][0] == eff_pos and abs(segments[-1][2] - shot.start) < 0.05:
            pos, s0, _ = segments[-1]
            segments[-1] = (pos, s0, shot.end)
        else:
            segments.append((eff_pos, shot.start, shot.end))
    return segments


def _group_stage_segments(shots: list[Shot]) -> list[tuple[float, float]]:
    """提取无框居中主角特写（STAGE_CENTER）的连续时间区间。"""
    segments: list[tuple[float, float]] = []
    for shot in shots:
        if shot.frame_position != FramePosition.STAGE_CENTER:
            continue
        if segments and abs(segments[-1][1] - shot.start) < 0.05:
            segments[-1] = (segments[-1][0], shot.end)
        else:
            segments.append((shot.start, shot.end))
    return segments


def _detect_video_encoder() -> tuple[str, list[str]]:
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            check=False,
        )
        if "h264_nvenc" in res.stdout:
            return "h264_nvenc", ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "19"]
    except OSError:
        pass
    return "libx264", ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]


def _build_background_layer(
    *,
    filters: list[str],
    project: Project,
    preset: CanvasPreset,
    style: StyleConfig,
    proj_dir: Path,
    inputs: list[str],
    dust_path: Path | None,
    grad_path: Path,
) -> tuple[str, int]:
    """构建视觉主体 1：故事背景画面层（静态 2.5D/动态 I2V 分镜 + 溶解转场 + Bloom + 光尘 + 渐变）。"""
    min_shot_dur = min(s.duration for s in project.shots)
    cf = min(style.crossfade_sec, max(0.0, min_shot_dur * 0.42))
    n_shots = len(project.shots)
    # 按全片编排为每对相邻分镜计算实际交叠溶解时长（CUT 为硬切 0.0）
    edge_cf: list[float] = [0.0] * n_shots
    for idx in range(1, n_shots):
        tr = project.shots[idx].transition
        edge_cf[idx] = 0.0 if tr == ShotTransitionType.CUT else cf

    for idx, shot in enumerate(project.shots):
        media_path, is_video = _resolve_shot_media(proj_dir, shot)
        seg_dur = shot.duration + (edge_cf[idx + 1] if idx < n_shots - 1 else 0.0)
        inputs.extend(["-i", str(media_path)])
        if is_video:
            src_dur = _probe_video_duration_safe(media_path)
            filters.append(_build_video_shot_filter(idx, f"shot_{idx}", seg_dur, preset, project.fps, src_duration=src_dur))
        else:
            filters.append(
                _build_ken_burns_filter(
                    idx,
                    f"shot_{idx}",
                    shot.camera_motion,
                    seg_dur,
                    preset,
                    project.fps,
                    zoom_delta=style.ken_burns_zoom,
                )
            )

    story_label = "shot_0"
    if n_shots > 1:
        for idx in range(1, n_shots):
            next_label = f"story_xf_{idx}"
            offset = project.shots[idx].start
            cur_cf = edge_cf[idx]
            if cur_cf > 0.01:
                filters.append(
                    f"[{story_label}][shot_{idx}]"
                    f"xfade=transition=fade:duration={cur_cf:.3f}:offset={offset:.3f}"
                    f"[{next_label}]"
                )
            else:
                filters.append(f"[{story_label}][shot_{idx}]concat=n=2:v=1:a=0[{next_label}]")
            story_label = next_label

    # 上下分屏零遮挡模式：将上方 65% 纯净故事画面铺在暖米画纸全画布顶端，下方 35% 留给歌手相框与歌词舞台
    if preset.story_canvas_height is not None and preset.story_canvas_height < preset.height:
        filters.append(
            f"color=c=0xF5EFE4:s={preset.width}x{preset.height}"
            f":r={project.fps}:d={project.duration:.3f},format=rgba[split_paper_base]"
        )
        filters.append(
            f"[split_paper_base][{story_label}]overlay=0:0:shortest=1[split_composed]"
        )
        story_label = "split_composed"

    next_in = n_shots
    dust_idx: int | None = None
    if dust_path is not None:
        dust_idx = next_in
        inputs.extend(["-stream_loop", "-1", "-i", str(dust_path)])
        next_in += 1

    grad_idx = next_in
    inputs.extend(["-i", str(grad_path)])
    next_in += 1

    cur = story_label
    if style.bloom_opacity > 0.001:
        bw = max(16, (preset.width // 4) & ~1)
        bh = max(16, (preset.height // 4) & ~1)
        sigma_small = max(1.0, style.bloom_sigma / 4.0)
        filters.append(f"[{cur}]format=gbrp,split=2[story_base][story_blur_in]")
        filters.append(
            f"[story_blur_in]scale={bw}:{bh}:flags=bilinear,"
            f"gblur=sigma={sigma_small:.2f},"
            f"eq=brightness=-0.12:saturation=1.15,"
            f"scale={preset.width}:{preset.height}:flags=bilinear,format=gbrp[story_bloom]"
        )
        filters.append(
            f"[story_base][story_bloom]"
            f"blend=all_mode=screen:all_opacity={style.bloom_opacity:.3f}[story_glow]"
        )
        cur = "story_glow"

    if dust_idx is not None:
        filters.append(
            f"[{dust_idx}:v]fps={project.fps},"
            f"scale={preset.width}:{preset.height}:flags=bicubic,setsar=1,format=gbrp[dust_rgb]"
        )
        filters.append(f"[{cur}]format=gbrp[cur_for_dust]")
        filters.append(
            f"[cur_for_dust][dust_rgb]"
            f"blend=all_mode=screen:all_opacity={style.dust_opacity:.3f}:shortest=1[with_dust]"
        )
        cur = "with_dust"

    filters.append(f"[{cur}]format=rgba[story_rgba]")
    filters.append(f"[story_rgba][{grad_idx}:v]overlay=0:0:eof_action=repeat:shortest=0[bg_grad]")
    return "bg_grad", next_in


def _build_singer_card_subgraph(
    *,
    filters: list[str],
    fps: int,
    duration: float,
    preset: CanvasPreset,
    style: StyleConfig,
    layer_spec: PolaroidLayerSpec,
    singer_label: str | None,
    vinyl_idx: int | None,
    polaroid_idx: int,
    out_label: str = "singer_card",
) -> None:
    """组装局部 RGBA 人物拍立得复合层（缓慢旋转黑胶 + 倾斜同步歌手 + 拍立得纸框）。"""
    filters.append(
        f"color=c=black@0.0:s={layer_spec.layer_w}x{layer_spec.layer_h}"
        f":r={fps}:d={duration:.3f},format=rgba[sc_base]"
    )
    sc_cur = "sc_base"

    if vinyl_idx is not None:
        omega = style.vinyl_spin_rpm * 2.0 * math.pi / 60.0
        if omega > 1e-4:
            filters.append(
                f"[{vinyl_idx}:v]format=rgba,"
                f"rotate={omega:.6f}*t:c=none:ow=iw:oh=ih[vinyl_spin]"
            )
        else:
            filters.append(f"[{vinyl_idx}:v]format=rgba[vinyl_spin]")
        filters.append(
            f"[{sc_cur}][vinyl_spin]"
            f"overlay={layer_spec.vinyl_x}:{layer_spec.vinyl_y}:shortest=1[sc_vinyl]"
        )
        sc_cur = "sc_vinyl"

    if singer_label is not None:
        p = preset.polaroid
        pad_rot = 18
        sw, sh = p.inner_w + pad_rot, p.inner_h + pad_rot
        sx = int(round(layer_spec.rot_inner_cx - sw / 2.0))
        sy = int(round(layer_spec.rot_inner_cy - sh / 2.0))
        rot_rad = math.radians(style.polaroid_tilt_deg)
        filters.append(
            f"[{singer_label}]"
            f"scale={sw}:{sh}:force_original_aspect_ratio=increase,"
            f"crop={sw}:{sh},setsar=1,"
            f"format=rgba,"
            f"rotate={rot_rad:.6f}:c=none:ow={sw}:oh={sh}[singer_rot]"
        )
        filters.append(
            f"[{sc_cur}][singer_rot]"
            f"overlay={sx}:{sy}:eof_action=repeat:shortest=0[sc_singer]"
        )
        sc_cur = "sc_singer"

    filters.append(f"[{sc_cur}][{polaroid_idx}:v]overlay=0:0:eof_action=repeat[{out_label}]")


def _build_singer_frame_layer(
    *,
    filters: list[str],
    cur_label: str,
    project: Project,
    preset: CanvasPreset,
    style: StyleConfig,
    stage_segments: list[tuple[float, float]],
    visible_segments: list[tuple[FramePosition, float, float]],
    singer_idx: int | None,
    stage_mask_idx: int | None,
    vinyl_idx: int | None,
    polaroid_idx: int | None,
    trans_idx: int | None,
    trans_window: tuple[float, float] | None,
    layer_spec: PolaroidLayerSpec | None,
) -> str:
    """构建视觉主体 2：人物相框表现层（无框大特写 + 连续缩放位移入框 + 拍立得复合相框动态槽位）。"""
    cur = cur_label
    singer_for_stage_lbl: str | None = None
    singer_for_card_lbl: str | None = None

    if singer_idx is not None:
        base_s = (
            f"[{singer_idx}:v]fps={project.fps},"
            f"colorbalance=rm=0.015:gm=0.0:bm=-0.01,format=rgba,setpts=PTS-STARTPTS"
        )
        if stage_segments and layer_spec is not None:
            filters.append(f"{base_s},split=2[singer_raw_stage][singer_raw_card]")
            singer_for_stage_lbl = "singer_raw_stage"
            singer_for_card_lbl = "singer_raw_card"
        elif stage_segments:
            filters.append(f"{base_s}[singer_raw_stage]")
            singer_for_stage_lbl = "singer_raw_stage"
        elif layer_spec is not None:
            filters.append(f"{base_s}[singer_raw_card]")
            singer_for_card_lbl = "singer_raw_card"

    has_cont_trans = trans_idx is not None and trans_window is not None

    # 2A. 无框沉浸大特写层（STAGE_CENTER）
    if stage_segments and singer_for_stage_lbl is not None and stage_mask_idx is not None:
        st_x, st_y, st_side = preset.stage_center_box
        filters.append(
            f"[{singer_for_stage_lbl}]scale={st_side}:{st_side}:force_original_aspect_ratio=increase,"
            f"crop={st_side}:{st_side},setsar=1,format=rgba[stage_rgb]"
        )
        filters.append(f"[{stage_mask_idx}:v]format=rgba,alphaextract[stage_alpha]")
        filters.append("[stage_rgb][stage_alpha]alphamerge[stage_hero]")

        n_st = len(stage_segments)
        if n_st == 1:
            st_branches = ["stage_hero"]
        else:
            st_branches = [f"stage_b_{i}" for i in range(n_st)]
            filters.append("[stage_hero]split=" + str(n_st) + "".join(f"[{lb}]" for lb in st_branches))

        for i, (s0, s1) in enumerate(stage_segments):
            is_last_stage_with_trans = has_cont_trans and i == (n_st - 1)
            eff_end = trans_window[0] if (is_last_stage_with_trans and trans_window is not None) else s1
            seg_dur = max(0.05, eff_end - s0)
            fade_d = min(max(0.45, style.frame_fade_sec), seg_dur * 0.35)
            ops = ["format=rgba"]
            if s0 > 0.01:
                ops.append(f"fade=t=in:st={s0:.3f}:d={fade_d:.3f}:alpha=1")
            if not is_last_stage_with_trans and s1 < project.duration - 0.01:
                ops.append(f"fade=t=out:st={s1 - fade_d:.3f}:d={fade_d:.3f}:alpha=1")
            st_ready = f"stage_ready_{i}"
            filters.append(f"[{st_branches[i]}]{','.join(ops)}[{st_ready}]")
            y_expr = f"'{st_y}+{style.frame_float_px:.2f}*sin(t*1.0)'" if style.frame_float_px > 0.01 else str(st_y)
            out_lbl = f"after_stage_{i}"
            end_vis = eff_end if is_last_stage_with_trans else min(project.duration, s1 + 0.12)
            filters.append(
                f"[{cur}][{st_ready}]"
                f"overlay=x={st_x}:y={y_expr}:enable='between(t,{s0:.3f},{end_vis:.3f})':shortest=1"
                f"[{out_lbl}]"
            )
            cur = out_lbl

    # 2A-bis. 连续缩放位移入框过渡短片（紧密衔接 [t_tr0, t_tr1]）
    if trans_idx is not None and trans_window is not None:
        t_tr0, t_tr1 = trans_window
        filters.append(f"[{trans_idx}:v]format=rgba,setpts=PTS-STARTPTS+{t_tr0:.3f}/TB[stage_to_frame_tr]")
        filters.append(
            f"[{cur}][stage_to_frame_tr]"
            f"overlay=0:0:enable='between(t,{t_tr0:.3f},{t_tr1:.3f})':eof_action=pass[after_stage_trans]"
        )
        cur = "after_stage_trans"

    # 2B. 独立歌手拍立得相框复合层
    if layer_spec is not None and polaroid_idx is not None and visible_segments:
        _build_singer_card_subgraph(
            filters=filters,
            fps=project.fps,
            duration=project.duration,
            preset=preset,
            style=style,
            layer_spec=layer_spec,
            singer_label=singer_for_card_lbl,
            vinyl_idx=vinyl_idx,
            polaroid_idx=polaroid_idx,
            out_label="singer_card",
        )

        m_segs = len(visible_segments)
        if m_segs == 1:
            seg_labels = ["singer_card"]
        else:
            seg_labels = [f"sc_branch_{i}" for i in range(m_segs)]
            filters.append(f"[singer_card]split={m_segs}" + "".join(f"[{lb}]" for lb in seg_labels))

        for i, (pos, s0, s1) in enumerate(visible_segments):
            slot = preset.get_frame_slot(pos.value)
            if slot is None:
                continue
            branch = seg_labels[i]
            seg_dur = max(0.05, s1 - s0)
            fade_d = min(style.frame_fade_sec, seg_dur * 0.35)

            eff_scale = max(0.55, min(1.45, slot.scale * style.frame_scale))
            ops: list[str] = ["format=rgba"]
            if abs(eff_scale - 1.0) > 0.005:
                tw = max(16, int(round(layer_spec.layer_w * eff_scale)) & ~1)
                th = max(16, int(round(layer_spec.layer_h * eff_scale)) & ~1)
                ops.append(f"scale={tw}:{th}:flags=lanczos")

            skip_first_fade_in = has_cont_trans and i == 0
            if not skip_first_fade_in and s0 > 0.01 and fade_d > 0.01:
                ops.append(f"fade=t=in:st={s0:.3f}:d={fade_d:.3f}:alpha=1")
            if s1 < project.duration - 0.01 and fade_d > 0.01:
                ops.append(f"fade=t=out:st={s1 - fade_d:.3f}:d={fade_d:.3f}:alpha=1")

            ready_lbl = f"sc_ready_{i}"
            filters.append(f"[{branch}]{','.join(ops)}[{ready_lbl}]")

            card_w_scaled = preset.polaroid.card_w * eff_scale
            card_h_scaled = preset.polaroid.card_h * eff_scale
            min_y = preset.story_canvas_height if preset.story_canvas_height is not None else 0
            target_card_x = max(0.0, min(preset.width - card_w_scaled, slot.card_x + style.frame_offset_x))
            target_card_y = max(float(min_y), min(preset.height - card_h_scaled, slot.card_y + style.frame_offset_y))
            ox = int(round(target_card_x - layer_spec.card_x0 * eff_scale))
            oy = int(round(target_card_y - layer_spec.card_y0 * eff_scale))
            if style.frame_float_px > 0.01:
                y_expr = f"'{oy}+{style.frame_float_px:.2f}*sin(t*1.15)'"
            else:
                y_expr = str(oy)

            out_lbl = f"after_sc_{i}"
            filters.append(
                f"[{cur}][{ready_lbl}]"
                f"overlay=x={ox}:y={y_expr}:enable='between(t,{s0:.3f},{s1:.3f})':shortest=1"
                f"[{out_lbl}]"
            )
            cur = out_lbl

    return cur


def render_singer_card_composite_mov(
    project_dir: Path | str,
    project: Project,
    out_mov: Path | str,
) -> tuple[Path, PolaroidLayerSpec] | None:
    """导出包含同步歌手、手绘拍立得纸框与缓慢旋转黑胶的透明 `.mov` 复合素材（供剪映整轨拖拽）。"""
    preset = get_canvas_preset(project.aspect_ratio, layout_mode=project.style.layout_mode)
    style = project.style
    proj_dir = Path(project_dir).resolve()
    project.apply_orchestration_to_shots()
    singer_file = resolve_active_singer_video(proj_dir, project, strict=False)

    visible_segments = _group_visible_frame_segments(project.shots, style.frame_position_override)
    if not visible_segments:
        return None

    out_path = Path(out_mov).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cache_dir = proj_dir / "cache"
    layer_spec = generate_polaroid_layer_assets(
        preset=preset,
        caption=project.singer.polaroid_caption,
        cache_dir=cache_dir,
        blank_placeholder=(singer_file is None),
        show_vinyl=style.show_vinyl,
        tilt_deg=style.polaroid_tilt_deg,
    )

    inputs: list[str] = []
    filters: list[str] = []
    next_in = 0
    singer_lbl: str | None = None
    vinyl_idx: int | None = None

    if singer_file is not None:
        clip_st = project.singer.clip_start
        if clip_st > 0.001:
            inputs.extend(["-ss", f"{clip_st:.3f}"])
        inputs.extend(["-t", f"{project.duration:.3f}", "-i", str(singer_file)])
        filters.append(
            f"[{next_in}:v]fps={project.fps},"
            f"colorbalance=rm=0.015:gm=0.0:bm=-0.01,format=rgba,setpts=PTS-STARTPTS[comp_singer_raw]"
        )
        singer_lbl = "comp_singer_raw"
        next_in += 1

    if layer_spec.vinyl_png is not None:
        vinyl_idx = next_in
        inputs.extend(["-loop", "1", "-framerate", str(project.fps), "-i", str(layer_spec.vinyl_png)])
        next_in += 1

    polaroid_idx = next_in
    inputs.extend(["-i", str(layer_spec.card_png)])
    next_in += 1

    _build_singer_card_subgraph(
        filters=filters,
        fps=project.fps,
        duration=project.duration,
        preset=preset,
        style=style,
        layer_spec=layer_spec,
        singer_label=singer_lbl,
        vinyl_idx=vinyl_idx,
        polaroid_idx=polaroid_idx,
        out_label="card_comp",
    )

    fc = ";\n".join(filters)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *inputs,
        "-filter_complex",
        fc,
        "-map",
        "[card_comp]",
        "-t",
        f"{project.duration:.3f}",
        "-c:v",
        "png",
        "-pix_fmt",
        "rgba",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"导出透明合并歌手相框复合视频失败:\n{res.stderr}")
    return out_path, layer_spec


def render_project(
    project_dir: Path | str,
    out_path: Path | str | None = None,
    use_hw_accel: bool = True,
) -> Path:
    """读取 project.json 并执行背景+相框双主体 4 层合成，输出成品 MP4。"""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("未在 PATH 中找到 ffmpeg，请确认已正确安装。")

    proj_dir = Path(project_dir).resolve()
    project = Project.load(proj_dir / "project.json")
    if not project.shots:
        raise ValueError("project.json 中没有任何分镜（shots 为空），无法渲染。")
    project.apply_orchestration_to_shots()

    preset = get_canvas_preset(project.aspect_ratio, layout_mode=project.style.layout_mode)
    style = project.style
    cache_dir = proj_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    output_file = Path(out_path) if out_path else (proj_dir / "output" / "preview.mp4")
    if not output_file.is_absolute():
        output_file = proj_dir / output_file
    output_file.parent.mkdir(parents=True, exist_ok=True)

    audio_file = (proj_dir / project.audio_path).resolve()
    if not audio_file.exists():
        raise FileNotFoundError(f"找不到音频文件: {audio_file}")

    singer_file = resolve_active_singer_video(proj_dir, project, strict=True)

    need_dust = style.dust_opacity > 0.001
    paper_path, grad_path, dust_path = ensure_shared_textures(
        preset,
        bottom_gradient_alpha=style.bottom_gradient_alpha,
        need_dust=need_dust,
    )

    stage_segments = _group_stage_segments(project.shots) if (singer_file is not None) else []
    visible_segments = _group_visible_frame_segments(project.shots, style.frame_position_override) if style.show_polaroid else []

    stage_mask_path: Path | None = None
    if stage_segments:
        _, _, st_side = preset.stage_center_box
        stage_mask_path = generate_stage_center_mask(
            st_side,
            cache_dir / f"stage_center_mask_{preset.aspect_ratio.replace(':', 'x')}.png",
        )

    layer_spec = (
        generate_polaroid_layer_assets(
            preset=preset,
            caption=project.singer.polaroid_caption,
            cache_dir=cache_dir,
            blank_placeholder=(singer_file is None),
            show_vinyl=style.show_vinyl,
            tilt_deg=style.polaroid_tilt_deg,
        )
        if visible_segments
        else None
    )

    # 检测并生成连续缩放位移入框过渡视频（stage_center -> visible_segments[0]）
    trans_mov_path: Path | None = None
    trans_window: tuple[float, float] | None = None
    first_polaroid_transition = ShotTransitionType.AUTO
    if visible_segments:
        v_s0_start = visible_segments[0][1]
        for sh in project.shots:
            if abs(sh.start - v_s0_start) < 0.06 and sh.frame_position not in (FramePosition.HIDDEN, FramePosition.STAGE_CENTER):
                first_polaroid_transition = sh.transition
                break
    allow_continuous_stage = (
        first_polaroid_transition == ShotTransitionType.CONTINUOUS_ZOOM_SLIDE
        or (
            first_polaroid_transition == ShotTransitionType.AUTO
            and style.stage_to_frame_transition == "continuous_zoom_slide"
        )
    )
    if (
        allow_continuous_stage
        and singer_file is not None
        and stage_segments
        and visible_segments
        and layer_spec is not None
        and stage_mask_path is not None
    ):
        st_s0, st_s1 = stage_segments[-1]
        v_pos0, v_s0, v_s1 = visible_segments[0]
        if abs(v_s0 - st_s1) < 0.06 and (st_s1 - st_s0) >= 0.9:
            tr_dur = min(style.stage_transition_sec, (st_s1 - st_s0) * 0.42, (v_s1 - v_s0) * 0.5)
            if tr_dur >= 0.2:
                t_tr0 = round(st_s1 - tr_dur, 3)
                t_tr1 = round(st_s1, 3)
                trans_mov_path = _render_stage_to_frame_transition_mov(
                    singer_file=singer_file,
                    preset=preset,
                    style=style,
                    layer_spec=layer_spec,
                    slot_pos=v_pos0,
                    t_start=t_tr0,
                    t_end=t_tr1,
                    fps=project.fps,
                    clip_start=project.singer.clip_start,
                    out_mov=cache_dir / "stage_to_frame_trans.mov",
                )
                trans_window = (t_tr0, t_tr1)

    capsule_path: Path | None = None
    capsule_text = project.singer.top_capsule_text or ""
    if style.show_top_capsule and capsule_text.strip():
        capsule_path = generate_top_capsule(
            preset=preset,
            text=capsule_text,
            out_path=cache_dir / f"top_capsule_{preset.aspect_ratio.replace(':', 'x')}.png",
        )

    ass_path: Path | None = None
    if project.lyrics:
        ass_path = build_ass_subtitles(
            lyrics=project.lyrics,
            preset=preset,
            style=style,
            out_path=cache_dir / "lyrics.ass",
        )

    inputs: list[str] = []
    filters: list[str] = []

    # 1. 背景画面主体
    cur, next_in = _build_background_layer(
        filters=filters,
        project=project,
        preset=preset,
        style=style,
        proj_dir=proj_dir,
        inputs=inputs,
        dust_path=dust_path,
        grad_path=grad_path,
    )

    # 注册人物相框主体与全局质感所需输入流
    singer_idx: int | None = None
    stage_mask_idx: int | None = None
    vinyl_idx: int | None = None
    polaroid_idx: int | None = None
    trans_idx: int | None = None

    if singer_file is not None and (stage_segments or layer_spec is not None):
        singer_idx = next_in
        clip_st = project.singer.clip_start
        if clip_st > 0.001:
            inputs.extend(["-ss", f"{clip_st:.3f}"])
        inputs.extend(["-t", f"{project.duration:.3f}", "-i", str(singer_file)])
        next_in += 1

    if stage_mask_path is not None:
        stage_mask_idx = next_in
        inputs.extend(["-loop", "1", "-framerate", str(project.fps), "-i", str(stage_mask_path)])
        next_in += 1

    if trans_mov_path is not None:
        trans_idx = next_in
        inputs.extend(["-i", str(trans_mov_path)])
        next_in += 1

    if layer_spec is not None:
        if layer_spec.vinyl_png is not None:
            vinyl_idx = next_in
            inputs.extend(["-loop", "1", "-framerate", str(project.fps), "-i", str(layer_spec.vinyl_png)])
            next_in += 1

        polaroid_idx = next_in
        inputs.extend(["-i", str(layer_spec.card_png)])
        next_in += 1

    capsule_idx: int | None = None
    if capsule_path is not None:
        capsule_idx = next_in
        inputs.extend(["-i", str(capsule_path)])
        next_in += 1

    paper_idx = next_in
    inputs.extend(["-loop", "1", "-framerate", str(project.fps), "-i", str(paper_path)])
    next_in += 1

    audio_idx = next_in
    if singer_file is not None and audio_file == singer_file and project.singer.clip_start > 0.001:
        inputs.extend(["-ss", f"{project.singer.clip_start:.3f}"])
    inputs.extend(["-i", str(audio_file)])
    next_in += 1

    # 2. 人物相框表现主体
    cur = _build_singer_frame_layer(
        filters=filters,
        cur_label=cur,
        project=project,
        preset=preset,
        style=style,
        stage_segments=stage_segments,
        visible_segments=visible_segments,
        singer_idx=singer_idx,
        stage_mask_idx=stage_mask_idx,
        vinyl_idx=vinyl_idx,
        polaroid_idx=polaroid_idx,
        trans_idx=trans_idx,
        trans_window=trans_window,
        layer_spec=layer_spec,
    )

    # 3. 全局手绘质感层（纸纹 + 暖色调 + 分段抑制空白特写暗角消除羽化微光环）
    if capsule_idx is not None:
        filters.append(f"[{cur}][{capsule_idx}:v]overlay=0:0:eof_action=repeat[with_capsule]")
        cur = "with_capsule"

    w_val = style.warmth
    filters.append(
        f"[{cur}]format=gbrp,"
        f"colorbalance=rm={w_val * 0.65:.3f}:gm=0.0:bm={-w_val * 0.45:.3f}"
        f":rh={w_val * 0.45:.3f}:gh=0.0:bh={-w_val * 0.30:.3f}"
        f"[warmed]"
    )
    cur = "warmed"

    if style.paper_texture_opacity > 0.001:
        filters.append(f"[{paper_idx}:v]format=gbrp[paper_rgb]")
        filters.append(
            f"[{cur}][paper_rgb]"
            f"blend=all_mode=multiply:all_opacity={style.paper_texture_opacity:.3f}:shortest=1[textured]"
        )
        cur = "textured"

    if style.vignette:
        # 关键修复：空白开场无框特写 (stage_center) 期间跳过暗角压暗，彻底消除羽化外缘与背景纸面光环色差
        if stage_segments:
            cond = "+".join(f"between(t,{s0:.3f},{s1:.3f})" for s0, s1 in stage_segments)
            filters.append(f"[{cur}]vignette=angle=PI/5.6:enable='not({cond})'[vig]")
        else:
            filters.append(f"[{cur}]vignette=angle=PI/5.6[vig]")
        cur = "vig"

    # 4. 呼吸感强对比度 ASS 字幕
    if ass_path is not None:
        escaped_ass = _escape_ffmpeg_filter_path(ass_path)
        if FONTS_DIR.exists():
            escaped_fonts = _escape_ffmpeg_filter_path(FONTS_DIR)
            filters.append(f"[{cur}]ass='{escaped_ass}':fontsdir='{escaped_fonts}',format=yuv420p[vout]")
        else:
            filters.append(f"[{cur}]ass='{escaped_ass}',format=yuv420p[vout]")
    else:
        filters.append(f"[{cur}]format=yuv420p[vout]")

    filter_complex = ";\n".join(filters)
    filter_script_path = cache_dir / "filter_complex.txt"
    filter_script_path.write_text(filter_complex, encoding="utf-8")

    enc_name, enc_args = _detect_video_encoder() if use_hw_accel else ("libx264", ["-c:v", "libx264", "-crf", "18"])

    def _run_ffmpeg(v_args: list[str]) -> subprocess.CompletedProcess[str]:
        fc_flag = "-/filter_complex" if len(filter_complex) > 20000 else "-filter_complex"
        fc_arg = str(filter_script_path) if fc_flag == "-/filter_complex" else filter_complex
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *inputs,
            fc_flag,
            fc_arg,
            "-map",
            "[vout]",
            "-map",
            f"{audio_idx}:a:0",
            "-t",
            f"{project.duration:.3f}",
            *v_args,
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-movflags",
            "+faststart",
            str(output_file),
        ]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    slot_summary = " → ".join(s.frame_position.value for s in project.shots)
    console.print(
        f"[cyan]正在合成视频[/cyan] ({preset.width}x{preset.height} @ {project.fps}fps, "
        f"编码器: [bold]{enc_name}[/bold], 入框转场: [bold]{'连续缩放位移' if trans_mov_path else style.stage_to_frame_transition}[/bold], "
        f"相框轨迹: [magenta]{slot_summary}[/magenta])..."
    )
    res = _run_ffmpeg(enc_args)
    if res.returncode != 0 and enc_name == "h264_nvenc":
        console.print("[yellow]NVENC 编码失败，自动切换为软件编码 libx264 重试...[/yellow]")
        res = _run_ffmpeg(["-c:v", "libx264", "-preset", "medium", "-crf", "18"])

    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg 渲染失败:\n{res.stderr}")

    return output_file
