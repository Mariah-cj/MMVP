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

    STAGE_CENTER = "stage_center"  # 无框沉浸大特写（空白开场/独白聚焦神态，随后转场入框）
    BOTTOM_LEFT = "bottom_left"  # 左下黄金区（经典主歌位）
    BOTTOM_RIGHT = "bottom_right"  # 右下安全区（让位左侧故事主体）
    BOTTOM_CENTER = "bottom_center"  # 下方居中位（倾诉聚焦）
    TOP_LEFT = "top_left"  # 左上角精致画中画（避开中下主体与字幕）
    TOP_RIGHT = "top_right"  # 右上角精致画中画（避开中下主体与字幕）
    CENTER_FOCUS = "center_focus"  # 副歌居中放大特写（含拍立得相框）
    HIDDEN = "hidden"  # 纯故事空镜（平滑淡出隐藏）


class ShotTransitionType(str, Enum):
    """分镜间与入框转场方式（由全片分镜编排控制）。"""

    AUTO = "auto"
    CROSSFADE = "crossfade"
    CONTINUOUS_ZOOM_SLIDE = "continuous_zoom_slide"
    CUT = "cut"


class ShotOrchestrationOverride(BaseModel):
    """单镜编排覆写参数（优先级高于段落规则与 AI 自动决策）。"""

    shot_id: str = Field(..., min_length=1, description="目标分镜 ID")
    frame_position: FramePosition | None = Field(default=None, description="覆写的相框槽位")
    camera_motion: CameraMotion | None = Field(default=None, description="覆写的运镜方式")
    transition: ShotTransitionType | None = Field(default=None, description="覆写的转场方式")


class SectionOrchestrationRule(BaseModel):
    """段落级批量编排规则（例如副歌统一 center_focus + zoom_in）。"""

    name: str = Field(..., min_length=1, description="段落名称，如 主歌/副歌/尾声")
    shot_ids: list[str] = Field(default_factory=list, description="覆盖的分镜 ID 列表")
    frame_position: FramePosition | None = Field(default=None, description="段落统一相框槽位")
    camera_motion: CameraMotion | None = Field(default=None, description="段落统一运镜方式")
    transition: ShotTransitionType | None = Field(default=None, description="段落统一转场方式")


class OrchestrationConfig(BaseModel):
    """全片分镜编排层（AI 自动决策为默认基线，保留用户节点与段落覆写）。"""

    strategy: Literal["ai_auto", "manual_override"] = Field(
        default="ai_auto",
        description="编排策略：ai_auto 为 AI 自动决策，manual_override 为含用户手动覆写",
    )
    shot_overrides: dict[str, ShotOrchestrationOverride] = Field(
        default_factory=dict,
        description="按 shot_id 存储的逐镜覆写规则",
    )
    section_rules: list[SectionOrchestrationRule] = Field(
        default_factory=list,
        description="段落级批量编排规则列表",
    )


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
    prompt_en: str = Field(default="", description="生图英文提示词（后端自动派生，不暴露给前端输入框）")
    mood_color: str = Field(default="#F4C98E", description="本镜主氛围色（十六进制）")
    camera_motion: CameraMotion = Field(default=CameraMotion.ZOOM_IN)
    visual_mode: VisualMode = Field(default=VisualMode.KEN_BURNS)
    frame_position: FramePosition = Field(
        default=FramePosition.BOTTOM_LEFT,
        description="本分镜中独立歌手相框复合图层的位置槽位（由全片编排控制）",
    )
    transition: ShotTransitionType = Field(
        default=ShotTransitionType.AUTO,
        description="本分镜衔接转场模式（由全片编排控制）",
    )
    image_path: str | None = Field(default=None, description="相对工程目录的分镜原画路径")
    video_path: str | None = Field(default=None, description="相对工程目录的 I2V 动态视频路径")
    i2v_prompt: str = Field(default="", description="动态短片模式（i2v_clip）下的局部运动提示词")
    seed: int | None = Field(default=None, description="固定随机种子，便于复现或单镜重抽")
    locked: bool = Field(default=False, description="是否锁定本镜画面，防止批量重绘时被覆盖")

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
    side_by_side_video: str | None = Field(default=None, description="真人 vs 虚拟人物左右同屏对比核验视频相对路径")
    clip_start: float = Field(default=0.0, ge=0.0, description="歌手视频同步起播偏移（秒），确保与音频零漂移")
    lip_amplitude: float = Field(default=1.0, ge=0.3, le=2.0, description="创作者可调口型开合幅度倍率")
    expression_amplitude: float = Field(default=1.25, ge=0.3, le=2.0, description="创作者可调面部表情生动幅度倍率")
    eye_blink_amplitude: float = Field(default=1.0, ge=0.0, le=2.0, description="创作者可调眨眼与眉眼幅度倍率")
    head_motion_amplitude: float = Field(default=1.0, ge=0.0, le=2.0, description="创作者可调头动与帽饰摆动幅度倍率")
    polaroid_caption: str = Field(default="♪ 我记得", description="拍立得相框底部手写小字")
    top_capsule_text: str | None = Field(default="♪ 我记得", description="顶部极简半透明曲名胶囊文字")


