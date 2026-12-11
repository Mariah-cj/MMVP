"""画布预设、平台安全区与分镜级动态相框槽位配置（9:16 竖屏与 16:9 横屏）。

关键安全区实测（9:16 @ 1080x1920）：
- 顶部状态栏/标题区：y = 0 ~ 130
- 故事核心构图留白：y = 180 ~ 780（上方留给水彩天空/云海/星河）
- 拍立得精确内视窗：472 × 472 px（标准 1:1 正方形；卡片 528 × 650；16:9 为 440 × 440 同样 1:1）
- 支持 5 种分镜级相框槽位（独立复合图层动态调度）：
  * bottom_left   : 左下黄金区 (52, 780)
  * bottom_right  : 右下安全区 (330, 780)（卡片严守 x <= 858，避让右侧点赞栏）
  * bottom_center : 下方居中位 (226, 780)
  * center_focus  : 副歌居中放大特写 (244, 540, scale=1.12)
  * hidden        : 纯故事意境空镜（平滑淡出隐藏）
- 歌词安全呼吸带：lyric_margin_v = 405（基线 y ≈ 1515），MarginL = 88, MarginR = 130
"""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
import os
from pathlib import Path
from typing import Literal

AspectRatioLiteral = Literal["9:16", "16:9", "3:4", "4:3"]
LayoutModeLiteral = Literal["corner_pip", "split_stage"]
FramePositionLiteral = Literal[
    "stage_center",
    "bottom_left",
    "bottom_right",
    "bottom_center",
    "top_left",
    "top_right",
    "center_focus",
    "hidden",
]

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = REPO_ROOT / "assets"
TEXTURES_DIR = ASSETS_DIR / "textures"
FONTS_DIR = ASSETS_DIR / "fonts"
AVATARS_DIR = ASSETS_DIR / "avatars"
DEFAULT_CHARACTER_DESIGNER_URL = "http://127.0.0.1:8766"


def get_character_designer_url() -> str:
    """返回本地独立角色设计工具页面 URL。"""
    val = os.getenv("SINGSING_CHARACTER_DESIGNER_URL", "").strip()
    return val or DEFAULT_CHARACTER_DESIGNER_URL


def get_avatars_dir() -> Path:
    """返回已设计虚拟人物资产目录（支持环境变量覆盖）。"""
    raw = os.getenv("SINGSING_AVATARS_DIR", "").strip()
    if not raw:
        return AVATARS_DIR
    p = Path(raw)
    return p if p.is_absolute() else (REPO_ROOT / p)


@dataclass(frozen=True)
class PolaroidLayout:
    """拍立得卡片的基准尺寸与内视窗定义（单位：像素）。"""

    card_x: int  # 默认槽位（bottom_left）左上角 X
    card_y: int  # 默认槽位（bottom_left）左上角 Y
    card_w: int  # 卡片宽度（含纸质白边）
    card_h: int  # 卡片高度（含底部留白）
    pad_x: int  # 左右纸边宽度
    pad_top: int  # 顶部纸边宽度
    pad_bottom: int  # 底部留白高度（手写歌名 + 2px 进度装饰线）
    shadow_offset: int = 18  # 柔和投影扩散像素

    @property
    def inner_w(self) -> int:
        return self.card_w - 2 * self.pad_x

    @property
    def inner_h(self) -> int:
        return self.card_h - self.pad_top - self.pad_bottom

    @property
    def inner_x(self) -> int:
        return self.card_x + self.pad_x

    @property
    def inner_y(self) -> int:
        return self.card_y + self.pad_top

    @property
    def card_center_x(self) -> float:
        return self.card_x + self.card_w / 2.0

    @property
    def card_center_y(self) -> float:
        return self.card_y + self.card_h / 2.0

    @property
    def inner_center_x(self) -> float:
        return self.inner_x + self.inner_w / 2.0

    @property
    def inner_center_y(self) -> float:
        return self.inner_y + self.inner_h / 2.0

    @property
    def inner_aspect_ratio_str(self) -> str:
        d = gcd(self.inner_w, self.inner_h)
        return f"{self.inner_w // d}:{self.inner_h // d}"


