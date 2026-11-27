"""FFmpeg 4 层独立解耦核心合成引擎（v1.2 底座封顶版）。

四大独立图层架构（全程关键混合严格走 gbrp 平面 RGB 彻底杜绝绿偏）：
  Layer 1 · 故事背景层：
    [shots[]] ─▶ 4% 极慢呼吸运镜 + 0.85s 柔和溶解转场
              ─▶ 1/4 分辨率快速柔光 Bloom（提速 ~10 倍，视觉等价）
              ─▶ 10 秒无缝循环暖金光尘粒子（screen, gbrp）
              ─▶ 轻通透暖棕底部渐变（峰值 alpha=96）

  Layer 2 · 独立歌手相框复合层（[singer_card]，局部 RGBA 独立流）：
    [透明底] + [慢转黑胶唱片] + [零漂移同步 1:1 歌手视频] + [手绘拍立得纸框]
    ─▶ 打包为一个独立 RGBA 复合图层，按每个 Shot 的 frame_position 动态调度：
       bottom_left / bottom_right / bottom_center / center_focus(1.18x) / hidden
    ─▶ 跨分镜换位或显隐自动叠加柔和 Alpha 淡入淡出 + 极轻悬浮呼吸感，全程 PTS 零偏移！

  Layer 3 · 全局质感胶水层：
    顶部极简曲名胶囊 + 全局暖杏色调 + gbrp 水彩纸纹正片叠底 + 轻柔暗角

  Layer 4 · 歌词与原声层：
    强制静态字体(fontsdir)烧录呼吸感真宋体 ASS 歌词 + 原始无损修音音轨
"""

from __future__ import annotations

import math
import shutil
import subprocess
from pathlib import Path

from rich.console import Console

from singsing.config import CanvasPreset, FONTS_DIR, get_canvas_preset
from singsing.render.assets import (
    ensure_shared_textures,
    generate_polaroid_layer_assets,
    generate_top_capsule,
)
from singsing.render.subtitles import build_ass_subtitles
from singsing.schemas import CameraMotion, FramePosition, Project, Shot, VisualMode

console = Console()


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
    w, h = preset.width, preset.height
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


