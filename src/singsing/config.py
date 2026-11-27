"""画布预设、平台安全区与分镜级动态相框槽位配置（9:16 竖屏与 16:9 横屏）。

关键安全区实测（9:16 @ 1080x1920）：
- 顶部状态栏/标题区：y = 0 ~ 130
- 故事核心构图留白：y = 180 ~ 920（上方 45%+ 留给水彩天空/云海/星河）
- 拍立得精确内视窗：308 × 308 px（标准 1:1 正方形；16:9 为 288 × 288 同样 1:1）
- 支持 5 种分镜级相框槽位（独立复合图层动态调度）：
  * bottom_left   : 左下黄金区 (56, 924)
  * bottom_right  : 右下安全区 (508, 924)（右探黑胶仍严守 x <= 950，不撞点赞栏）
  * bottom_center : 下方居中位 (342, 924)
  * center_focus  : 副歌居中放大特写 (310, 610, scale=1.18)
  * hidden        : 纯故事意境空镜（平滑淡出隐藏）
- 歌词安全呼吸带：lyric_margin_v = 405（基线 y ≈ 1515），MarginL = 88, MarginR = 130
"""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
from pathlib import Path
from typing import Literal

AspectRatioLiteral = Literal["9:16", "16:9"]
FramePositionLiteral = Literal["bottom_left", "bottom_right", "bottom_center", "center_focus", "hidden"]

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = REPO_ROOT / "assets"
TEXTURES_DIR = ASSETS_DIR / "textures"
FONTS_DIR = ASSETS_DIR / "fonts"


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

    def get_frame_slot(self, position: str) -> FrameSlotPreset | None:
        if position == "hidden":
            return None
        return self.frame_slots.get(position, self.frame_slots["bottom_left"])


CANVAS_PRESETS: dict[AspectRatioLiteral, CanvasPreset] = {
    "9:16": CanvasPreset(
        aspect_ratio="9:16",
        width=1080,
        height=1920,
        polaroid=PolaroidLayout(
            card_x=56,
            card_y=924,
            card_w=348,
            card_h=430,
            pad_x=20,
            pad_top=22,
            pad_bottom=100,
            shadow_offset=18,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=56, card_y=924, scale=1.0),
            # 右探黑胶边缘约 +98px，508+348+98 = 954，安全避让抖音/Shorts 右侧按钮栏
            "bottom_right": FrameSlotPreset(card_x=504, card_y=924, scale=1.0),
            # 含右探黑胶的视觉整体居中，底边仍稳居 1354（歌词 1515 上方）
            "bottom_center": FrameSlotPreset(card_x=330, card_y=924, scale=1.0),
            # 副歌深情特写：放大 1.18 倍并抬升至视觉中央黄金区
            "center_focus": FrameSlotPreset(card_x=304, card_y=590, scale=1.18),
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
            card_x=72,
            card_y=540,
            card_w=324,
            card_h=402,
            pad_x=18,
            pad_top=20,
            pad_bottom=94,
            shadow_offset=16,
        ),
        frame_slots={
            "bottom_left": FrameSlotPreset(card_x=72, card_y=540, scale=1.0),
            "bottom_right": FrameSlotPreset(card_x=1410, card_y=540, scale=1.0),
            "bottom_center": FrameSlotPreset(card_x=760, card_y=540, scale=1.0),
            "center_focus": FrameSlotPreset(card_x=730, card_y=250, scale=1.18),
        },
        lyric_margin_v=88,
        lyric_margin_l=120,
        lyric_margin_r=120,
        lyric_font_size=50,
        top_capsule_y=64,
    ),
}


def get_canvas_preset(aspect_ratio: AspectRatioLiteral) -> CanvasPreset:
    if aspect_ratio not in CANVAS_PRESETS:
        raise ValueError(f"不支持的画幅预设: {aspect_ratio}，可选: {list(CANVAS_PRESETS)}")
    return CANVAS_PRESETS[aspect_ratio]
