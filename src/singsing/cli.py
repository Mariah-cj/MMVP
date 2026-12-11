"""Singsing 命令行入口（自拍 1:1 预处理、虚拟形象驱动、本地离线歌词对齐切镜与 4 层合成）。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Literal

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from singsing.audio import (
    align_lyrics_local,
    extract_master_audio,
    parse_lyrics_input,
    probe_media_duration,
    split_lyrics_into_shots,
)
from singsing.config import get_canvas_preset
from singsing.director import direct_project_storyboard
from singsing.engines import (
    AvatarDrivePreset,
    LivePortraitOptions,
    drive_avatar,
    generate_i2v_clips,
    generate_story_images,
    get_default_avatar_path,
)
from singsing.export import export_jianying_draft
from singsing.llm_policy import (
    DASHSCOPE_FREE_TEXT_MODELS,
    ZHIPU_FREE_IMAGE_MODELS,
    ZHIPU_FREE_TEXT_MODELS,
    ZHIPU_FREE_VIDEO_MODELS,
    is_strict_free_mode,
)
from singsing.prep.singer import prepare_singer_clip
from singsing.render.assets import create_level1_demo_assets
from singsing.render.compositor import render_project
from singsing.schemas import (
    CameraMotion,
    FramePosition,
    LyricLine,
    Project,
    Shot,
    SingerConfig,
    StyleConfig,
)

app = typer.Typer(
    name="singsing",
    help="Singsing · 日系治愈手绘翻唱 MV 创作工具",
    no_args_is_help=True,
)
console = Console()


@app.command("prep-singer")
def prep_singer_cmd(
    input_video: Path = typer.Argument(..., help="原始修音自拍唱歌视频路径"),
    out_dir: Path = typer.Option(Path("projects/singer_prep"), "--out", "-o", help="预处理输出目录"),
    start: float = typer.Option(0.0, "--start", "-s", help="截取起始秒数（例如副歌起点）"),
    duration: float | None = typer.Option(None, "--duration", "-t", help="截取时长（秒，留空则到片尾）"),
    size: int = typer.Option(512, "--size", help="输出 1:1 正方形边长（推荐 512 或 768，适配拍立得与视频模型）"),
    mode: Literal["stable", "track"] = typer.Option(
        "stable",
        "--mode",
        "-m",
        help="防抖模式：stable（三脚架中位数锁定，最适合唱歌）或 track（云台平滑跟随）",
    ),
    zoom: float = typer.Option(2.55, "--zoom", help="脸宽放大倍率（越大画面含肩部越多，默认 2.55）"),
) -> None:
    """将原始自拍唱歌视频人脸防抖居中裁为标准 1:1 胸像视频，并同步导出无损主音轨 WAV。"""
    res = prepare_singer_clip(
        input_video=input_video,
        out_dir=out_dir,
        start=start,
        duration=duration,
        size=size,
        mode=mode,
        zoom_factor=zoom,
    )
    console.print(f"[bold green]自拍 1:1 预处理完成！[/bold green]")
    console.print(f"  • 1:1 同步歌手视频: [underline]{res.video_path}[/underline] ({res.size}×{res.size}, {res.duration}s @ {res.fps}fps)")
    if res.audio_path:
        console.print(f"  • 零漂移主音轨 WAV: [underline]{res.audio_path}[/underline]")
    console.print(f"  • 裁剪效果对照图  : [underline]{res.preview_image_path}[/underline]")


@app.command("init-demo")
def init_demo(
    project_dir: Path = typer.Option(
        Path("projects/demo_l1"),
        "--dir",
        "-d",
        help="演示工程输出目录",
    ),
    aspect: Literal["9:16", "16:9", "3:4", "4:3"] = typer.Option(
        "9:16",
        "--aspect",
        "-a",
        help="画幅预设（9:16 / 16:9 / 3:4 / 4:3）",
    ),
    singer_video: Path | None = typer.Option(
        None,
        "--singer",
        help="可选：直接挂载一段已裁好的 1:1 歌手视频（留空则渲染空白占位拍立得）",
    ),
    audio_file: Path | None = typer.Option(
        None,
        "--audio",
        help="可选：直接挂载与歌手视频同步的音频 WAV/MP4（留空则使用默认 16 秒和弦）",
    ),
    dynamic_frame: bool = typer.Option(
        True,
        "--dynamic-frame/--static-frame",
        help="是否演示 4 幕分镜级动态相框换位（左下 → 右下 → 隐藏空镜 → 居中放大）",
    ),
) -> None:
    """创建《我记得》4 幕演示工程（支持空白占位或挂载真实 1:1 同步人像 + 动态相框换位）。"""
    proj_dir = project_dir.resolve()
    preset = get_canvas_preset(aspect)
    p = preset.polaroid

    console.print(f"[cyan]正在生成《我记得》4 幕演示工程到[/cyan] {proj_dir} ...")
    rel = create_level1_demo_assets(proj_dir, preset)

    media_dir = proj_dir / "assets" / "media"
    media_dir.mkdir(parents=True, exist_ok=True)

    singer_rel: str | None = None
    if singer_video is not None:
        src_v = singer_video.resolve()
        if not src_v.exists():
            raise typer.BadParameter(f"找不到歌手视频: {src_v}")
        dst_v = media_dir / src_v.name
        if src_v != dst_v:
            shutil.copy2(src_v, dst_v)
        singer_rel = dst_v.relative_to(proj_dir).as_posix()

    audio_rel = rel["audio"]
    if audio_file is not None:
        src_a = audio_file.resolve()
        if not src_a.exists():
            raise typer.BadParameter(f"找不到音频文件: {src_a}")
        dst_a = media_dir / src_a.name
        if src_a != dst_a:
            shutil.copy2(src_a, dst_a)
        audio_rel = dst_a.relative_to(proj_dir).as_posix()

    positions = (
        [
            FramePosition.BOTTOM_LEFT,
            FramePosition.BOTTOM_RIGHT,
            FramePosition.HIDDEN,
            FramePosition.CENTER_FOCUS,
        ]
        if dynamic_frame
        else [FramePosition.BOTTOM_LEFT] * 4
    )

    project = Project(
        title="我记得（Level 1 独立图层与动态相框底座）",
        artist="赵雷 / 翻唱视觉底座",
        story_concept="淡青水彩孤舟 → 暖杏夕阳炊烟屋檐 → 暖光大树拥抱剪影 → 暮蓝星河远灯，4 层独立解耦架构。",
        aspect_ratio=aspect,
        fps=30,
        duration=16.0,
        audio_path=audio_rel,
        singer=SingerConfig(
            source_video=singer_rel,
            driven_video=None,
            clip_start=0.0,
            polaroid_caption="♪ 我记得",
            top_capsule_text="♪ 我记得",
        ),
        style=StyleConfig(
            show_polaroid=True,
            show_vinyl=True,
            vinyl_spin_rpm=2.8,
            show_top_capsule=True,
            polaroid_tilt_deg=-2.2,
            frame_fade_sec=0.45,
            frame_float_px=4.0,
            ken_burns_zoom=0.04,
            crossfade_sec=0.85,
            paper_texture_opacity=0.13,
            warmth=0.045,
            bottom_gradient_alpha=96,
            bloom_opacity=0.16,
            bloom_sigma=18.0,
            dust_opacity=0.32,
            vignette=True,
            font_name="STSong",
            lyric_spacing=6,
            lyric_blur=1.2,
            lyric_fade_ms=480,
        ),
        lyrics=[
            LyricLine(index=0, start=0.4, end=3.7, text="我记得  船桨划过淡青色的海面"),
            LyricLine(index=1, start=4.3, end=7.7, text="夕阳落满屋檐  炊烟唤我回家"),
            LyricLine(index=2, start=8.3, end=11.7, text="时空是个圆圈  直行或是转弯"),
            LyricLine(index=3, start=12.3, end=15.6, text="我们最终都会相见  在星河另一端"),
        ],
        shots=[
            Shot(
                id="shot_01",
                start=0.0,
                end=4.0,
                lyric_text="我记得 船桨划过淡青色的海面",
                scene_description_zh="淡青蓝水彩云海与平静水面，中右一叶孤舟，上方大面积水彩留白",
                prompt_en="japanese healing watercolor illustration, vast pale cerulean sky upper half negative space, calm misty sea, tiny wooden lone boat on lower right, soft paper texture, studio ghibli mood",
                mood_color="#B8C8E8",
                camera_motion=CameraMotion.ZOOM_IN,
                frame_position=positions[0],
                image_path=rel["shot_01"],
            ),
            Shot(
                id="shot_02",
                start=4.0,
                end=8.0,
                lyric_text="夕阳落满屋檐 炊烟唤我回家",
                scene_description_zh="暖杏夕阳偏左照亮炊烟屋檐，相框优雅换位至右下安全区",
                prompt_en="japanese healing watercolor anime landscape, wide warm apricot golden sunset sky top half empty space, small town tiled roofs silhouette lower middle, gentle chimney smoke, nostalgic warm glow",
                mood_color="#F6CFA0",
                camera_motion=CameraMotion.PAN_RIGHT,
                frame_position=positions[1],
                image_path=rel["shot_02"],
            ),
            Shot(
                id="shot_03",
                start=8.0,
                end=12.0,
                lyric_text="时空是个圆圈 直行或是转弯",
                scene_description_zh="副歌情感高潮：暖光大树下拥抱背影剪影，相框柔和隐藏留给纯故事意境",
                prompt_en="japanese healing watercolor storybook, airy warm ivory sky top half, gentle painterly tree on right, mother and child silhouette holding hands beneath tree, floating golden leaves, low saturation",
                mood_color="#E8CEAA",
                camera_motion=CameraMotion.ZOOM_IN,
                frame_position=positions[2],
                image_path=rel["shot_03"],
            ),
            Shot(
                id="shot_04",
                start=12.0,
                end=16.0,
                lyric_text="我们最终都会相见 在星河另一端",
                scene_description_zh="深蓝暮色星河与粉白地平线微光，相框 1.18x 居中特写回归收尾",
                prompt_en="japanese healing watercolor anime night sky, vast indigo starry milky way upper half, soft violet twilight clouds, pink white horizon glow, single warm golden cottage light in distance",
                mood_color="#6E82B4",
                camera_motion=CameraMotion.ZOOM_OUT,
                frame_position=positions[3],
                image_path=rel["shot_04"],
            ),
        ],
    )

    pj_path = project.save(proj_dir / "project.json")
    console.print(f"[green]演示工程创建完成！[/green] 工程文件: [bold]{pj_path}[/bold]")
    console.print(
        f"[yellow]已锁定拍立得内视窗[/yellow] ({aspect}): "
        f"[bold]{p.inner_w} × {p.inner_h} px ({p.inner_aspect_ratio_str})[/bold]  |  "
        f"歌手视频: [cyan]{singer_rel or '空白磨砂占位'}[/cyan]"
    )
    console.print(f"下一步运行渲染：[bold cyan]uv run singsing render {project_dir}[/bold cyan]")


@app.command("inspect")
def inspect_project(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
) -> None:
    """以表格形式查看工程的分镜脚本、相框动态轨迹与内视窗规格。"""
    proj = Project.load(project_dir / "project.json")
    preset = get_canvas_preset(proj.aspect_ratio)
    p = preset.polaroid
    console.print(
        f"[bold]{proj.title}[/bold]  |  画幅: [cyan]{proj.aspect_ratio}[/cyan]  |  "
        f"总时长: [green]{proj.duration}s[/green]  |  分镜数: {len(proj.shots)}"
    )
    console.print(
        f"拍立得内视窗: [bold yellow]{p.inner_w}×{p.inner_h} ({p.inner_aspect_ratio_str})[/bold yellow]  |  "
        f"歌手源: [cyan]{proj.singer.driven_video or proj.singer.source_video or '空白占位'}[/cyan]  |  "
        f"黑胶转速: [magenta]{proj.style.vinyl_spin_rpm} RPM[/magenta]"
    )

    table = Table(title="分镜时间轴与独立相框轨迹（Shots）", show_lines=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("起止时间", style="green", no_wrap=True)
    table.add_column("故事运镜", style="magenta", no_wrap=True)
    table.add_column("相框槽位", style="yellow", no_wrap=True)
    table.add_column("对应歌词")

    for s in proj.shots:
        table.add_row(
            s.id,
            f"{s.start:.1f}s - {s.end:.1f}s",
            s.camera_motion.value,
            s.frame_position.value,
            s.lyric_text,
        )
    console.print(table)


@app.command("drive-avatar")
def drive_avatar_cmd(
    driving_video: Path = typer.Argument(..., help="由 prep-singer 产出的 1:1 真人唱歌驱动视频"),
    avatar_image: Path | None = typer.Option(
        None,
        "--avatar",
        "-a",
        help="虚拟歌手参考基准图（默认自动使用内置早期画风猪猪侠头像）",
    ),
    out_video: Path = typer.Option(Path("projects/avatar_driven.mp4"), "--out", "-o", help="输出同步虚拟人像 MP4 路径"),
    audio: Path | None = typer.Option(None, "--audio", help="可选：封装进成片的无损主音轨 WAV（默认复用驱动视频原声）"),
    side_by_side: Path | None = typer.Option(None, "--side-by-side", help="可选：额外导出真人 vs 虚拟形象左右分屏对比视频"),
    preset: AvatarDrivePreset = typer.Option(
        AvatarDrivePreset.CARTOON_HOOD,
        "--preset",
        "-p",
        help="驱动预设：cartoon_hood（带帽子/耳朵卡通，头帽全联动）/ anime_face（水彩二次元）/ human（写实）",
    ),
    size: int = typer.Option(512, "--size", help="输出 1:1 边长像素（默认 512）"),
    lip_amp: float = typer.Option(1.0, "--lip-amp", help="口型开合幅度倍率（0.3~2.0，默认 1.0）"),
    head_amp: float = typer.Option(1.0, "--head-amp", help="头动与帽饰摆动幅度倍率（0.0~2.0，默认 1.0）"),
    lip_boost: float | None = typer.Option(None, "--lip-boost", help="直接覆盖唇部开合增益倍率"),
    eye_scale: float | None = typer.Option(None, "--eye-scale", help="覆盖温和眨眼缩放倍率（卡通默认 0.45）"),
    coupled_rig: bool = typer.Option(True, "--coupled-rig/--no-rig", help="是否启用颈部支点头帽/双耳/双肩耦合摆动"),
    fl_root: Path | None = typer.Option(None, "--fl-root", help="自定义 FasterLivePortrait 目录"),
) -> None:
    """使用独立环境中的 FasterLivePortrait 将真人 1:1 唱歌表演迁移到内置早期猪猪侠形象上。"""
    opts = LivePortraitOptions.from_preset(preset, size=size).apply_motion_controls(
        lip_amplitude=lip_amp,
        head_motion_amplitude=head_amp,
    )
    if lip_boost is not None:
        opts.lip_boost = lip_boost
    if eye_scale is not None:
        opts.eye_retarget_scale = eye_scale
    if not coupled_rig:
        opts.enable_coupled_rig = False

    res = drive_avatar(
        avatar_image=avatar_image or get_default_avatar_path(),
        driving_video=driving_video,
        out_video=out_video,
        audio_path=audio,
        side_by_side=side_by_side,
        options=opts,
        fl_root=fl_root,
    )
    console.print(f"[bold green]虚拟形象驱动完成！[/bold green] ({res.frame_count} 帧, 耗时 {res.elapsed_sec}s, missed={res.missed_frames})")
    console.print(f"  • 同步 1:1 虚拟歌手视频: [underline]{res.video_path}[/underline]")
    if res.side_by_side_path:
        console.print(f"  • 左右分屏口型对比视频 : [underline]{res.side_by_side_path}[/underline]")


@app.command("align")
def align_cmd(
    media_input: Path = typer.Argument(..., help="原始唱歌视频或音频文件（MP4/WAV/MP3，成片将 100% 保留原音质）"),
    lyrics_file: Path = typer.Argument(..., help="准确歌词文件（推荐纯文本每行一句 .txt，亦自动兼容 .lrc）"),
    project_dir: Path = typer.Option(Path("projects/song_l2"), "--dir", "-d", help="输出工程目录（写入 project.json）"),
    title: str = typer.Option("我记得", "--title", help="歌曲标题（同步展示于拍立得底部与顶部胶囊）"),
    artist: str = typer.Option("", "--artist", help="翻唱/原唱署名"),
    start: float = typer.Option(0.0, "--start", "-s", help="截取起始秒数（默认 0）"),
    duration: float | None = typer.Option(None, "--duration", "-t", help="截取时长秒数（留空则到片尾）"),
    aspect: Literal["9:16", "16:9", "3:4", "4:3"] = typer.Option("9:16", "--aspect", "-a", help="画幅预设"),
    singer_video: Path | None = typer.Option(None, "--singer", help="可选：挂载同步 1:1 歌手视频（如 ggbond_1x1.mp4）"),
    model_size: str = typer.Option("small", "--model", "-m", help="本地 faster-whisper 模型（tiny/base/small/medium）"),
    device: Literal["auto", "cuda", "cpu"] = typer.Option("auto", "--device", help="离线推理设备（auto 优先 GPU）"),
    separate_vocals: bool = typer.Option(False, "--separate-vocals", help="若伴奏较重，尝试先剥离纯人声辅助对齐"),
    min_shot: float = typer.Option(3.2, "--min-shot", help="单镜最短时长（秒）"),
    target_shot: float = typer.Option(5.2, "--target-shot", help="单镜目标时长（秒）"),
    max_shot: float = typer.Option(8.2, "--max-shot", help="单镜最长时长（秒）"),
    dynamic_frame: bool = typer.Option(True, "--dynamic-frame/--static-frame", help="是否自动编排相框左右换位/隐藏/居中特写"),
) -> None:
    """Level 2 核心命令：本地离线强制对齐纯文本歌词 + 按乐句停顿自动切镜，一键生成可渲染的 project.json。"""
    proj_dir = project_dir.resolve()
    proj_dir.mkdir(parents=True, exist_ok=True)
    preset = get_canvas_preset(aspect)

    # 1. 提取无损主音轨 WAV（确保成片音质零损）
    media_dir = proj_dir / "assets" / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    master_wav = media_dir / "audio_master.wav"
    if media_input.resolve().suffix.lower() == ".wav" and start <= 0.001 and duration is None:
        if media_input.resolve() != master_wav:
            shutil.copy2(media_input.resolve(), master_wav)
        audio_dur = probe_media_duration(master_wav)
    else:
        _, audio_dur = extract_master_audio(media_input, master_wav, start=start, duration=duration)

    # 2. 解析纯文本歌词（或 LRC）并执行本地离线强制对齐
    clean_lines, lrc_timed = parse_lyrics_input(lyrics_path=lyrics_file, total_duration=audio_dur)
    if lrc_timed is not None:
        console.print(f"[green]检测到带时间戳的 LRC 歌词（共 {len(lrc_timed)} 句），直接载入时间轴。[/green]")
        aligned_lyrics = lrc_timed
        match_info = "LRC 原始时间轴"
    else:
        res = align_lyrics_local(
            master_wav,
            clean_lines,
            model_size=model_size,
            device=device,
            separate_vocals=separate_vocals,
        )
        aligned_lyrics = res.lyrics
        match_info = f"{res.backend}  |  字级锚点命中率: {res.matched_units}/{res.total_units} ({res.match_ratio * 100:.1f}%)"

    # 3. 按乐句换气与停顿点自动切镜，并循环挂载 4 幕水彩占位背景使其立即可渲染
    shots = split_lyrics_into_shots(
        aligned_lyrics,
        audio_dur,
        min_shot_sec=min_shot,
        target_shot_sec=target_shot,
        max_shot_sec=max_shot,
        dynamic_frame=dynamic_frame,
    )
    demo_rel = create_level1_demo_assets(proj_dir, preset)
    fallback_imgs = [demo_rel["shot_01"], demo_rel["shot_02"], demo_rel["shot_03"], demo_rel["shot_04"]]
    for idx, shot in enumerate(shots):
        shot.image_path = fallback_imgs[idx % len(fallback_imgs)]

    # 4. 可选挂载 1:1 同步歌手视频
    singer_rel: str | None = None
    if singer_video is not None:
        src_v = singer_video.resolve()
        if not src_v.exists():
            raise typer.BadParameter(f"找不到歌手视频: {src_v}")
        dst_v = media_dir / src_v.name
        if src_v != dst_v:
            shutil.copy2(src_v, dst_v)
        singer_rel = dst_v.relative_to(proj_dir).as_posix()

    # 5. 保存/更新 project.json
    pj_file = proj_dir / "project.json"
    if pj_file.exists():
        project = Project.load(pj_file)
        project.title = title or project.title
        if artist:
            project.artist = artist
        project.aspect_ratio = aspect
        project.duration = audio_dur
        project.audio_path = master_wav.relative_to(proj_dir).as_posix()
        project.lyrics = aligned_lyrics
        project.shots = shots
        if singer_rel is not None:
            project.singer.source_video = singer_rel
            project.singer.driven_video = None
        project.singer.polaroid_caption = f"♪ {title}"
        project.singer.top_capsule_text = f"♪ {title}"
    else:
        project = Project(
            title=title,
            artist=artist,
            aspect_ratio=aspect,
            fps=30,
            duration=audio_dur,
            audio_path=master_wav.relative_to(proj_dir).as_posix(),
            singer=SingerConfig(
                source_video=singer_rel,
                polaroid_caption=f"♪ {title}",
                top_capsule_text=f"♪ {title}",
            ),
            style=StyleConfig(),
            lyrics=aligned_lyrics,
            shots=shots,
        )
    project.save(pj_file)

    # 6. 输出对齐质检表与自动切镜表
    console.print(f"\n[bold green]Level 2 歌词对齐与自动切镜完成！[/bold green] ({match_info})")
    ltable = Table(title="逐句歌词强制对齐时间轴（Lyrics）", show_lines=False)
    ltable.add_column("#", style="cyan", no_wrap=True)
    ltable.add_column("起止时间", style="green", no_wrap=True)
    ltable.add_column("时长", style="magenta", no_wrap=True)
    ltable.add_column("歌词正文（零错别字原稿）")
    for ln in aligned_lyrics:
        ltable.add_row(str(ln.index + 1), f"{ln.start:6.2f}s - {ln.end:6.2f}s", f"{ln.end - ln.start:.2f}s", ln.text)
    console.print(ltable)

    stable = Table(title="自动乐句切镜与相框槽位轨迹（Shots）", show_lines=True)
    stable.add_column("ID", style="cyan", no_wrap=True)
    stable.add_column("起止时间", style="green", no_wrap=True)
    stable.add_column("运镜", style="magenta", no_wrap=True)
    stable.add_column("相框槽位", style="yellow", no_wrap=True)
    stable.add_column("覆盖歌词")
    for s in shots:
        stable.add_row(s.id, f"{s.start:.2f}s - {s.end:.2f}s", s.camera_motion.value, s.frame_position.value, s.lyric_text)
    console.print(stable)
    console.print(f"工程已写入: [bold]{pj_file}[/bold]")
    console.print(f"下一步直接预览渲染: [bold cyan]uv run singsing render {project_dir}[/bold cyan]")


@app.command("free-models")
def free_models_cmd() -> None:
    """查看严格免费模型白名单与已激活的低成本 API Key 策略（防止 Demo 测试意外扣费）。"""
    load_dotenv(override=False)
    strict = is_strict_free_mode()
    z_key = os.environ.get("ZHIPU_API_KEY", "").strip()
    d_key = os.environ.get("DASHSCOPE_API_KEY", "").strip()

    def _mask(k: str) -> str:
        return f"{k[:6]}...{k[-4:]}" if len(k) > 12 else ("已配置" if k else "未配置")

    console.print(
        f"严格免费守卫: [bold {'green' if strict else 'red'}]{'开启 (STRICT)' if strict else '关闭'}[/]  |  "
        f"智谱 Key: [cyan]{_mask(z_key)}[/cyan]  |  百炼 Key: [cyan]{_mask(d_key)}[/cyan]"
    )
    table = Table(title="Singsing Demo 严格允许调用的免费/低风险模型白名单", show_lines=True)
    table.add_column("平台", style="cyan", no_wrap=True)
    table.add_column("模态", style="magenta", no_wrap=True)
    table.add_column("允许 Model ID", style="green")
    table.add_column("官方免费政策与风控说明")
    table.add_row(
        "智谱 BigModel",
        "文本导演",
        ", ".join(ZHIPU_FREE_TEXT_MODELS),
        "官网定价永久 0 元免费（严禁调用 FlashX / GLM-5.3 / GLM-5.4 等收费版）",
    )
    table.add_row(
        "智谱 BigModel",
        "故事生图",
        ", ".join(ZHIPU_FREE_IMAGE_MODELS),
        "官网定价 0 元免费（严禁调用 cogview-4 / glm-image 等按次收费版）",
    )
    table.add_row(
        "智谱 BigModel",
        "动态短片",
        ", ".join(ZHIPU_FREE_VIDEO_MODELS),
        "官网定价 0 元免费（严禁调用 cogvideox-3 / cogvideox-2 等按次收费版）",
    )
    table.add_row(
        "阿里云百炼 QWfree",
        "文本导演",
        ", ".join(DASHSCOPE_FREE_TEXT_MODELS),
        "仅限北京站有效免费额度低价/用完不可调模型；已下架或高价旗舰均已代码拦截",
    )
    table.add_row(
        "阿里云百炼 QWfree",
        "生图/视频",
        "已严格禁用",
        "百炼图像/视频免费额度有限且超额付费；Demo 请走 --backend local 或智谱免费队列",
    )
    console.print(table)


@app.command("direct")
def direct_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
    concept: str | None = typer.Option(None, "--concept", "-c", help="创作者想表达的全片故事构思与情绪线索"),
    character_card: str | None = typer.Option(None, "--character-card", help="全局固定角色外观卡（自动注入每镜提升连续性）"),
    offline: bool = typer.Option(False, "--offline", help="强制使用内置日系水彩离线导演（不请求云端 LLM）"),
    provider: str | None = typer.Option(None, "--provider", help="指定提供商：zhipu / dashscope / auto"),
    model: str | None = typer.Option(None, "--model", help="指定白名单内免费模型（如 glm-4.7-flash / glm-4-flash-250414 / qwen3.8-flash）"),
    overwrite_locked: bool = typer.Option(False, "--overwrite-locked", help="是否覆盖已锁定 (locked=True) 的分镜提示词"),
) -> None:
    """AI 导演：生成统一的日系水彩画面描述、注入全局角色外观卡与避框英文 Prompt。"""
    res = direct_project_storyboard(
        project_dir=project_dir,
        concept=concept,
        character_card=character_card,
        offline=offline,
        overwrite_locked=overwrite_locked,
        provider=provider,
        model=model,
    )
    proj = Project.load(res.project_path)
    console.print(
        f"[bold green]AI 导演分镜脚本完成！[/bold green] "
        f"(后端: [cyan]{res.backend}[/cyan], 更新: {res.updated_shots} 镜, 跳过锁定: {res.skipped_locked} 镜)"
    )
    table = Table(title=f"导演故事分镜表 · {proj.title}", show_lines=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("槽位", style="yellow", no_wrap=True)
    table.add_column("情绪色", style="magenta", no_wrap=True)
    table.add_column("中文画面构想")
    table.add_column("英文生图 Prompt（节选）")
    for s in proj.shots:
        table.add_row(
            s.id,
            s.frame_position.value,
            s.mood_color,
            s.scene_description_zh,
            (s.prompt_en[:72] + "...") if len(s.prompt_en) > 75 else s.prompt_en,
        )
    console.print(table)


@app.command("gen-story")
def gen_story_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含已运行 direct 的 project.json）"),
    backend: Literal["auto", "comfyui", "zhipu", "openai", "local"] = typer.Option(
        "auto",
        "--backend",
        "-b",
        help="生图后端：auto（依次尝试 ComfyUI → 本地 RTX GPU → 智谱免费 CogView-3-Flash）",
    ),
    shot: list[str] | None = typer.Option(None, "--shot", help="单镜重抽指定 ID（可多次传参，如 --shot shot_03）"),
    force: bool = typer.Option(False, "--force", help="强制重绘未锁定的已存在分镜图（已锁定镜头受硬保护）"),
    ref_image: Path | None = typer.Option(None, "--ref-image", help="主角外观参考图路径（本机 IP-Adapter 注入）"),
    ref_strength: float | None = typer.Option(None, "--ref-strength", help="主角外观参考强度（0.0~1.0）"),
    workflow: Path | None = typer.Option(None, "--workflow", help="自定义 ComfyUI API Workflow JSON 路径"),
    comfyui_url: str | None = typer.Option(None, "--comfyui-url", help="覆盖 ComfyUI 地址（默认 http://127.0.0.1:8188）"),
    local_model: str | None = typer.Option(None, "--local-model", help="本地 GPU Diffusers 模型 ID（默认 segmind/SSD-1B）"),
    steps: int = typer.Option(26, "--steps", help="本地 GPU Diffusers 采样步数（默认 26）"),
) -> None:
    """故事原画生成：按 project.json 批量或单镜生成水彩分镜图（严格保护已锁定分镜）。"""
    res = generate_story_images(
        project_dir=project_dir,
        backend=backend,
        shot_ids=shot,
        force=force,
        workflow_path=workflow,
        comfyui_url=comfyui_url,
        local_model=local_model,
        steps=steps,
        ref_image=ref_image,
        ref_strength=ref_strength,
    )
    console.print(
        f"[bold green]分镜原画生成完成！[/bold green] "
        f"(后端: {res.backend}, 新生成: {len(res.generated)} 张, 跳过: {len(res.skipped)} 张)"
    )


@app.command("gen-i2v")
def gen_i2v_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
    shot: list[str] | None = typer.Option(None, "--shot", help="指定分镜 ID（仅对已勾选 i2v_clip 的镜头有效）"),
    force: bool = typer.Option(False, "--force", help="重新生成未锁定的动态短片"),
    video_model: str | None = typer.Option(None, "--model", help="免费白名单视频模型（默认 cogvideox-flash）"),
) -> None:
    """按需动态短片生成：仅处理已勾选 `i2v_clip` 的镜头，失败自动回退静态原画。"""
    res = generate_i2v_clips(project_dir=project_dir, shot_ids=shot, video_model=video_model, force=force)
    console.print(
        f"[bold green]按需动态短片处理完成！[/bold green] "
        f"(后端: {res.backend}, 生成: {len(res.generated)}, 跳过: {len(res.skipped)}, 静态回退: {len(res.fallback_static)})"
    )


@app.command("studio")
def studio_cmd(
    project_dir: Path = typer.Argument(..., help="示例工程目录（作为工作台样例源，工作台默认以全新空白状态启动）"),
    port: int = typer.Option(8765, "--port", "-p", help="本地翻唱视频工作台端口（仅监听 127.0.0.1）"),
) -> None:
    """启动本地翻唱视频工作台（默认空白启动，支持一键切换填充默认样例）。"""
    from singsing.studio import run_studio

    console.print(f"[bold green]正在启动翻唱视频工作台[/bold green] -> [underline]http://127.0.0.1:{port}[/underline]")
    run_studio(project_dir, host="127.0.0.1", port=port, start_blank=True)


@app.command("export-jianying")
def export_jianying_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
    out_dir: Path | None = typer.Option(None, "--out", "-o", help="导出剪映草稿目录（默认 <project>/output/jianying_draft）"),
    name: str | None = typer.Option(None, "--name", help="剪映草稿名称"),
    composite_frame: bool = typer.Option(
        True,
        "--composite-frame/--no-composite-frame",
        help="是否将拍立得边框与旋转黑胶与歌手合并为透明 .mov 单轨（便于整体拖拽）",
    ),
) -> None:
    """Level 5 剪映草稿导出：生成含故事轨、透明合并歌手相框轨、无损音频轨与同步歌词轨的多轨工程。"""
    res = export_jianying_draft(
        project_dir=project_dir,
        out_draft_dir=out_dir,
        draft_name=name,
        composite_frame=composite_frame,
    )
    console.print(f"[bold green]剪映专业版草稿导出完成！[/bold green]")
    console.print(f"  • 草稿目录    : [underline]{res.draft_dir}[/underline]")
    console.print(
        f"  • 轨道摘要    : 故事分镜 {res.video_segments} 段 | 歌词字幕 {res.lyric_segments} 句 | "
        f"歌手画中画轨 {'已挂载' if res.has_singer_track else '无'}"
    )
    if res.composite_singer_path:
        console.print(f"  • 合并透明相框: [underline]{res.composite_singer_path}[/underline]")


@app.command("build")
def build_cmd(
    input_video: Path = typer.Argument(..., help="原始修音自拍唱歌视频（MP4）"),
    lyrics_file: Path = typer.Argument(..., help="准确纯文本歌词（每行一句 .txt，亦兼容 .lrc）"),
    project_dir: Path = typer.Option(Path("projects/song_mvp"), "--dir", "-d", help="输出完整工程目录"),
    title: str = typer.Option("我记得", "--title", help="歌曲标题"),
    artist: str = typer.Option("", "--artist", help="翻唱/原唱署名"),
    start: float = typer.Option(0.0, "--start", "-s", help="截取起始秒数"),
    duration: float | None = typer.Option(None, "--duration", "-t", help="截取时长（秒，推荐 30~60s）"),
    avatar: Path | None = typer.Option(None, "--avatar", help="可选：自定义虚拟形象图（默认使用内置早期猪猪侠头像）"),
    use_default_avatar: bool = typer.Option(True, "--default-avatar/--no-avatar", help="未指定 --avatar 时是否默认驱动内置猪猪侠"),
    avatar_preset: AvatarDrivePreset = typer.Option(AvatarDrivePreset.CARTOON_HOOD, "--avatar-preset", help="虚拟形象驱动预设"),
    lip_amp: float = typer.Option(1.0, "--lip-amp", help="口型开合幅度倍率（0.3~2.0）"),
    head_amp: float = typer.Option(1.0, "--head-amp", help="头动与帽饰摆动幅度倍率（0.0~2.0）"),
    model_size: str = typer.Option("small", "--model", "-m", help="本地 faster-whisper 对齐模型"),
    aspect: Literal["9:16", "16:9", "3:4", "4:3"] = typer.Option("9:16", "--aspect", "-a", help="画幅预设"),
    character_card: str | None = typer.Option(None, "--character-card", help="全局固定角色外观卡（中文描述）"),
    offline_director: bool = typer.Option(False, "--offline-director", help="强制使用离线水彩导演"),
    story_backend: Literal["auto", "local", "zhipu", "comfyui", "none"] = typer.Option(
        "auto",
        "--story-backend",
        help="故事原画生图后端（auto 优先 ComfyUI / 本机 RTX GPU / 智谱 CogView-3-Flash；none 保留内置演示底图）",
    ),
    export_jy: bool = typer.Option(True, "--export-jianying/--no-jianying", help="是否同步导出剪映专业版草稿"),
) -> None:
    """一键全流程构建 MVP MV：自拍 1:1 稳像 → 可选虚拟形象驱动 → 离线歌词对齐切镜 → AI 导演 → 故事原画 → 渲染成片 + 剪映草稿。"""
    proj_dir = project_dir.resolve()
    prep_dir = proj_dir / "prep"

    console.rule("[bold cyan]Step 1/5 · 自拍 1:1 稳像预处理与无损音轨提取[/bold cyan]")
    prep_res = prepare_singer_clip(
        input_video=input_video,
        out_dir=prep_dir,
        start=start,
        duration=duration,
        size=512,
        mode="stable",
    )
    singer_for_mv = prep_res.video_path
    master_wav = prep_res.audio_path or prep_res.video_path

    effective_avatar = avatar if avatar is not None else (get_default_avatar_path() if use_default_avatar else None)
    if effective_avatar is not None and effective_avatar.exists():
        console.rule("[bold cyan]Step 2/5 · 虚拟歌手同步表演驱动 (FasterLivePortrait)[/bold cyan]")
        opts = LivePortraitOptions.from_preset(avatar_preset, size=512).apply_motion_controls(
            lip_amplitude=lip_amp,
            head_motion_amplitude=head_amp,
        )
        drv_res = drive_avatar(
            avatar_image=effective_avatar,
            driving_video=prep_res.video_path,
            out_video=prep_dir / "avatar_1x1.mp4",
            audio_path=master_wav,
            side_by_side=prep_dir / "sidebyside.mp4",
            options=opts,
        )
        singer_for_mv = drv_res.video_path
    else:
        console.print("[dim]Step 2/5 · 未启用虚拟形象，直接使用 1:1 稳像自拍视频嵌入拍立得相框。[/dim]")

    console.rule("[bold cyan]Step 3/5 · Level 2 本地离线歌词强制对齐与乐句自动切镜[/bold cyan]")
    align_cmd(
        media_input=master_wav,
        lyrics_file=lyrics_file,
        project_dir=proj_dir,
        title=title,
        artist=artist,
        start=0.0,
        duration=None,
        aspect=aspect,
        singer_video=singer_for_mv,
        model_size=model_size,
        device="auto",
        separate_vocals=False,
        min_shot=3.2,
        target_shot=5.2,
        max_shot=8.2,
        dynamic_frame=True,
    )

    console.rule("[bold cyan]Step 4/6 · AI 导演生成水彩分镜 Prompt（含全局角色卡）[/bold cyan]")
    direct_project_storyboard(project_dir=proj_dir, character_card=character_card, offline=offline_director)

    if story_backend != "none":
        console.rule(f"[bold cyan]Step 5/6 · Level 3 生成日系水彩故事原画 ({story_backend})[/bold cyan]")
        generate_story_images(project_dir=proj_dir, backend=story_backend, force=True)

    console.rule("[bold cyan]Step 6/6 · 4 层合成渲染成品 MP4 + 剪映草稿[/bold cyan]")
    out_mp4 = render_project(project_dir=proj_dir, use_hw_accel=True)
    console.print(f"[bold green]全流程构建完成！[/bold green] 成品 MV: [underline]{out_mp4}[/underline]")
    if export_jy:
        jy = export_jianying_draft(project_dir=proj_dir)
        console.print(f"同步导出剪映草稿: [underline]{jy.draft_dir}[/underline]")


@app.command("render")
def render_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
    out: Path | None = typer.Option(None, "--out", "-o", help="自定义输出 MP4 路径"),
    cpu: bool = typer.Option(False, "--cpu", help="强制使用 CPU libx264 编码（默认优先 RTX 4060 NVENC）"),
) -> None:
    """根据 project.json 合成输出成品 MP4 视频。"""
    resolved_out = out.resolve() if out is not None else None
    output_file = render_project(project_dir=project_dir, out_path=resolved_out, use_hw_accel=not cpu)
    console.print(f"[bold green]渲染完成！[/bold green] 成片路径: [underline]{output_file}[/underline]")


agent_app = typer.Typer(help="翻唱 MV 自主导演 Agent 调度命令（断点续跑与温和降级）")
app.add_typer(agent_app, name="agent")


@agent_app.command("run")
def agent_run_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
    intent: str = typer.Option("", "--intent", "-i", help="创作想法与风格要求"),
    resume: bool = typer.Option(True, "--resume/--no-resume", help="是否开启事件账本断点续跑"),
    offline: bool = typer.Option(False, "--offline", help="强制纯离线降级模式（不访问外部大模型）"),
    export_jianying: bool = typer.Option(True, "--export-jianying/--no-jianying", help="是否同步导出剪映草稿"),
    max_retries: int = typer.Option(2, "--max-retries", help="单步物理量 Critic 失败最大自动重试次数"),
) -> None:
    """运行自主导演 Agent：感知分析 → 编剧 → 生图与质检 → 合成与导出（失败温和降级不中断）。"""
    from singsing.agent import AgentOrchestrator

    orch = AgentOrchestrator(project_dir)
    summary = orch.run_autonomous(
        user_intent=intent,
        resume=resume,
        offline=offline,
        export_jianying=export_jianying,
        max_retries=max_retries,
    )
    table = Table(title="Singsing Agent 执行摘要")
    table.add_column("项目", style="cyan")
    table.add_column("内容", style="white")
    table.add_row("运行 ID", summary.run_id)
    table.add_row("执行步骤", ", ".join(summary.executed_steps) or "无")
    table.add_row("断点跳过", ", ".join(summary.skipped_steps) or "无")
    table.add_row(
        "降级记录",
        "；".join(f"{d['step']}: {d['reason']}" for d in summary.degraded_steps) or "无（全量直出）",
    )
    table.add_row(
        "模型调用与估算消耗",
        f"{summary.cost_summary.get('total_calls', 0)} 次 / "
        f"{summary.cost_summary.get('total_tokens', 0)} tokens / "
        f"${summary.cost_summary.get('total_cost_usd', 0.0):.4f}",
    )
    table.add_row("成片路径", summary.output_video or "未生成")
    table.add_row("剪映草稿", summary.draft_dir or "未导出")
    console.print(table)


if __name__ == "__main__":
    app()
