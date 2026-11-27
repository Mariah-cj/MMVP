"""Singsing 命令行入口（Level 1 底座封顶版：自拍人脸裁 1:1、动态相框工程初始化、检阅与快速合成）。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

import typer
from rich.console import Console
from rich.table import Table

from singsing.config import get_canvas_preset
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
    aspect: Literal["9:16", "16:9"] = typer.Option(
        "9:16",
        "--aspect",
        "-a",
        help="画幅预设（9:16 竖屏 / 16:9 横屏）",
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


@app.command("render")
def render_cmd(
    project_dir: Path = typer.Argument(..., help="工程目录（包含 project.json）"),
    out: Path | None = typer.Option(None, "--out", "-o", help="自定义输出 MP4 路径"),
    cpu: bool = typer.Option(False, "--cpu", help="强制使用 CPU libx264 编码（默认优先 RTX 4060 NVENC）"),
) -> None:
    """根据 project.json 合成输出成品 MP4 视频。"""
    output_file = render_project(project_dir=project_dir, out_path=out, use_hw_accel=not cpu)
    console.print(f"[bold green]渲染完成！[/bold green] 成片路径: [underline]{output_file}[/underline]")


if __name__ == "__main__":
    app()