class StyleConfig(BaseModel):
    """日系治愈手绘全局风格与零显存氛围叠层参数。"""

    style_name: str = Field(default="japanese_healing_watercolor")

    # 独立歌手相框复合图层参数（系列 02）
    layout_mode: Literal["corner_pip", "split_stage"] = Field(
        default="corner_pip",
        description="画面防遮挡构图预设：corner_pip 为角落精致画中画（默认不遮挡画面中央），split_stage 为上下分屏零遮挡",
    )
    frame_position_override: Literal[
        "auto",
        "bottom_left",
        "bottom_right",
        "bottom_center",
        "top_left",
        "top_right",
        "hidden",
    ] = Field(
        default="auto",
        description="工作台快捷人物相框位置覆盖（auto 沿用各镜动态编排，其余锁定至指定位置或隐藏）",
    )
    frame_scale: float = Field(default=1.0, ge=0.6, le=1.35, description="人物相框全局缩放倍率")
    frame_offset_x: int = Field(default=0, ge=-240, le=240, description="人物相框水平精细偏移（像素）")
    frame_offset_y: int = Field(default=0, ge=-240, le=240, description="人物相框垂直精细偏移（像素）")
    show_polaroid: bool = Field(default=True, description="是否启用独立歌手拍立得相框图层")
    show_vinyl: bool = Field(default=True, description="是否在拍立得右侧探出半张黑胶唱片")
    vinyl_spin_rpm: float = Field(default=2.8, ge=0.0, le=15.0, description="黑胶唱片缓慢旋转速度（RPM，0 静止）")
    show_top_capsule: bool = Field(default=True, description="是否在顶部安全区下方显示极简曲名胶囊")
    polaroid_tilt_deg: float = Field(default=-2.2, ge=-8.0, le=8.0, description="拍立得手账微倾角（负值逆时针）")
    frame_fade_sec: float = Field(default=0.45, ge=0.0, le=1.5, description="相框跨分镜换位或显隐时的淡入淡出时长（秒）")
    frame_float_px: float = Field(default=4.0, ge=0.0, le=16.0, description="相框柔和呼吸悬浮振幅（像素，0 为静止）")
    stage_to_frame_transition: Literal["continuous_zoom_slide", "crossfade"] = Field(
        default="continuous_zoom_slide",
        description="无框开场特写进入首个拍立得相框的转场模式",
    )
    stage_transition_sec: float = Field(default=0.75, ge=0.2, le=1.5, description="连续缩放位移入框过渡时长（秒）")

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


class PipelineState(BaseModel):
    """单向四阶段工作流门禁状态（前一步保存后才解锁下一步）。"""

    stage1_saved: bool = Field(default=False, description="步骤1：故事/氛围与素材已保存")
    stage2_saved: bool = Field(default=False, description="步骤2：虚拟歌手调节已保存")
    stage3_saved: bool = Field(default=False, description="步骤3：分镜故事板已确认保存")
    stage4_rendered: bool = Field(default=False, description="步骤4：预览成片及动态短片已生成（解锁导出）")