def _build_video_shot_filter(
    input_idx: int,
    out_label: str,
    duration: float,
    preset: CanvasPreset,
    fps: int,
) -> str:
    w, h = preset.width, preset.height
    return (
        f"[{input_idx}:v]"
        f"scale={w}:{h}:force_original_aspect_ratio=increase,"
        f"crop={w}:{h},fps={fps},setsar=1,"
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


def _group_visible_frame_segments(shots: list[Shot]) -> list[tuple[FramePosition, float, float]]:
    """合并连续相同槽位的分镜区间，并过滤掉 HIDDEN 空镜段。"""
    segments: list[tuple[FramePosition, float, float]] = []
    for shot in shots:
        if shot.frame_position == FramePosition.HIDDEN:
            continue
        if segments and segments[-1][0] == shot.frame_position and abs(segments[-1][2] - shot.start) < 0.05:
            pos, s0, _ = segments[-1]
            segments[-1] = (pos, s0, shot.end)
        else:
            segments.append((shot.frame_position, shot.start, shot.end))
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


def render_project(
    project_dir: Path | str,
    out_path: Path | str | None = None,
    use_hw_accel: bool = True,
) -> Path:
    """读取 project.json 并执行 4 层独立解耦合成，输出成品 MP4。"""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("未在 PATH 中找到 ffmpeg，请确认已正确安装。")

    proj_dir = Path(project_dir).resolve()
    project = Project.load(proj_dir / "project.json")
    if not project.shots:
        raise ValueError("project.json 中没有任何分镜（shots 为空），无法渲染。")

    preset = get_canvas_preset(project.aspect_ratio)
    style = project.style
    cache_dir = proj_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    output_file = Path(out_path) if out_path else (proj_dir / "output" / "preview.mp4")
    if not output_file.is_absolute():
        output_file = proj_dir / output_file
    output_file.parent.mkdir(parents=True, exist_ok=True)

    # 1. 解析音频轨与可选歌手同步视频轨
    audio_file = (proj_dir / project.audio_path).resolve()
    if not audio_file.exists():
        raise FileNotFoundError(f"找不到音频文件: {audio_file}")

    singer_rel = project.singer.driven_video or project.singer.source_video
    singer_file = (proj_dir / singer_rel).resolve() if singer_rel else None
    if singer_file and not singer_file.exists():
        raise FileNotFoundError(f"找不到歌手视频文件: {singer_file}")

    # 2. 准备共享纹理（水彩纸纹、轻渐变、10 秒循环光尘视频）
    need_dust = style.dust_opacity > 0.001
    paper_path, grad_path, dust_path = ensure_shared_textures(
        preset,
        bottom_gradient_alpha=style.bottom_gradient_alpha,
        need_dust=need_dust,
    )

    # 3. 计算分镜级可见相框区间，按需生成独立紧凑相框复合层素材
    visible_segments = _group_visible_frame_segments(project.shots) if style.show_polaroid else []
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

    # 4. 可选顶部曲名胶囊 & 呼吸感 ASS 字幕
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

    # 5. 注册所有 FFmpeg 输入并构建 4 层 filter_complex
    inputs: list[str] = []
    filters: list[str] = []

    min_shot_dur = min(s.duration for s in project.shots)
    cf = min(style.crossfade_sec, max(0.0, min_shot_dur * 0.42))
    n_shots = len(project.shots)

    # --- Layer 1：故事分镜轨 ---
    for idx, shot in enumerate(project.shots):
        media_path, is_video = _resolve_shot_media(proj_dir, shot)
        seg_dur = shot.duration + (cf if idx < n_shots - 1 else 0.0)
        inputs.extend(["-i", str(media_path)])
        if is_video:
            filters.append(_build_video_shot_filter(idx, f"shot_{idx}", seg_dur, preset, project.fps))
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
            if cf > 0.01:
                filters.append(
                    f"[{story_label}][shot_{idx}]"
                    f"xfade=transition=fade:duration={cf:.3f}:offset={offset:.3f}"
                    f"[{next_label}]"
                )
            else:
                filters.append(f"[{story_label}][shot_{idx}]concat=n=2:v=1:a=0[{next_label}]")
            story_label = next_label

    next_in = n_shots

    dust_idx: int | None = None
    if dust_path is not None:
        dust_idx = next_in
        inputs.extend(["-stream_loop", "-1", "-i", str(dust_path)])
        next_in += 1

    grad_idx = next_in
    inputs.extend(["-i", str(grad_path)])
    next_in += 1

    # --- Layer 2 输入：独立黑胶 + 零漂移同步歌手视频 + 紧凑拍立得框 ---
    vinyl_idx: int | None = None
    singer_idx: int | None = None
    polaroid_idx: int | None = None

    if layer_spec is not None:
        if layer_spec.vinyl_png is not None:
            vinyl_idx = next_in
            # 必须加 -loop 1 才能随时间 t 持续平滑旋转
            inputs.extend(["-loop", "1", "-framerate", str(project.fps), "-i", str(layer_spec.vinyl_png)])
            next_in += 1

        if singer_file is not None:
            singer_idx = next_in
            # 严格零漂移音画同步：禁止 -stream_loop，按 clip_start 精确起播！
            clip_st = project.singer.clip_start
            if clip_st > 0.001:
                inputs.extend(["-ss", f"{clip_st:.3f}"])
            inputs.extend(["-t", f"{project.duration:.3f}", "-i", str(singer_file)])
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
    # 若音轨与歌手视频是同一个文件且设置了 clip_start，同步偏移音频确保零漂移
    if singer_file is not None and audio_file == singer_file and project.singer.clip_start > 0.001:
        inputs.extend(["-ss", f"{project.singer.clip_start:.3f}"])
    inputs.extend(["-i", str(audio_file)])
    next_in += 1

    # --- Layer 1 氛围增强：1/4 分辨率快速 Bloom（~10x 提速） + 循环暖金光尘 + 轻渐变 ---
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
    cur = "bg_grad"

    # --- Layer 2：组装独立歌手相框复合层 [singer_card] 并按分镜槽位动态投放 ---
    if layer_spec is not None and polaroid_idx is not None:
        # 2.1 在紧凑局部 RGBA 画布（如 576×558）内合成独立复合图层
        filters.append(
            f"color=c=black@0.0:s={layer_spec.layer_w}x{layer_spec.layer_h}"
            f":r={project.fps}:d={project.duration:.3f},format=rgba[sc_base]"
        )
        sc_cur = "sc_base"

        # 2.2 底层：缓慢旋转复古黑胶唱片（仅探出右侧边缘，不穿透前方拍立得）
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

        # 2.3 中层：1:1 同步人像实时动作视频（旋转对齐拍立得倾角，严格 PTS 零偏移）
        if singer_idx is not None:
            p = preset.polaroid
            pad_rot = 18
            sw, sh = p.inner_w + pad_rot, p.inner_h + pad_rot
            sx = int(round(layer_spec.rot_inner_cx - sw / 2.0))
            sy = int(round(layer_spec.rot_inner_cy - sh / 2.0))
            rot_rad = math.radians(style.polaroid_tilt_deg)
            filters.append(
                f"[{singer_idx}:v]"
                f"fps={project.fps},"
                f"scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                f"crop={sw}:{sh},setsar=1,"
                f"colorbalance=rm=0.015:gm=0.0:bm=-0.01,"
                f"format=rgba,"
                f"rotate={rot_rad:.6f}:c=none:ow={sw}:oh={sh},"
                f"setpts=PTS-STARTPTS[singer_rot]"
            )
            filters.append(
                f"[{sc_cur}][singer_rot]"
                f"overlay={sx}:{sy}:eof_action=repeat:shortest=0[sc_singer]"
            )
            sc_cur = "sc_singer"

        # 2.4 顶层：手绘拍立得纸框（带投影、纸胶带、手写歌名、进度条；空白占位或透明镂空）
        filters.append(f"[{sc_cur}][{polaroid_idx}:v]overlay=0:0:eof_action=repeat[singer_card]")

        # 2.5 将独立复合图层按分镜槽位投放至主画布（零缓冲阻塞 + 严格 PTS 同步 + 柔和淡入淡出）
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

            ops: list[str] = ["format=rgba"]
            if abs(slot.scale - 1.0) > 0.005:
                tw = max(16, int(round(layer_spec.layer_w * slot.scale)) & ~1)
                th = max(16, int(round(layer_spec.layer_h * slot.scale)) & ~1)
                ops.append(f"scale={tw}:{th}:flags=lanczos")
            if s0 > 0.01 and fade_d > 0.01:
                ops.append(f"fade=t=in:st={s0:.3f}:d={fade_d:.3f}:alpha=1")
            if s1 < project.duration - 0.01 and fade_d > 0.01:
                ops.append(f"fade=t=out:st={s1 - fade_d:.3f}:d={fade_d:.3f}:alpha=1")

            ready_lbl = f"sc_ready_{i}"
            filters.append(f"[{branch}]{','.join(ops)}[{ready_lbl}]")

            ox = int(round(slot.card_x - layer_spec.card_x0 * slot.scale))
            oy = int(round(slot.card_y - layer_spec.card_y0 * slot.scale))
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

    # --- Layer 3：顶部胶囊 + 全局暖杏色调 + gbrp 水彩纸纹 + 轻暗角 ---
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
        filters.append(f"[{cur}]vignette=angle=PI/5.6[vig]")
        cur = "vig"

    # --- Layer 4：烧录呼吸感真宋体 ASS 字幕 ---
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

    # 6. 执行编码（优先 RTX 4060 NVENC）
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
        f"编码器: [bold]{enc_name}[/bold], 歌手层: "
        f"[bold]{'空白占位' if singer_file is None else '已嵌入同步人像'}[/bold], "
        f"相框轨迹: [magenta]{slot_summary}[/magenta])..."
    )
    res = _run_ffmpeg(enc_args)
    if res.returncode != 0 and enc_name == "h264_nvenc":
        console.print("[yellow]NVENC 编码失败，自动切换为软件编码 libx264 重试...[/yellow]")
        res = _run_ffmpeg(["-c:v", "libx264", "-preset", "medium", "-crf", "18"])

    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg 渲染失败:\n{res.stderr}")

    return output_file
