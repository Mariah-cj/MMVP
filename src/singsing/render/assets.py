"""程序化日系治愈手绘纹理、独立拍立得/黑胶复合层素材、光尘粒子与《我记得》演示分镜生成器。

升级要点（v1.2 独立复合图层架构）：
1. 拍立得与黑胶不再硬画在 1080×1920 静态全屏 PNG 上，而是输出紧凑局部 RGBA 图层素材
   （`polaroid_card.png` + 独立 `vinyl_disc.png`），供 FFmpeg 组装为可动态换位、缩放、
   淡入淡出且黑胶缓慢旋转的独立复合图层 `[singer_card]`；
2. 无歌手视频时内视窗渲染高不透明度暖米磨砂留白占位（彻底不透底）；有歌手视频时精准镂空；
3. 保留 4 幕《我记得》意境水彩演示分镜与 10 秒无缝循环暖金光尘粒子视频。
"""

from __future__ import annotations

import math
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from singsing.config import CanvasPreset, FONTS_DIR, TEXTURES_DIR


@dataclass(frozen=True)
class PolaroidLayerSpec:
    """独立歌手相框复合图层（局部 RGBA 画布）的精确几何参数。"""

    layer_w: int  # 局部复合图层宽度（偶数）
    layer_h: int  # 局部复合图层高度（偶数）
    card_x0: int  # 未旋转拍立得卡片左上角在局部图层中的 X
    card_y0: int  # 未旋转拍立得卡片左上角在局部图层中的 Y
    rot_inner_cx: float  # 旋转 tilt_deg 后内视窗中心在局部图层中的精确 X
    rot_inner_cy: float  # 旋转 tilt_deg 后内视窗中心在局部图层中的精确 Y
    vinyl_x: int  # 独立黑胶唱片在局部图层中的左上角 X
    vinyl_y: int  # 独立黑胶唱片在局部图层中的左上角 Y
    vinyl_size: int  # 黑胶正方形边长
    card_png: Path  # 旋转后的拍立得相纸框 PNG（空白占位态或镂空态）
    vinyl_png: Path | None  # 独立复古黑胶唱片 PNG（供 FFmpeg 匀速缓慢旋转）


def _load_cjk_font(size: int, prefer_serif: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """按优先级加载项目内或 Windows 本机的静态日系治愈中文字体。"""
    if prefer_serif:
        candidates = [
            FONTS_DIR / "STSONG.TTF",
            Path(r"C:\Windows\Fonts\STSONG.TTF"),
            FONTS_DIR / "STKAITI.TTF",
            Path(r"C:\Windows\Fonts\STKAITI.TTF"),
            Path(r"C:\Windows\Fonts\msyh.ttc"),
        ]
    else:
        candidates = [
            FONTS_DIR / "STKAITI.TTF",
            Path(r"C:\Windows\Fonts\STKAITI.TTF"),
            Path(r"C:\Windows\Fonts\simkai.ttf"),
            FONTS_DIR / "STSONG.TTF",
            Path(r"C:\Windows\Fonts\STSONG.TTF"),
            Path(r"C:\Windows\Fonts\msyh.ttc"),
        ]
    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def generate_watercolor_paper(
    width: int,
    height: int,
    out_path: Path,
    seed: int = 42,
) -> Path:
    """生成通透暖象牙水彩纸纹 PNG（用于 gbrp 空间正片叠底，统一画面手绘纸感）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)

    fine = rng.normal(0.0, 1.0, size=(height // 2, width // 2)).astype(np.float32)
    coarse = rng.normal(0.0, 1.0, size=(height // 16, width // 16)).astype(np.float32)

    fine_img = Image.fromarray(np.clip(fine * 22 + 128, 0, 255).astype(np.uint8)).resize(
        (width, height), Image.Resampling.BILINEAR
    )
    coarse_img = (
        Image.fromarray(np.clip(coarse * 36 + 128, 0, 255).astype(np.uint8))
        .resize((width, height), Image.Resampling.BICUBIC)
        .filter(ImageFilter.GaussianBlur(radius=12))
    )

    grain = (np.asarray(fine_img, dtype=np.float32) - 128.0) * 0.55 + (
        np.asarray(coarse_img, dtype=np.float32) - 128.0
    ) * 0.45

    r = np.clip(252.0 + grain * 0.55, 218, 255)
    g = np.clip(248.0 + grain * 0.55, 214, 255)
    b = np.clip(242.0 + grain * 0.55, 208, 255)

    rgb = np.stack([r, g, b], axis=-1).astype(np.uint8)
    Image.fromarray(rgb, mode="RGB").save(out_path)
    return out_path


def generate_bottom_gradient(
    width: int,
    height: int,
    out_path: Path,
    max_alpha: int = 96,
) -> Path:
    """生成轻通透暖深棕底部渐变（峰值 alpha=95~100，托住歌词不压暗夜空）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)
    t = np.clip((y - 0.64) / 0.36, 0.0, 1.0)
    alpha = (t**1.85 * float(max_alpha)).astype(np.uint8)

    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[:, :, 0] = 34
    rgba[:, :, 1] = 24
    rgba[:, :, 2] = 19
    rgba[:, :, 3] = alpha[:, None]

    Image.fromarray(rgba, mode="RGBA").save(out_path)
    return out_path