class Project(BaseModel):
    """单首翻唱作品的完整工程文件（映射为 project.json）。"""

    version: str = Field(default="1.2")
    title: str = Field(default="", description="歌曲/作品标题")
    artist: str = Field(default="", description="原唱或翻唱署名")
    story_concept: str = Field(default="", description="创作者想表达的故事/氛围与情绪构思")
    character_card_zh: str = Field(default="", description="全局固定角色外观卡（中文描述）")
    lyrics_raw_text: str = Field(default="", description="创作者输入的原始歌词文本或时间轴内容")
    raw_media_path: str | None = Field(default=None, description="上传的原始演唱视频或音频相对路径")
    reference_image_path: str | None = Field(default=None, description="主角外观参考图相对路径（兼容角色设计工具落盘注入）")
    reference_strength: float = Field(default=0.45, ge=0.0, le=1.0, description="主角外观参考控制强度")
    virtual_module_enabled: bool = Field(default=True, description="全局启用虚拟人物模块开关（关闭时进入纯实拍模式）")
    selected_avatar_path: str | None = Field(default=None, description="已选择的虚拟人物定稿图路径（来自角色设计列表）")
    orchestration: OrchestrationConfig = Field(default_factory=OrchestrationConfig, description="全片分镜槽位、运镜与转场编排层")
    pipeline_state: PipelineState = Field(default_factory=PipelineState, description="单向流水线阶段门禁状态")
    aspect_ratio: Literal["9:16", "16:9", "3:4", "4:3"] = Field(default="9:16")
    fps: int = Field(default=30, ge=24, le=60)
    duration: float = Field(default=0.0, ge=0.0, description="作品总时长（秒）")
    audio_path: str = Field(default="", description="最终成片保留的高质量音频/视频源路径（相对工程目录）")
    singer: SingerConfig = Field(default_factory=SingerConfig)
    style: StyleConfig = Field(default_factory=StyleConfig)
    lyrics: list[LyricLine] = Field(default_factory=list)
    shots: list[Shot] = Field(default_factory=list)

    @classmethod
    def create_blank(cls) -> "Project":
        """构造用于空白工作台启动的干净工程。"""
        return cls(
            title="",
            artist="",
            story_concept="",
            character_card_zh="",
            lyrics_raw_text="",
            raw_media_path=None,
            virtual_module_enabled=True,
            selected_avatar_path=None,
            aspect_ratio="9:16",
            duration=0.0,
            audio_path="",
            singer=SingerConfig(polaroid_caption="", top_capsule_text=""),
            pipeline_state=PipelineState(),
            lyrics=[],
            shots=[],
        )

    def resolve_shot_orchestration(self, shot: Shot) -> tuple[FramePosition, CameraMotion, ShotTransitionType]:
        """按「单镜覆写 > 段落批量规则 > 镜头默认」解析最终槽位、运镜与转场。"""
        frame_pos = shot.frame_position
        cam_motion = shot.camera_motion
        transition = shot.transition

        for rule in self.orchestration.section_rules:
            if shot.id in rule.shot_ids:
                if rule.frame_position is not None:
                    frame_pos = rule.frame_position
                if rule.camera_motion is not None:
                    cam_motion = rule.camera_motion
                if rule.transition is not None:
                    transition = rule.transition

        override = self.orchestration.shot_overrides.get(shot.id)
        if override is not None:
            if override.frame_position is not None:
                frame_pos = override.frame_position
            if override.camera_motion is not None:
                cam_motion = override.camera_motion
            if override.transition is not None:
                transition = override.transition

        return frame_pos, cam_motion, transition

    def apply_orchestration_to_shots(self) -> None:
        """将全片分镜编排层中的段落规则与单镜覆写同步回 shots[]。"""
        for shot in self.shots:
            frame_pos, cam_motion, transition = self.resolve_shot_orchestration(shot)
            shot.frame_position = frame_pos
            shot.camera_motion = cam_motion
            shot.transition = transition

    def reorder_shots(self, ordered_shot_ids: list[str]) -> list[Shot]:
        """按指定顺序重排 shots[]，保留各自原时长并连续重算 start/end 时间戳。"""
        if not self.shots:
            if ordered_shot_ids:
                raise ValueError("当前工程暂无可重排的分镜。")
            return []
        existing_map = {s.id: s for s in self.shots}
        if len(ordered_shot_ids) != len(self.shots) or set(ordered_shot_ids) != set(existing_map.keys()):
            raise ValueError("重排后的分镜列表必须与现有分镜 ID 集合完全一致且无重复。")

        cursor = min(s.start for s in self.shots)
        reordered: list[Shot] = []
        for sid in ordered_shot_ids:
            shot = existing_map[sid]
            dur = max(0.2, shot.end - shot.start)
            new_start = round(cursor, 3)
            new_end = round(new_start + dur, 3)
            shot.start = new_start
            shot.end = new_end
            cursor = new_end
            reordered.append(shot)
        self.shots = reordered
        return self.shots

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