@dataclass(frozen=True)
class FrameSlotPreset:
    """单个相框位置槽位（控制独立歌手相框复合图层在主画布上的落点与缩放）。"""

    card_x: int
    card_y: int
    scale: float = 1.0


@dataclass(frozen=True)
class CanvasPreset:
    """不同画幅下的统一视觉排版预设。"""

    aspect_ratio: AspectRatioLiteral
    width: int
    height: int
    polaroid: PolaroidLayout
    frame_slots: dict[str, FrameSlotPreset]
    lyric_margin_v: int
    lyric_margin_l: int
    lyric_margin_r: int
    lyric_font_size: int
    top_capsule_y: int
    story_canvas_height: int | None = None
    layout_mode: str = "classic"

    @property
    def active_story_height(self) -> int:
        """故事画面主体实际渲染高度（上下分屏模式下为上方 65%，其余模式为全画布高度）。"""
        return self.story_canvas_height if self.story_canvas_height is not None else self.height

    def get_frame_slot(self, position: str) -> FrameSlotPreset | None:
        if position in ("hidden", "stage_center"):
            return None
        return self.frame_slots.get(position, self.frame_slots["bottom_left"])

    @property
    def stage_center_box(self) -> tuple[int, int, int]:
        """无框沉浸大特写（stage_center）的正方形尺寸与居中落点 (x, y, side)。"""
        side = int(round(min(self.width, self.height) * 0.63)) & ~1
        x = (self.width - side) // 2
        y = int(round((self.height - side) * 0.42)) if self.height > self.width else int(round((self.height - side) * 0.36))
        return x, y, side


CANVAS_PRESETS: dict[AspectRatioLiteral, CanvasPreset] = {
    "9:16": CanvasPreset(
        aspect_ratio="9:16",
        width=1080,
        height=1920,
        polaroid=PolaroidLayout(
            card_x=52,
            card_y=780,
            card_w=528,
            card_h=650,
            pad_x=28,
            pad_top=30,
            pad_bottom=148,
            shadow_offset=24,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=52, card_y=780, scale=1.0),
            # 右移至视觉右侧区，保证卡片本体严守 x<=858 避开抖音右侧互动按钮栏
            "bottom_right": FrameSlotPreset(card_x=330, card_y=780, scale=1.0),
            # 含右探黑胶的视觉整体居中，底边 1430 稳居歌词 1515 上方
            "bottom_center": FrameSlotPreset(card_x=226, card_y=780, scale=1.0),
            # 副歌深情特写：放大 1.12 倍居中（591×728），上下皆留足呼吸空白
            "center_focus": FrameSlotPreset(card_x=244, card_y=540, scale=1.12),
        },
        lyric_margin_v=405,
        lyric_margin_l=88,
        lyric_margin_r=130,
        lyric_font_size=49,
        top_capsule_y=156,
    ),
    "16:9": CanvasPreset(
        aspect_ratio="16:9",
        width=1920,
        height=1080,
        polaroid=PolaroidLayout(
            card_x=68,
            card_y=360,
            card_w=492,
            card_h=608,
            pad_x=26,
            pad_top=28,
            pad_bottom=140,
            shadow_offset=22,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=68, card_y=360, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=1220, card_y=360, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=654, card_y=360, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=680, card_y=180, scale=1.12),
        },
        lyric_margin_v=88,
        lyric_margin_l=120,
        lyric_margin_r=120,
        lyric_font_size=50,
        top_capsule_y=64,
    ),
    "3:4": CanvasPreset(
        aspect_ratio="3:4",
        width=1080,
        height=1440,
        polaroid=PolaroidLayout(
            card_x=48,
            card_y=560,
            card_w=464,
            card_h=574,
            pad_x=24,
            pad_top=26,
            pad_bottom=132,
            shadow_offset=18,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=48, card_y=560, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=460, card_y=560, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=268, card_y=560, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=278, card_y=390, scale=1.12),
        },
        lyric_margin_v=210,
        lyric_margin_l=80,
        lyric_margin_r=100,
        lyric_font_size=46,
        top_capsule_y=96,
    ),
    "4:3": CanvasPreset(
        aspect_ratio="4:3",
        width=1440,
        height=1080,
        polaroid=PolaroidLayout(
            card_x=56,
            card_y=340,
            card_w=464,
            card_h=574,
            pad_x=24,
            pad_top=26,
            pad_bottom=132,
            shadow_offset=20,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=56, card_y=340, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=820, card_y=340, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=452, card_y=340, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=460, card_y=190, scale=1.12),
        },
        lyric_margin_v=84,
        lyric_margin_l=100,
        lyric_margin_r=100,
        lyric_font_size=48,
        top_capsule_y=60,
    ),
}