def _draw_vinyl_disc(radius: int) -> Image.Image:
    """绘制高质感复古黑胶唱片（带同心沟槽、斜向反光、暖杏中标与轻微旋转纹理细节）。"""
    size = (radius * 2 + 12) & ~1
    cx = cy = size / 2.0
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    dx = xx - cx
    dy = yy - cy
    dist = np.sqrt(dx * dx + dy * dy)
    angle = np.arctan2(dy, dx)

    rgba = np.zeros((size, size, 4), dtype=np.float32)
    in_disc = dist <= radius

    # 细腻同心唱片沟槽 + 两条不对称高光带（旋转时能明显看出优雅缓慢转动感）
    grooves = 0.5 + 0.5 * np.sin(dist * 1.45)
    sheen = (
        np.exp(-((np.sin(angle - 0.65)) ** 2) / 0.05)
        * np.clip((dist - radius * 0.35) / (radius * 0.65), 0.0, 1.0)
        * 36.0
    )
    # 细微不对称光点标记，便于旋转时肉眼感知唱片生命力
    mark = (
        np.exp(-(((angle - 0.2) ** 2) / 0.02))
        * np.exp(-(((dist - radius * 0.72) ** 2) / 18.0))
        * 26.0
    )

    base = 24.0 + grooves * 9.0 + sheen + mark
    rim = np.exp(-(((dist - (radius - 2.0)) / 1.8) ** 2)) * 28.0
    rgba[:, :, 0] = np.clip(base + rim + 4.0, 0, 255)
    rgba[:, :, 1] = np.clip(base + rim + 1.0, 0, 255)
    rgba[:, :, 2] = np.clip(base + rim, 0, 255)

    # 暖杏色复古唱片中标（半径 34%）
    in_label = dist <= radius * 0.34
    rgba[in_label, 0] = 224.0
    rgba[in_label, 1] = 186.0
    rgba[in_label, 2] = 148.0

    in_ring = (dist >= radius * 0.31) & (dist <= radius * 0.34)
    rgba[in_ring, 0] = 196.0
    rgba[in_ring, 1] = 152.0
    rgba[in_ring, 2] = 114.0

    in_hole = dist <= radius * 0.06
    rgba[in_hole, :3] = 22.0

    edge_alpha = np.clip((radius - dist + 0.8) / 1.6, 0.0, 1.0) * 250.0
    rgba[:, :, 3] = np.where(in_disc | (edge_alpha > 0), edge_alpha, 0.0)
    return Image.fromarray(rgba.astype(np.uint8), mode="RGBA")


