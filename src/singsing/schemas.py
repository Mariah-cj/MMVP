"""project.json 核心数据模型（全系统唯一事实来源）。

4 层独立解耦设计：
- Layer 1（故事背景层）：shots[] 驱动 2.5D/I2V、快速 Bloom、暖金光尘
- Layer 2（独立歌手相框复合层）：singer + 每个 Shot 的 frame_position 动态调度
- Layer 3（全局质感胶水层）：style 控制纸纹、暖杏色调、顶部胶囊、暗角
- Layer 4（歌词与原声层）：lyrics + audio_path（与歌手视频严丝合缝零漂移）
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class CameraMotion(str, Enum):
    """2.5D 治愈系缓慢运镜类型。"""

    ZOOM_IN = "zoom_in"
    ZOOM_OUT = "zoom_out"
    PAN_LEFT = "pan_left"
    PAN_RIGHT = "pan_right"
    PAN_UP = "pan_up"
    STATIC = "static"


class VisualMode(str, Enum):
    """镜头画面驱动模式（Level 5 预留 I2V 扩展位）。"""

    KEN_BURNS = "ken_burns"
    I2V_CLIP = "i2v_clip"


class FramePosition(str, Enum):
    """分镜级独立歌手相框复合图层的位置槽位。"""

    BOTTOM_LEFT = "bottom_left"  # 左下黄金区（经典主歌位）
    BOTTOM_RIGHT = "bottom_right"  # 右下安全区（让位左侧故事主体）
    BOTTOM_CENTER = "bottom_center"  # 下方居中位（倾诉聚焦）
    CENTER_FOCUS = "center_focus"  # 副歌居中放大特写
    HIDDEN = "hidden"  # 纯故事空镜（平滑淡出隐藏）


class WordTiming(BaseModel):
    """逐字时间戳（Level 2 歌词强制对齐填充）。"""

    word: str
    start: float = Field(..., ge=0.0)
    end: float = Field(..., ge=0.0)


class LyricLine(BaseModel):
    """单句歌词时间轴。"""

    index: int = Field(..., ge=0)
    start: float = Field(..., ge=0.0, description="起始时间（秒）")
    end: float = Field(..., ge=0.0, description="结束时间（秒）")
    text: str = Field(..., min_length=1, description="歌词正文")
    words: list[WordTiming] = Field(default_factory=list, description="可选逐字对齐结果")

    @model_validator(mode="after")
    def validate_times(self) -> "LyricLine":
        if self.end <= self.start:
            raise ValueError(f"歌词结束时间 ({self.end}) 必须大于起始时间 ({self.start})")
        return self


class Shot(BaseModel):
    """单个故事分镜（通常对应 4~8 秒的一个乐句）。"""

    id: str = Field(..., description="分镜唯一编号，如 shot_01")
    start: float = Field(..., ge=0.0, description="分镜起始时间（秒）")
    end: float = Field(..., ge=0.0, description="分镜结束时间（秒）")
    lyric_text: str = Field(default="", description="该分镜覆盖的歌词内容")
    scene_description_zh: str = Field(default="", description="中文分镜画面描述（供人工审阅）")
    prompt_en: str = Field(default="", description="ComfyUI 英文生图提示词（Level 3 填充）")
    mood_color: str = Field(default="#F4C98E", description="本镜主氛围色（十六进制）")
    camera_motion: CameraMotion = Field(default=CameraMotion.ZOOM_IN)
    visual_mode: VisualMode = Field(default=VisualMode.KEN_BURNS)
    frame_position: FramePosition = Field(
        default=FramePosition.BOTTOM_LEFT,
        description="本分镜中独立歌手相框复合图层的位置槽位（支持换位与隐藏）",
    )
    image_path: str | None = Field(default=None, description="相对工程目录的分镜原画路径")
    video_path: str | None = Field(default=None, description="相对工程目录的 I2V 动态视频路径")
    seed: int | None = Field(default=None, description="固定随机种子，便于复现或单镜重抽")

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)

    @model_validator(mode="after")
    def validate_times(self) -> "Shot":
        if self.end <= self.start:
            raise ValueError(f"分镜 {self.id} 的结束时间 ({self.end}) 必须大于起始时间 ({self.start})")
        return self


class SingerConfig(BaseModel):
    """虚拟歌手独立图层配置（source_video 与 driven_video 均为 None 时自动显示空白磨砂占位）。"""

    source_video: str | None = Field(default=None, description="已裁成 1:1 或原始自拍唱歌视频（相对路径）")
    avatar_image: str | None = Field(default=None, description="定稿的固定日系手绘虚拟形象（Level 4）")
    driven_video: str | None = Field(default=None, description="同步虚拟人像动作视频（优先于 source_video）")
    clip_start: float = Field(default=0.0, ge=0.0, description="歌手视频同步起播偏移（秒），确保与音频零漂移")
    polaroid_caption: str = Field(default="♪ 我记得", description="拍立得相框底部手写小字")
    top_capsule_text: str | None = Field(default="♪ 我记得", description="顶部极简半透明曲名胶囊文字")


class StyleConfig(BaseModel):
    """日系治愈手绘全局风格与零显存氛围叠层参数。"""

    style_name: str = Field(default="japanese_healing_watercolor")

    # 独立歌手相框复合图层参数（系列 02）
    show_polaroid: bool = Field(default=True, description="是否启用独立歌手拍立得相框图层")
    show_vinyl: bool = Field(default=True, description="是否在拍立得右侧探出半张黑胶唱片")
    vinyl_spin_rpm: float = Field(default=2.8, ge=0.0, le=15.0, description="黑胶唱片缓慢旋转速度（RPM，0 静止）")
    show_top_capsule: bool = Field(default=True, description="是否在顶部安全区下方显示极简曲名胶囊")
    polaroid_tilt_deg: float = Field(default=-2.2, ge=-8.0, le=8.0, description="拍立得手账微倾角（负值逆时针）")
    frame_fade_sec: float = Field(default=0.45, ge=0.0, le=1.5, description="相框跨分镜换位或显隐时的淡入淡出时长（秒）")
    frame_float_px: float = Field(default=4.0, ge=0.0, le=16.0, description="相框柔和呼吸悬浮振幅（像素，0 为静止）")

    # 2.5D 运镜与转场节奏（系列 04）
    ken_burns_zoom: float = Field(default=0.04, ge=0.0, le=0.15, description="2.5D 推拉幅度（推荐 0.035~0.045）")
    crossfade_sec: float = Field(default=0.85, ge=0.0, le=2.0, description="分镜间柔和溶解转场时长（秒）")

    # 色彩、快速 Bloom 与暖金光尘氛围（系列 04）
    paper_texture_opacity: float = Field(default=0.13, ge=0.0, le=0.5, description="全局水彩纸纹正片叠底透明度")
    warmth: float = Field(default=0.045, ge=-0.3, le=0.3, description="全局暖杏色调微调强度")
    bottom_gradient_alpha: int = Field(default=96, ge=0, le=200, description="底部暖棕渐变遮罩峰值透明度")
    bloom_opacity: float = Field(default=0.16, ge=0.0, le=0.5, description="柔光 Bloom 叠加透明度（1/4 分辨率加速）")
    bloom_sigma: float = Field(default=18.0, ge=2.0, le=48.0, description="Bloom 等效高斯模糊半径")
    dust_opacity: float = Field(default=0.32, ge=0.0, le=0.7, description="循环暖金光尘粒子叠加透明度")
    vignette: bool = Field(default=True, description="是否开启轻柔暗角")

    # 呼吸感真衬线/手写 ASS 字幕参数（系列 03）
    font_name: str = Field(default="STSong", description="ASS 字幕静态字体名（STSong / STKaiti）")
    font_size: int | None = Field(default=None, description="覆盖默认字号（None 则使用画布预设）")
    lyric_spacing: int = Field(default=6, ge=0, le=20, description="歌词宽字距（像素）")
    lyric_blur: float = Field(default=1.2, ge=0.0, le=4.0, description="歌词柔和微光羽化半径")
    lyric_fade_ms: int = Field(default=480, ge=0, le=1200, description="歌词呼吸感淡入淡出时长（毫秒）")


class Project(BaseModel):
    """单首翻唱作品的完整工程文件（映射为 project.json）。"""

    version: str = Field(default="1.2")
    title: str = Field(..., description="歌曲/作品标题")
    artist: str = Field(default="", description="原唱或翻唱署名")
    story_concept: str = Field(default="", description="创作者想表达的故事与情绪构思")
    aspect_ratio: Literal["9:16", "16:9"] = Field(default="9:16")
    fps: int = Field(default=30, ge=24, le=60)
    duration: float = Field(..., gt=0.0, description="作品总时长（秒）")
    audio_path: str = Field(..., description="最终成片保留的高质量音频/视频源路径（相对工程目录）")
    singer: SingerConfig = Field(default_factory=SingerConfig)
    style: StyleConfig = Field(default_factory=StyleConfig)
    lyrics: list[LyricLine] = Field(default_factory=list)
    shots: list[Shot] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path | str) -> "Project":
        file_path = Path(path)
        return cls.model_validate_json(file_path.read_text(encoding="utf-8"))

    def save(self, path: Path | str) -> Path:
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(
            self.model_dump_json(indent=2, exclude_none=False),
            encoding="utf-8",
        )
        return file_path