# 方案 A（默认）：角落精致画中画（占画宽 <= 28%，彻底避让画面中央 40%×40% 核心故事区与底部歌词带）
CORNER_PIP_PRESETS: dict[AspectRatioLiteral, CanvasPreset] = {
    "9:16": CanvasPreset(
        aspect_ratio="9:16",
        width=1080,
        height=1920,
        polaroid=PolaroidLayout(
            card_x=28,
            card_y=1352,
            card_w=288,
            card_h=332,
            pad_x=16,
            pad_top=16,
            pad_bottom=60,
            shadow_offset=16,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=28, card_y=1352, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=688, card_y=1352, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=396, card_y=1352, scale=1.0),
            "top_left": FrameSlotPreset(card_x=28, card_y=218, scale=1.0),
            "top_right": FrameSlotPreset(card_x=688, card_y=218, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=384, card_y=1348, scale=1.05),
        },
        lyric_margin_v=168,
        lyric_margin_l=72,
        lyric_margin_r=96,
        lyric_font_size=46,
        top_capsule_y=136,
        layout_mode="corner_pip",
    ),
    "16:9": CanvasPreset(
        aspect_ratio="16:9",
        width=1920,
        height=1080,
        polaroid=PolaroidLayout(
            card_x=36,
            card_y=758,
            card_w=264,
            card_h=308,
            pad_x=14,
            pad_top=14,
            pad_bottom=58,
            shadow_offset=14,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=36, card_y=758, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=1544, card_y=758, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=828, card_y=758, scale=1.0),
            "top_left": FrameSlotPreset(card_x=36, card_y=14, scale=1.0),
            "top_right": FrameSlotPreset(card_x=1544, card_y=14, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=820, card_y=758, scale=1.04),
        },
        lyric_margin_v=52,
        lyric_margin_l=120,
        lyric_margin_r=120,
        lyric_font_size=46,
        top_capsule_y=56,
        layout_mode="corner_pip",
    ),
    "3:4": CanvasPreset(
        aspect_ratio="3:4",
        width=1080,
        height=1440,
        polaroid=PolaroidLayout(
            card_x=28,
            card_y=1014,
            card_w=276,
            card_h=318,
            pad_x=14,
            pad_top=14,
            pad_bottom=56,
            shadow_offset=14,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=28, card_y=1014, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=704, card_y=1014, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=402, card_y=1014, scale=1.0),
            "top_left": FrameSlotPreset(card_x=28, card_y=104, scale=1.0),
            "top_right": FrameSlotPreset(card_x=704, card_y=104, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=394, card_y=1012, scale=1.04),
        },
        lyric_margin_v=68,
        lyric_margin_l=72,
        lyric_margin_r=88,
        lyric_font_size=44,
        top_capsule_y=84,
        layout_mode="corner_pip",
    ),
    "4:3": CanvasPreset(
        aspect_ratio="4:3",
        width=1440,
        height=1080,
        polaroid=PolaroidLayout(
            card_x=32,
            card_y=758,
            card_w=264,
            card_h=308,
            pad_x=14,
            pad_top=14,
            pad_bottom=58,
            shadow_offset=14,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=32, card_y=758, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=1072, card_y=758, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=588, card_y=758, scale=1.0),
            "top_left": FrameSlotPreset(card_x=32, card_y=14, scale=1.0),
            "top_right": FrameSlotPreset(card_x=1072, card_y=14, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=582, card_y=758, scale=1.04),
        },
        lyric_margin_v=50,
        lyric_margin_l=96,
        lyric_margin_r=96,
        lyric_font_size=45,
        top_capsule_y=52,
        layout_mode="corner_pip",
    ),
}