def _draw_torn_washi_tape(width: int, height: int, seed: int = 11) -> Image.Image:
    """绘制带撕纸锯齿边缘的半透明日系手账和纸胶带。"""
    pad = 14
    img = Image.new("RGBA", (width + 2 * pad, height + 2 * pad), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    rng = np.random.default_rng(seed)

    pts: list[tuple[float, float]] = [(pad, pad), (pad + width, pad)]
    steps = 7
    for i in range(1, steps):
        pts.append((pad + width + float(rng.uniform(-4.5, 3.0)), pad + height * (i / steps)))
    pts.extend([(pad + width, pad + height), (pad, pad + height)])
    for i in range(steps - 1, 0, -1):
        pts.append((pad + float(rng.uniform(-3.0, 4.5)), pad + height * (i / steps)))

    draw.polygon(pts, fill=(236, 198, 150, 184), outline=(214, 174, 128, 118))
    for x in range(pad + 6, pad + width - 6, 14):
        draw.line([(x, pad + 2), (x + 8, pad + height - 2)], fill=(255, 245, 228, 42), width=1)

    return img.rotate(-3.2, resample=Image.Resampling.BICUBIC, expand=True)


def generate_polaroid_layer_assets(
    preset: CanvasPreset,
    caption: str,
    cache_dir: Path,
    *,
    blank_placeholder: bool = True,
    show_vinyl: bool = True,
    tilt_deg: float = -2.2,
    progress_ratio: float = 0.38,
) -> PolaroidLayerSpec:
    """生成独立歌手相框复合图层所需的紧凑局部 RGBA 素材（拍立得相纸框 + 独立可旋转黑胶）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    p = preset.polaroid

    # 紧凑局部画布尺寸（偶数）：四周与右侧按黑胶半径动态留足投影、胶带、微倾角与右探黑胶空间
    vinyl_r_est = int(p.inner_h * 0.48)
    pad_l, pad_r, pad_t, pad_b = 76, max(164, vinyl_r_est + 44), 76, 76
    layer_w = (p.card_w + pad_l + pad_r + 1) & ~1
    layer_h = (p.card_h + pad_t + pad_b + 1) & ~1
    card_x0 = pad_l
    card_y0 = pad_t
    card_cx = card_x0 + p.card_w / 2.0
    card_cy = card_y0 + p.card_h / 2.0

    # 1. 拍立得局部透明画布：阴影 + 暖米纸纹卡片 + 空白占位/镂空窗 + 底部手写歌名 + 2px 进度线 + 撕纸胶带
    local = Image.new("RGBA", (layer_w, layer_h), (0, 0, 0, 0))

    # 1.1 柔和投影
    shadow_layer = Image.new("RGBA", (layer_w, layer_h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow_layer, "RGBA")
    s_off = p.shadow_offset
    sdraw.rounded_rectangle(
        [
            card_x0 + s_off // 2,
            card_y0 + s_off,
            card_x0 + p.card_w + s_off // 2,
            card_y0 + p.card_h + s_off,
        ],
        radius=12,
        fill=(34, 22, 16, 130),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=16))
    local = Image.alpha_composite(local, shadow_layer)

    # 1.2 暖米色手绘纸纹卡片
    rng = np.random.default_rng(2026)
    paper_noise = rng.normal(0.0, 3.2, size=(p.card_h, p.card_w, 1))
    base_rgb = np.zeros((p.card_h, p.card_w, 3), dtype=np.float32)
    base_rgb[:, :, 0] = 251.0
    base_rgb[:, :, 1] = 246.0
    base_rgb[:, :, 2] = 236.0
    noisy_rgb = np.clip(base_rgb + paper_noise, 225, 255).astype(np.uint8)

    mask = Image.new("L", (p.card_w, p.card_h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([0, 0, p.card_w - 1, p.card_h - 1], radius=10, fill=252)

    card_textured = Image.fromarray(noisy_rgb, mode="RGB").convert("RGBA")
    card_textured.putalpha(mask)
    cdraw = ImageDraw.Draw(card_textured, "RGBA")
    cdraw.rounded_rectangle(
        [0, 0, p.card_w - 1, p.card_h - 1],
        radius=10,
        outline=(222, 210, 192, 250),
        width=2,
    )
    cdraw.rectangle(
        [
            p.pad_x - 2,
            p.pad_top - 2,
            p.pad_x + p.inner_w + 1,
            p.pad_top + p.inner_h + 1,
        ],
        outline=(208, 192, 170, 240),
        width=2,
    )

    # 1.3 内视窗处理：高不透明度空白磨砂占位 vs 精准透明镂空
    if blank_placeholder:
        ph_arr = np.zeros((p.inner_h, p.inner_w, 4), dtype=np.uint8)
        ph_noise = rng.normal(0.0, 2.8, size=(p.inner_h, p.inner_w))
        ph_arr[:, :, 0] = np.clip(242.0 + ph_noise, 220, 252).astype(np.uint8)
        ph_arr[:, :, 1] = np.clip(234.0 + ph_noise, 212, 246).astype(np.uint8)
        ph_arr[:, :, 2] = np.clip(222.0 + ph_noise, 200, 236).astype(np.uint8)
        ph_arr[:, :, 3] = 252  # 几乎完全不透明，彻底隔绝背面旋转黑胶透影
        ph_img = Image.fromarray(ph_arr, mode="RGBA")
        ph_draw = ImageDraw.Draw(ph_img, "RGBA")

        inset = 14
        dash_len, gap_len = 8, 7
        dash_col = (188, 170, 148, 175)
        x1, y1, x2, y2 = inset, inset, p.inner_w - inset, p.inner_h - inset
        for x in range(x1, x2, dash_len + gap_len):
            ph_draw.line([(x, y1), (min(x + dash_len, x2), y1)], fill=dash_col, width=1)
            ph_draw.line([(x, y2), (min(x + dash_len, x2), y2)], fill=dash_col, width=1)
        for y in range(y1, y2, dash_len + gap_len):
            ph_draw.line([(x1, y), (x1, min(y + dash_len, y2))], fill=dash_col, width=1)
            ph_draw.line([(x2, y), (x2, min(y + dash_len, y2))], fill=dash_col, width=1)

        note_font = _load_cjk_font(size=44, prefer_serif=True)
        nb = ph_draw.textbbox((0, 0), "♪", font=note_font)
        nw, nh = nb[2] - nb[0], nb[3] - nb[1]
        ph_draw.text(
            ((p.inner_w - nw) // 2, (p.inner_h - nh) // 2 - 12),
            "♪",
            font=note_font,
            fill=(178, 158, 136, 155),
        )
        ratio_font = _load_cjk_font(size=16, prefer_serif=True)
        ratio_text = f"{p.inner_aspect_ratio_str}  ·  {p.inner_w}×{p.inner_h}"
        rb = ph_draw.textbbox((0, 0), ratio_text, font=ratio_font)
        rw = rb[2] - rb[0]
        ph_draw.text(
            ((p.inner_w - rw) // 2, (p.inner_h + nh) // 2 + 6),
            ratio_text,
            font=ratio_font,
            fill=(172, 152, 132, 145),
        )
        card_textured.paste(ph_img, (p.pad_x, p.pad_top))
    else:
        arr = np.array(card_textured)
        arr[p.pad_top : p.pad_top + p.inner_h, p.pad_x : p.pad_x + p.inner_w, 3] = 0
        card_textured = Image.fromarray(arr, mode="RGBA")

    # 1.4 底部留白区：手写歌名 + 极细 2px 进度线
    cdraw = ImageDraw.Draw(card_textured, "RGBA")
    chin_top = p.pad_top + p.inner_h
    if caption.strip():
        cap_font = _load_cjk_font(size=max(24, int(p.pad_bottom * 0.30)), prefer_serif=False)
        bbox = cdraw.textbbox((0, 0), caption, font=cap_font)
        tw = bbox[2] - bbox[0]
        tx = (p.card_w - tw) // 2
        ty = chin_top + int(p.pad_bottom * 0.22) - 2
        cdraw.text((tx, ty), caption, font=cap_font, fill=(96, 76, 62, 240))

    bar_w = int(p.inner_w * 0.80)
    bar_x1 = (p.card_w - bar_w) // 2
    bar_x2 = bar_x1 + bar_w
    bar_y = chin_top + int(p.pad_bottom * 0.72)
    cdraw.line([(bar_x1, bar_y), (bar_x2, bar_y)], fill=(214, 200, 182, 215), width=2)
    prog_x = bar_x1 + int(bar_w * max(0.05, min(0.95, progress_ratio)))
    cdraw.line([(bar_x1, bar_y), (prog_x, bar_y)], fill=(192, 138, 98, 238), width=2)
    cdraw.ellipse([prog_x - 3, bar_y - 3, prog_x + 3, bar_y + 3], fill=(186, 126, 86, 248))

    local.alpha_composite(card_textured, dest=(card_x0, card_y0))

    # 镂空态必须在合成外阴影后的 local 上同步清零内视窗 Alpha，防止卡片投影遮暗人物画面
    if not blank_placeholder:
        l_arr = np.array(local)
        iy1 = card_y0 + p.pad_top
        ix1 = card_x0 + p.pad_x
        l_arr[iy1 : iy1 + p.inner_h, ix1 : ix1 + p.inner_w, 3] = 0
        local = Image.fromarray(l_arr, mode="RGBA")

    # 1.5 顶部撕纸和纸胶带（随卡片宽度等比放大）
    tape_w = max(116, int(p.card_w * 0.34))
    tape_h = max(28, int(round(tape_w * 0.24)))
    tape = _draw_torn_washi_tape(width=tape_w, height=tape_h)
    tape_cx = card_x0 + p.card_w // 2
    tape_cy = card_y0 + 3
    local.alpha_composite(tape, dest=(tape_cx - tape.width // 2, tape_cy - tape.height // 2))

    # 1.6 绕卡片中心旋转微倾角（Pillow 正值=逆时针，与 CSS 负值一致）
    if abs(tilt_deg) > 0.01:
        local = local.rotate(
            -tilt_deg,
            resample=Image.Resampling.BICUBIC,
            center=(card_cx, card_cy),
            expand=False,
        )

    tag = preset.aspect_ratio.replace(":", "x")
    mode_tag = "blank" if blank_placeholder else "cutout"
    card_png = cache_dir / f"polaroid_card_{tag}_{mode_tag}.png"
    local.save(card_png)

    # 2. 计算旋转后内视窗中心在局部画布中的精确坐标（用于嵌入同步 1:1 歌手视频）
    inner_cx0 = card_x0 + p.pad_x + p.inner_w / 2.0
    inner_cy0 = card_y0 + p.pad_top + p.inner_h / 2.0
    rad = math.radians(tilt_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    dx_in, dy_in = inner_cx0 - card_cx, inner_cy0 - card_cy
    rot_inner_cx = card_cx + dx_in * cos_a - dy_in * sin_a
    rot_inner_cy = card_cy + dx_in * sin_a + dy_in * cos_a

    # 3. 独立复古黑胶唱片 PNG（供 FFmpeg 在复合图层内缓慢匀速旋转）
    vinyl_r = int(p.inner_h * 0.48)
    vinyl_png: Path | None = None
    vinyl_size = 0
    vinyl_x = 0
    vinyl_y = 0
    if show_vinyl:
        vinyl_img = _draw_vinyl_disc(vinyl_r)
        vinyl_size = vinyl_img.width
        vinyl_png = cache_dir / f"vinyl_disc_{tag}.png"
        vinyl_img.save(vinyl_png)

        # 未旋转时唱片中心对齐内视窗高度，向右探出约 36% 直径，再随卡片微倾角同步对齐
        vcx0 = card_x0 + p.card_w - vinyl_r * 0.28
        vcy0 = inner_cy0
        dx_v, dy_v = vcx0 - card_cx, vcy0 - card_cy
        rot_vcx = card_cx + dx_v * cos_a - dy_v * sin_a
        rot_vcy = card_cy + dx_v * sin_a + dy_v * cos_a
        vinyl_x = int(round(rot_vcx - vinyl_size / 2.0))
        vinyl_y = int(round(rot_vcy - vinyl_size / 2.0))

    return PolaroidLayerSpec(
        layer_w=layer_w,
        layer_h=layer_h,
        card_x0=card_x0,
        card_y0=card_y0,
        rot_inner_cx=rot_inner_cx,
        rot_inner_cy=rot_inner_cy,
        vinyl_x=vinyl_x,
        vinyl_y=vinyl_y,
        vinyl_size=vinyl_size,
        card_png=card_png,
        vinyl_png=vinyl_png,
    )


def generate_top_capsule(
    preset: CanvasPreset,
    text: str,
    out_path: Path,
) -> Path:
    """在竖屏顶部安全区下方生成一枚极简半透明曲名胶囊（如 ♪ 我记得）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = preset.width, preset.height
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if not text.strip():
        canvas.save(out_path)
        return out_path

    draw = ImageDraw.Draw(canvas, "RGBA")
    font = _load_cjk_font(size=26, prefer_serif=True)
    spaced = " ".join(list(text.strip())) if len(text.strip()) <= 8 else text.strip()
    bbox = draw.textbbox((0, 0), spaced, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    pad_x, pad_y = 30, 12
    pill_w = tw + pad_x * 2
    pill_h = th + pad_y * 2
    x1 = (w - pill_w) // 2
    y1 = preset.top_capsule_y - pill_h // 2
    x2 = x1 + pill_w
    y2 = y1 + pill_h

    draw.rounded_rectangle(
        [x1, y1, x2, y2],
        radius=pill_h // 2,
        fill=(28, 22, 18, 128),
        outline=(255, 248, 236, 175),
        width=1,
    )
    draw.text(
        (x1 + pad_x - bbox[0], y1 + pad_y - bbox[1] - 1),
        spaced,
        font=font,
        fill=(255, 250, 240, 252),
    )
    canvas.save(out_path)
    return out_path


def generate_golden_dust_video(
    preset: CanvasPreset,
    out_path: Path,
    duration: float = 10.0,
    fps: int = 30,
    seed: int = 108,
) -> Path:
    """预渲染 10 秒无缝循环黑底暖金虚化光尘粒子视频（供 FFmpeg screen 零显存叠层）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = preset.width, preset.height
    sw, sh = w // 2, h // 2
    n_frames = int(round(duration * fps))
    rng = np.random.default_rng(seed)

    n_particles = 48
    x0 = rng.uniform(0.05 * sw, 0.95 * sw, size=n_particles)
    y0 = rng.uniform(0.18 * sh, 1.02 * sh, size=n_particles)
    drift_x = rng.uniform(18.0, 52.0, size=n_particles)
    drift_y = rng.uniform(-145.0, -75.0, size=n_particles)
    sway_amp = rng.uniform(4.0, 14.0, size=n_particles)
    phase = rng.uniform(0.0, 1.0, size=n_particles)
    radii = rng.choice([4, 6, 8, 12, 18], size=n_particles, p=[0.28, 0.30, 0.22, 0.14, 0.06])
    peak_intensity = rng.uniform(0.50, 0.95, size=n_particles)

    palette = np.array(
        [
            [255.0, 224.0, 162.0],
            [255.0, 206.0, 168.0],
            [255.0, 245.0, 224.0],
        ],
        dtype=np.float32,
    )
    colors = palette[rng.integers(0, len(palette), size=n_particles)]

    kernels: dict[int, np.ndarray] = {}
    for r in set(int(v) for v in radii):
        yy, xx = np.mgrid[-r : r + 1, -r : r + 1].astype(np.float32)
        dist2 = (xx * xx + yy * yy) / max(1.0, (r * 0.48) ** 2)
        k = np.exp(-dist2) * 0.85 + np.exp(-dist2 * 4.0) * 0.35
        k[xx * xx + yy * yy > r * r] = 0.0
        kernels[r] = np.clip(k, 0.0, 1.0)

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{sw}x{sh}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "18",
        str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    for fi in range(n_frames):
        u_global = fi / n_frames
        frame = np.zeros((sh, sw, 3), dtype=np.float32)

        for idx in range(n_particles):
            u = (u_global + phase[idx]) % 1.0
            env = math.sin(math.pi * u) ** 2
            twinkle = 0.82 + 0.18 * math.sin(2.0 * math.pi * (u * 3.0 + phase[idx]))
            weight = float(peak_intensity[idx] * env * twinkle)
            if weight < 0.02:
                continue

            px = int(round(x0[idx] + drift_x[idx] * u + sway_amp[idx] * math.sin(2.0 * math.pi * u)))
            py = int(round(y0[idx] + drift_y[idx] * u))
            r = int(radii[idx])

            x1, y1 = px - r, py - r
            x2, y2 = px + r + 1, py + r + 1
            if x2 <= 0 or y2 <= 0 or x1 >= sw or y1 >= sh:
                continue

            kx1 = max(0, -x1)
            ky1 = max(0, -y1)
            kx2 = (2 * r + 1) - max(0, x2 - sw)
            ky2 = (2 * r + 1) - max(0, y2 - sh)
            fx1, fy1 = max(0, x1), max(0, y1)
            fx2, fy2 = min(sw, x2), min(sh, y2)

            patch = kernels[r][ky1:ky2, kx1:kx2, None] * colors[idx] * weight
            frame[fy1:fy2, fx1:fx2] += patch

        proc.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())

    proc.stdin.close()
    stderr_text = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"生成循环光尘粒子视频失败:\n{stderr_text}")
    return out_path


def ensure_shared_textures(
    preset: CanvasPreset,
    bottom_gradient_alpha: int = 96,
    need_dust: bool = True,
) -> tuple[Path, Path, Path | None]:
    """确保共享水彩纸纹、底部轻渐变与循环光尘粒子视频已生成并缓存。"""
    TEXTURES_DIR.mkdir(parents=True, exist_ok=True)
    tag = preset.aspect_ratio.replace(":", "x")
    paper_path = TEXTURES_DIR / f"watercolor_paper_{tag}.png"
    grad_path = TEXTURES_DIR / f"bottom_gradient_{tag}_a{bottom_gradient_alpha}.png"
    dust_path = TEXTURES_DIR / f"golden_dust_{tag}.mp4"

    if not paper_path.exists():
        generate_watercolor_paper(preset.width, preset.height, paper_path)
    if not grad_path.exists():
        generate_bottom_gradient(preset.width, preset.height, grad_path, max_alpha=bottom_gradient_alpha)
    if need_dust and not dust_path.exists():
        generate_golden_dust_video(preset, dust_path)

    return paper_path, grad_path, (dust_path if need_dust else None)


def generate_stage_center_mask(side: int, out_path: Path, feather_px: int = 34) -> Path:
    """生成用于 STAGE_CENTER 无框主角大特写的柔和圆角水彩羽化 Alpha 遮罩。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    yy, xx = np.mgrid[0:side, 0:side].astype(np.float32)
    half = side / 2.0
    margin = float(feather_px)
    rx = max(16.0, half - margin)
    corner_r = min(72.0, side * 0.14)
    inner_x = rx - corner_r
    inner_y = rx - corner_r

    qx = np.maximum(np.abs(xx - half) - inner_x, 0.0)
    qy = np.maximum(np.abs(yy - half) - inner_y, 0.0)
    sdf = np.sqrt(qx * qx + qy * qy) - corner_r

    # 平滑渐隐过渡，边缘自然融进暖象牙水彩纸空白背景
    alpha = np.clip(1.0 - sdf / max(1.0, margin * 0.85), 0.0, 1.0)
    alpha = (alpha * alpha * (3.0 - 2.0 * alpha)) * 255.0

    rgba = np.full((side, side, 4), 255, dtype=np.uint8)
    rgba[:, :, 3] = alpha.astype(np.uint8)
    Image.fromarray(rgba, mode="RGBA").save(out_path)
    return out_path


def generate_blank_watercolor_backdrop(
    width: int,
    height: int,
    out_path: Path,
    seed: int = 77,
    base_rgb: tuple[float, float, float] = (245.0, 240.0, 221.0),
) -> Path:
    """生成干净暖象牙白水彩空白故事底图（色温对齐内置猪猪侠纸白底色，无中心局部光晕以防边缘色差）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]

    # 保持均匀温和暖象牙纸基色，仅做极轻微上下晕染渐变，消除中心/外环交界亮度断层
    r0, g0, b0 = base_rgb
    img = np.zeros((height, width, 3), dtype=np.float32)
    img[:, :, 0] = r0 - 4.0 * np.abs(y - 0.44)
    img[:, :, 1] = g0 - 4.5 * np.abs(y - 0.44)
    img[:, :, 2] = b0 - 5.5 * np.abs(y - 0.44)

    img = _apply_soft_watercolor_wash(img, seed=seed, strength=3.0)
    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), mode="RGB")
    pil.save(out_path, quality=96)
    return out_path


# =====================================================================
# 《我记得》4 幕情绪色板演示分镜（对标系列 01 & 04）
# =====================================================================


def _apply_soft_watercolor_wash(img_arr: np.ndarray, seed: int, strength: float = 12.0) -> np.ndarray:
    h, w, _ = img_arr.shape
    rng = np.random.default_rng(seed)
    wash = rng.normal(0.0, 1.0, size=(max(8, h // 48), max(8, w // 48))).astype(np.float32)
    wash_img = (
        Image.fromarray(np.clip(wash * 45 + 128, 0, 255).astype(np.uint8))
        .resize((w, h), Image.Resampling.BICUBIC)
        .filter(ImageFilter.GaussianBlur(radius=24))
    )
    delta = (np.asarray(wash_img, dtype=np.float32) - 128.0) / 45.0 * strength
    return np.clip(img_arr + delta[:, :, None], 0, 255)


def _draw_wojide_scene_01_boat(width: int, height: int, out_path: Path) -> Path:
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    stops = [
        (0.00, np.array([218, 228, 244])),
        (0.38, np.array([200, 214, 240])),
        (0.50, np.array([186, 198, 232])),
        (0.74, np.array([162, 176, 222])),
        (1.00, np.array([138, 152, 198])),
    ]
    img = np.zeros((height, width, 3), dtype=np.float32)
    for (p0, c0), (p1, c1) in zip(stops[:-1], stops[1:]):
        mask = (y >= p0) & (y <= p1)
        t = np.clip((y - p0) / (p1 - p0), 0.0, 1.0)
        img = np.where(mask[:, :, None], c0 * (1 - t[:, :, None]) + c1 * t[:, :, None], img)

    img = _apply_soft_watercolor_wash(img, seed=101, strength=10.0)
    pil = Image.fromarray(img.astype(np.uint8), mode="RGB").convert("RGBA")
    draw = ImageDraw.Draw(pil, "RGBA")

    hy = int(height * 0.49)
    draw.line([(0, hy), (width, hy)], fill=(152, 166, 210, 110), width=3)
    for cx, cy, cw in [(0.26, 0.22, 260), (0.68, 0.28, 320), (0.48, 0.36, 220)]:
        draw.ellipse(
            [int(width * cx - cw / 2), int(height * cy - 22), int(width * cx + cw / 2), int(height * cy + 22)],
            fill=(248, 250, 255, 85),
        )

    bx, by = int(width * 0.64), int(height * 0.56)
    draw.arc([bx - 155, by - 12, bx + 165, by + 58], 10, 172, fill=(246, 250, 255, 175), width=3)
    draw.arc([bx - 115, by + 18, bx + 125, by + 72], 18, 160, fill=(246, 250, 255, 130), width=2)
    boat_pts = [(bx - 88, by - 14), (bx - 42, by + 26), (bx + 42, by + 26), (bx + 86, by - 10), (bx + 18, by + 4)]
    draw.polygon(boat_pts, fill=(84, 72, 70, 232))
    draw.line([(bx - 6, by + 2), (bx - 14, by - 105)], fill=(76, 66, 66, 220), width=4)
    draw.polygon([(bx - 12, by - 102), (bx + 46, by - 46), (bx - 10, by - 28)], fill=(252, 250, 246, 225))
    draw.ellipse([bx - 22, by - 72, bx - 4, by - 52], fill=(64, 58, 62, 220))
    draw.polygon([(bx - 20, by - 50), (bx - 4, by - 50), (bx - 2, by + 2), (bx - 22, by + 2)], fill=(96, 86, 88, 170))

    pil = pil.filter(ImageFilter.GaussianBlur(radius=0.6))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pil.convert("RGB").save(out_path, quality=95)
    return out_path


def _draw_wojide_scene_02_sunset_roof(width: int, height: int, out_path: Path) -> Path:
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]

    stops = [
        (0.00, np.array([152, 168, 198])),
        (0.26, np.array([236, 184, 158])),
        (0.52, np.array([250, 214, 158])),
        (0.78, np.array([196, 146, 128])),
        (1.00, np.array([86, 66, 74])),
    ]
    img = np.zeros((height, width, 3), dtype=np.float32)
    for (p0, c0), (p1, c1) in zip(stops[:-1], stops[1:]):
        mask = (y >= p0) & (y <= p1)
        t = np.clip((y - p0) / (p1 - p0), 0.0, 1.0)
        img = np.where(mask[:, :, None], c0 * (1 - t[:, :, None]) + c1 * t[:, :, None], img)

    # 夕阳与炊烟略偏左中，正好给本镜换位到右下角的歌手相框留出舒展视觉对角线
    sun_x, sun_y = 0.34, 0.37
    dist = np.sqrt(((x - sun_x) * (width / height)) ** 2 + (y - sun_y) ** 2)
    img += np.exp(-((dist / 0.22) ** 2))[:, :, None] * np.array([52, 36, 16])
    img += np.exp(-((dist / 0.048) ** 2))[:, :, None] * np.array([90, 82, 56])
    img = _apply_soft_watercolor_wash(img, seed=202, strength=9.0)

    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")

    smoke = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(smoke, "RGBA")
    for sx, sy in [(0.22, 0.55), (0.48, 0.56), (0.76, 0.58)]:
        bx, by = int(width * sx), int(height * sy)
        for step in range(7):
            rx = bx + step * 16 + int(math.sin(step * 0.9) * 10)
            ry = by - step * 28
            rr = 14 + step * 7
            sdraw.ellipse([rx - rr, ry - rr, rx + rr, ry + rr], fill=(255, 240, 224, max(18, 92 - step * 10)))
    smoke = smoke.filter(ImageFilter.GaussianBlur(radius=10))
    pil = Image.alpha_composite(pil, smoke)

    draw = ImageDraw.Draw(pil, "RGBA")
    draw.polygon(
        [
            (0, int(height * 0.56)),
            (int(width * 0.34), int(height * 0.53)),
            (int(width * 0.72), int(height * 0.57)),
            (width, int(height * 0.54)),
            (width, height),
            (0, height),
        ],
        fill=(112, 86, 92, 190),
    )
    houses = [
        (0.06, 0.58, 0.28, 0.16),
        (0.34, 0.60, 0.24, 0.14),
        (0.60, 0.57, 0.26, 0.16),
        (0.82, 0.61, 0.24, 0.15),
    ]
    for hx, hy, hw, hh in houses:
        x1, y1 = int(width * hx), int(height * hy)
        x2, y2 = int(width * (hx + hw)), int(height * (hy + hh))
        xm = (x1 + x2) // 2
        roof_top = y1 - int(height * 0.055)
        draw.rectangle([xm + 28, roof_top - 10, xm + 46, y1], fill=(74, 58, 66, 238))
        draw.polygon([(x1 - 14, y1 + 4), (xm, roof_top), (x2 + 14, y1 + 4)], fill=(66, 52, 60, 245))
        draw.rectangle([x1, y1, x2, height], fill=(54, 44, 52, 245))
        draw.rectangle([xm - 16, y1 + 36, xm + 10, y1 + 66], fill=(255, 212, 144, 210))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pil.convert("RGB").save(out_path, quality=95)
    return out_path


def _draw_wojide_scene_03_tree_embrace(width: int, height: int, out_path: Path) -> Path:
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]

    stops = [
        (0.00, np.array([218, 224, 216])),
        (0.36, np.array([244, 232, 210])),
        (0.62, np.array([232, 206, 174])),
        (0.76, np.array([154, 152, 134])),
        (1.00, np.array([84, 82, 74])),
    ]
    img = np.zeros((height, width, 3), dtype=np.float32)
    for (p0, c0), (p1, c1) in zip(stops[:-1], stops[1:]):
        mask = (y >= p0) & (y <= p1)
        t = np.clip((y - p0) / (p1 - p0), 0.0, 1.0)
        img = np.where(mask[:, :, None], c0 * (1 - t[:, :, None]) + c1 * t[:, :, None], img)

    dist = np.sqrt(((x - 0.50) * (width / height)) ** 2 + (y - 0.44) ** 2)
    img += np.exp(-((dist / 0.25) ** 2))[:, :, None] * np.array([42, 34, 18])
    img = _apply_soft_watercolor_wash(img, seed=303, strength=11.0)

    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    draw = ImageDraw.Draw(pil, "RGBA")

    gy = int(height * 0.66)
    draw.polygon(
        [
            (0, gy + 30),
            (int(width * 0.38), gy - 12),
            (int(width * 0.72), gy + 6),
            (width, gy - 18),
            (width, height),
            (0, height),
        ],
        fill=(112, 114, 102, 225),
    )

    tx, ty_base = int(width * 0.68), int(height * 0.68)
    draw.polygon(
        [(tx - 24, ty_base), (tx - 10, ty_base - 250), (tx + 12, ty_base - 250), (tx + 32, ty_base)],
        fill=(72, 60, 56, 238),
    )
    draw.line([(tx, ty_base - 190), (tx - 115, ty_base - 290)], fill=(72, 60, 56, 225), width=12)
    draw.line([(tx + 6, ty_base - 210), (tx + 95, ty_base - 295)], fill=(72, 60, 56, 225), width=10)

    canopy = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(canopy, "RGBA")
    rng = np.random.default_rng(309)
    for _ in range(32):
        lx = tx + int(rng.uniform(-220, 175))
        ly = ty_base - 300 + int(rng.uniform(-110, 85))
        lr = int(rng.uniform(36, 86))
        col = (68, 92, 74, int(rng.uniform(115, 185))) if rng.random() > 0.28 else (218, 152, 92, 130)
        cdraw.ellipse([lx - lr, ly - lr, lx + lr, ly + lr], fill=col)
    for _ in range(14):
        fx = int(rng.uniform(0.18, 0.66) * width)
        fy = int(rng.uniform(0.34, 0.56) * height)
        cdraw.ellipse([fx - 9, fy - 4, fx + 9, fy + 4], fill=(236, 174, 108, 180))
    canopy = canopy.filter(ImageFilter.GaussianBlur(radius=4))
    pil = Image.alpha_composite(pil, canopy)

    draw = ImageDraw.Draw(pil, "RGBA")
    mx, my = int(width * 0.44), int(height * 0.66)
    draw.ellipse([mx - 18, my - 134, mx + 18, my - 98], fill=(66, 54, 56, 238))
    draw.polygon([(mx - 22, my - 96), (mx + 22, my - 96), (mx + 34, my), (mx - 30, my)], fill=(66, 54, 56, 238))
    kx, ky = mx + 52, my
    draw.ellipse([kx - 13, ky - 78, kx + 13, ky - 52], fill=(78, 64, 66, 238))
    draw.polygon([(kx - 14, ky - 52), (kx + 14, ky - 52), (kx + 18, ky), (kx - 16, ky)], fill=(78, 64, 66, 238))
    draw.line([(mx + 18, my - 68), (kx - 10, ky - 44)], fill=(70, 58, 60, 235), width=6)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pil.convert("RGB").save(out_path, quality=95)
    return out_path


def _draw_wojide_scene_04_starry_dawn(width: int, height: int, out_path: Path) -> Path:
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]

    stops = [
        (0.00, np.array([18, 30, 62])),
        (0.36, np.array([38, 62, 108])),
        (0.56, np.array([124, 112, 148])),
        (0.66, np.array([228, 198, 206])),
        (0.78, np.array([76, 74, 102])),
        (1.00, np.array([28, 32, 52])),
    ]
    img = np.zeros((height, width, 3), dtype=np.float32)
    for (p0, c0), (p1, c1) in zip(stops[:-1], stops[1:]):
        mask = (y >= p0) & (y <= p1)
        t = np.clip((y - p0) / (p1 - p0), 0.0, 1.0)
        img = np.where(mask[:, :, None], c0 * (1 - t[:, :, None]) + c1 * t[:, :, None], img)

    milky = np.exp(-((((x * 0.82 + y * 0.58) - 0.74) / 0.16) ** 2))
    img += milky[:, :, None] * np.array([48, 66, 108])
    horizon_glow = np.exp(-(((x - 0.54) / 0.34) ** 2)) * np.exp(-(((y - 0.63) / 0.055) ** 2))
    img += horizon_glow[:, :, None] * np.array([85, 72, 78])
    img = _apply_soft_watercolor_wash(img, seed=404, strength=10.0)

    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    draw = ImageDraw.Draw(pil, "RGBA")

    rng = np.random.default_rng(409)
    for _ in range(160):
        sx = int(rng.uniform(0.02, 0.98) * width)
        sy = int(rng.uniform(0.03, 0.58) * height)
        sr = int(rng.choice([1, 1, 2, 2, 3]))
        alpha = int(rng.uniform(100, 245))
        draw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(255, 249, 236, alpha))

    draw.polygon(
        [
            (0, int(height * 0.67)),
            (int(width * 0.48), int(height * 0.64)),
            (width, int(height * 0.66)),
            (width, int(height * 0.72)),
            (0, int(height * 0.72)),
        ],
        fill=(32, 34, 54, 220),
    )
    lx, ly = int(width * 0.78), int(height * 0.65)
    lamp = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(lamp, "RGBA")
    ldraw.ellipse([lx - 32, ly - 32, lx + 32, ly + 32], fill=(255, 214, 138, 95))
    ldraw.rectangle([lx - 8, ly - 10, lx + 8, ly + 10], fill=(255, 232, 174, 245))
    lamp = lamp.filter(ImageFilter.GaussianBlur(radius=3))
    pil = Image.alpha_composite(pil, lamp)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pil.convert("RGB").save(out_path, quality=95)
    return out_path


def _generate_warm_chord_wav(out_path: Path, duration: float = 16.0, sr: int = 44100) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration * sr)
    t = np.linspace(0.0, duration, n_samples, endpoint=False, dtype=np.float32)

    chords = [
        (0.0, 4.0, [174.61, 220.00, 261.63, 329.63, 440.00]),
        (4.0, 8.0, [196.00, 246.94, 293.66, 329.63, 392.00]),
        (8.0, 12.0, [164.81, 196.00, 246.94, 293.66, 392.00]),
        (12.0, 16.0, [110.00, 164.81, 220.00, 261.63, 329.63]),
    ]
    signal = np.zeros(n_samples, dtype=np.float32)
    for start, end, freqs in chords:
        mask = (t >= start) & (t < end)
        lt = t[mask] - start
        env = np.minimum(lt / 0.35, 1.0) * np.exp(-lt * 0.30)
        chord_wave = np.zeros_like(lt)
        for idx, f in enumerate(freqs):
            delay = idx * 0.13
            note_t = np.maximum(lt - delay, 0.0)
            note_env = np.where(lt >= delay, np.minimum(note_t / 0.04, 1.0) * np.exp(-note_t * 0.52), 0.0)
            chord_wave += note_env * (
                0.70 * np.sin(2 * math.pi * f * note_t)
                + 0.20 * np.sin(2 * math.pi * f * 2 * note_t)
            )
        signal[mask] += chord_wave * (0.35 + 0.65 * env)

    fade = int(0.35 * sr)
    signal[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
    signal[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)

    peak = np.max(np.abs(signal)) or 1.0
    pcm = (signal / peak * 0.65 * 32767.0).astype(np.int16)

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return out_path


def create_level1_demo_assets(project_dir: Path, preset: CanvasPreset) -> dict[str, str]:
    """生成《我记得》4 幕背景故事演示素材与 16 秒默认和弦 WAV。"""
    shots_dir = project_dir / "assets" / "shots"
    media_dir = project_dir / "assets" / "media"

    s1 = _draw_wojide_scene_01_boat(preset.width, preset.height, shots_dir / "shot_01.png")
    s2 = _draw_wojide_scene_02_sunset_roof(preset.width, preset.height, shots_dir / "shot_02.png")
    s3 = _draw_wojide_scene_03_tree_embrace(preset.width, preset.height, shots_dir / "shot_03.png")
    s4 = _draw_wojide_scene_04_starry_dawn(preset.width, preset.height, shots_dir / "shot_04.png")
    audio_path = _generate_warm_chord_wav(media_dir / "demo_chord.wav", duration=16.0)

    return {
        "shot_01": s1.relative_to(project_dir).as_posix(),
        "shot_02": s2.relative_to(project_dir).as_posix(),
        "shot_03": s3.relative_to(project_dir).as_posix(),
        "shot_04": s4.relative_to(project_dir).as_posix(),
        "audio": audio_path.relative_to(project_dir).as_posix(),
    }