# 方案 B：上下分屏零遮挡（上方 65% 纯净故事动画/插画 + 下方 35% 暖纸歌手相框与歌词专属舞台）
SPLIT_STAGE_PRESETS: dict[AspectRatioLiteral, CanvasPreset] = {
    "9:16": CanvasPreset(
        aspect_ratio="9:16",
        width=1080,
        height=1920,
        polaroid=PolaroidLayout(
            card_x=64,
            card_y=1284,
            card_w=340,
            card_h=388,
            pad_x=18,
            pad_top=18,
            pad_bottom=66,
            shadow_offset=16,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=64, card_y=1284, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=600, card_y=1284, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=340, card_y=1284, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=330, card_y=1278, scale=1.04),
        },
        lyric_margin_v=140,
        lyric_margin_l=76,
        lyric_margin_r=88,
        lyric_font_size=46,
        top_capsule_y=112,
        story_canvas_height=1248,
        layout_mode="split_stage",
    ),
    "16:9": CanvasPreset(
        aspect_ratio="16:9",
        width=1920,
        height=1080,
        polaroid=PolaroidLayout(
            card_x=96,
            card_y=732,
            card_w=264,
            card_h=308,
            pad_x=14,
            pad_top=14,
            pad_bottom=58,
            shadow_offset=14,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=96, card_y=732, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=1480, card_y=732, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=800, card_y=732, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=792, card_y=728, scale=1.04),
        },
        lyric_margin_v=48,
        lyric_margin_l=420,
        lyric_margin_r=120,
        lyric_font_size=46,
        top_capsule_y=48,
        story_canvas_height=702,
        layout_mode="split_stage",
    ),
    "3:4": CanvasPreset(
        aspect_ratio="3:4",
        width=1080,
        height=1440,
        polaroid=PolaroidLayout(
            card_x=56,
            card_y=964,
            card_w=276,
            card_h=318,
            pad_x=14,
            pad_top=14,
            pad_bottom=56,
            shadow_offset=14,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=56, card_y=964, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=668, card_y=964, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=378, card_y=964, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=370, card_y=960, scale=1.04),
        },
        lyric_margin_v=76,
        lyric_margin_l=76,
        lyric_margin_r=76,
        lyric_font_size=44,
        top_capsule_y=72,
        story_canvas_height=936,
        layout_mode="split_stage",
    ),
    "4:3": CanvasPreset(
        aspect_ratio="4:3",
        width=1440,
        height=1080,
        polaroid=PolaroidLayout(
            card_x=72,
            card_y=732,
            card_w=264,
            card_h=308,
            pad_x=14,
            pad_top=14,
            pad_bottom=58,
            shadow_offset=14,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=72, card_y=732, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=1024, card_y=732, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=564, card_y=732, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=558, card_y=728, scale=1.04),
        },
        lyric_margin_v=48,
        lyric_margin_l=380,
        lyric_margin_r=96,
        lyric_font_size=45,
        top_capsule_y=48,
        story_canvas_height=702,
        layout_mode="split_stage",
    ),
}


def get_canvas_preset(
    aspect_ratio: AspectRatioLiteral,
    *,
    layout_mode: LayoutModeLiteral | Literal["classic"] | None = None,
) -> CanvasPreset:
    if aspect_ratio not in CANVAS_PRESETS:
        raise ValueError(f"不支持的画幅预设: {aspect_ratio}，可选: {list(CANVAS_PRESETS)}")
    if layout_mode == "corner_pip":
        return CORNER_PIP_PRESETS[aspect_ratio]
    if layout_mode == "split_stage":
        return SPLIT_STAGE_PRESETS[aspect_ratio]
    return CANVAS_PRESETS[aspect_ratio]
