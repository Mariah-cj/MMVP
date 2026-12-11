"""Singsing 本地翻唱视频自动化创作工作台后端（FastAPI）。

安全与架构约束：
1. 默认且仅监听 127.0.0.1 本机回环地址，严防局域网越权访问创作者私有素材；
2. 任意 API 响应与任务日志严禁回显 API Key 原文或宿主私人绝对路径；
3. 全局 GPU 单并发互斥锁，严格防止 8GB 显存单卡溢出；
4. 单向四阶段流水线门禁与隔离工作区（支持空白启停与一键填充默认样例）。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
import random
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import quote

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field

from singsing.agent import AgentCheckpoint, AgentOrchestrator
from singsing.audio import extract_master_audio, parse_lyrics_input, probe_media_duration, split_lyrics_into_shots
from singsing.config import AspectRatioLiteral, get_avatars_dir, get_character_designer_url
from singsing.director import direct_project_storyboard, expand_creative_prompt, translate_zh_to_prompt_en
from singsing.engines import (
    AvatarDrivePreset,
    LivePortraitOptions,
    ShotLockedError,
    drive_avatar,
    generate_i2v_clips,
    generate_story_images,
    get_default_avatar_path,
)
from singsing.engines.story import generate_blank_watercolor_backdrop
from singsing.export import export_jianying_draft
from singsing.llm_policy import (
    DASHSCOPE_FREE_TEXT_MODELS,
    FreeModelPolicyError,
    ZHIPU_FREE_IMAGE_MODELS,
    ZHIPU_FREE_TEXT_MODELS,
    ZHIPU_FREE_VIDEO_MODELS,
    is_strict_free_mode,
)
from singsing.prep.singer import prepare_singer_clip
from singsing.render.compositor import render_project
from singsing.schemas import (
    CameraMotion,
    FramePosition,
    LyricLine,
    OrchestrationConfig,
    PipelineState,
    Project,
    SectionOrchestrationRule,
    Shot,
    ShotOrchestrationOverride,
    SingerConfig,
    VisualMode,
)

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"
BUILTIN_AVATAR_ID = "builtin:ggbond_classic_early"
BUILTIN_AVATAR_FILENAME = "__builtin__ggbond_classic_early.png"
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
ALLOWED_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg"}
ALLOWED_MEDIA_EXTS = ALLOWED_VIDEO_EXTS | ALLOWED_AUDIO_EXTS
ALLOWED_LYRICS_EXTS = {".txt", ".lrc", ".srt", ".vtt"}
MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_MEDIA_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB
MAX_LYRICS_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB


class DemoModeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class Stage1SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    story_concept: str = ""
    character_card_zh: str = ""
    lyrics_text: str | None = None
    offline: bool = False


class Stage2SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lip_amplitude: float = Field(default=1.0, ge=0.3, le=2.0)
    expression_amplitude: float = Field(default=1.25, ge=0.3, le=2.0)
    eye_blink_amplitude: float = Field(default=1.0, ge=0.0, le=2.0)
    head_motion_amplitude: float = Field(default=1.0, ge=0.0, le=2.0)
    stage_to_frame_transition: Literal["continuous_zoom_slide", "crossfade"] = "continuous_zoom_slide"
    selected_avatar_path: str | None = None


class LyricsTextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=200000)


class ProjectPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    story_concept: str | None = None
    character_card_zh: str | None = None
    lyrics_raw_text: str | None = None
    aspect_ratio: AspectRatioLiteral | None = None
    layout_mode: Literal["corner_pip", "split_stage"] | None = None
    frame_position_override: Literal[
        "auto",
        "bottom_left",
        "bottom_right",
        "bottom_center",
        "top_left",
        "top_right",
        "hidden",
    ] | None = None
    frame_scale: float | None = Field(default=None, ge=0.6, le=1.35)
    frame_offset_x: int | None = Field(default=None, ge=-240, le=240)
    frame_offset_y: int | None = Field(default=None, ge=-240, le=240)
    show_vinyl: bool | None = None
    reference_strength: float | None = Field(default=None, ge=0.0, le=1.0)
    virtual_module_enabled: bool | None = None
    selected_avatar_path: str | None = None
    lip_amplitude: float | None = Field(default=None, ge=0.3, le=2.0)
    expression_amplitude: float | None = Field(default=None, ge=0.3, le=2.0)
    eye_blink_amplitude: float | None = Field(default=None, ge=0.0, le=2.0)
    head_motion_amplitude: float | None = Field(default=None, ge=0.0, le=2.0)
    stage_to_frame_transition: Literal["continuous_zoom_slide", "crossfade"] | None = None


class ShotCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lyric_text: str = ""
    scene_description_zh: str = "温暖水彩叙事新分镜画面"
    duration: float = Field(default=4.0, gt=0.2, le=60.0)
    visual_mode: VisualMode = VisualMode.KEN_BURNS


class ShotPatchRequest(BaseModel):
    """分镜卡片允许更新歌词、起止时间、中文文案、I2V 开关/提示词、锁定与种子；禁止写入槽位、运镜、转场与英文提示词。"""

    model_config = ConfigDict(extra="forbid")

    lyric_text: str | None = None
    start: float | None = Field(default=None, ge=0.0)
    end: float | None = Field(default=None, gt=0.0)
    scene_description_zh: str | None = None
    i2v_prompt: str | None = None
    visual_mode: VisualMode | None = None
    locked: bool | None = None
    seed: int | None = None


class ExpandPromptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: Literal["story", "char"]
    text: str = Field(..., min_length=1, max_length=2000)
    offline: bool = False


class OrchestrationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: Literal["ai_auto", "manual_override"] | None = None
    shot_overrides: dict[str, ShotOrchestrationOverride] | None = None
    section_rules: list[SectionOrchestrationRule] | None = None


class ShotReorderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_ids: list[str] = Field(..., min_length=1)


class RerollRequest(BaseModel):
    backend: Literal["auto", "local", "zhipu", "comfyui"] = "auto"
    seed: int | None = None


class DirectActionRequest(BaseModel):
    offline: bool = False


class I2VActionRequest(BaseModel):
    shot_ids: list[str] | None = None
    force: bool = False


class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=4000)
    offline: bool = False


class AgentConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offline: bool = False
    visual_backend: Literal["auto", "local", "zhipu", "comfyui"] = "auto"


@dataclass
class TaskState:
    status: Literal["idle", "running", "succeeded", "failed", "cancelled"] = "idle"
    task_name: str = ""
    action_key: str = ""
    progress: int = 0
    step_detail: str = ""
    message: str = "就绪"
    error_code: str = ""
    logs: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)
    last_result: dict[str, Any] = field(default_factory=dict)


def _policy_status_payload() -> dict[str, Any]:
    load_dotenv(override=False)
    return {
        "strict_free_models": is_strict_free_mode(),
        "zhipu_configured": bool(os.environ.get("ZHIPU_API_KEY", "").strip()),
        "dashscope_configured": bool(os.environ.get("DASHSCOPE_API_KEY", "").strip()),
        "allowed_models": {
            "text": list(ZHIPU_FREE_TEXT_MODELS) + list(DASHSCOPE_FREE_TEXT_MODELS),
            "image": list(ZHIPU_FREE_IMAGE_MODELS),
            "video": list(ZHIPU_FREE_VIDEO_MODELS),
        },
    }


def _registry_path() -> Path:
    return get_avatars_dir().resolve() / "characters.json"


def _load_avatar_registry() -> dict[str, dict[str, Any]]:
    reg_file = _registry_path()
    if not reg_file.exists():
        return {}
    try:
        raw = json.loads(reg_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_avatar_registry(reg: dict[str, dict[str, Any]]) -> None:
    reg_file = _registry_path()
    reg_file.parent.mkdir(parents=True, exist_ok=True)
    reg_file.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")


def _generate_placeholder_avatar_png(dst: Path, name: str) -> None:
    """当用户新建角色未附带图片时，生成干净暖手绘头像占位 PNG。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (512, 512), (247, 239, 224))
    draw = ImageDraw.Draw(img)
    draw.ellipse((86, 86, 426, 426), fill=(238, 211, 182), outline=(184, 106, 55), width=8)
    draw.ellipse((196, 178, 316, 298), fill=(252, 232, 214))
    draw.arc((156, 286, 356, 396), start=190, end=350, fill=(184, 106, 55), width=8)
    img.save(dst, format="PNG")


def _list_available_avatars() -> list[dict[str, Any]]:
    """扫描工作区角色资产目录与元数据，并返回受保护的内置样例角色。"""
    items: list[dict[str, Any]] = []
    avatars_dir = get_avatars_dir().resolve()
    registry = _load_avatar_registry()

    default_avatar = get_default_avatar_path()
    default_resolved = default_avatar.resolve() if default_avatar.exists() else None
    if default_avatar.exists():
        items.append(
            {
                "id": BUILTIN_AVATAR_ID,
                "name": "猪猪侠（样例角色）",
                "description_zh": "早期经典红虎头连帽小猪形象，适合趣味翻唱样例体验",
                "path": BUILTIN_AVATAR_ID,
                "url": f"/api/avatars/file/{BUILTIN_AVATAR_FILENAME}",
                "builtin": True,
            }
        )

    if avatars_dir.exists() and avatars_dir.is_dir():
        found = [
            p
            for p in avatars_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in ALLOWED_IMAGE_EXTS
            and (default_resolved is None or p.resolve() != default_resolved)
        ]
        found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in found:
            meta = registry.get(p.name, {})
            items.append(
                {
                    "id": p.name,
                    "name": str(meta.get("name") or p.stem),
                    "description_zh": str(meta.get("description_zh") or ""),
                    "path": p.name,
                    "url": f"/api/avatars/file/{p.name}",
                    "builtin": False,
                }
            )
    return items


def _resolve_avatar_file(project: Project, proj_dir: Path) -> Path:
    """将 selected_avatar_path / avatar_image 安全解析为本地可用角色图像路径。"""
    sel = (project.selected_avatar_path or "").strip()
    if sel and sel != BUILTIN_AVATAR_ID:
        avatars_dir = get_avatars_dir().resolve()
        cand = (avatars_dir / sel).resolve()
        try:
            cand.relative_to(avatars_dir)
            if cand.exists() and cand.is_file():
                return cand
        except ValueError:
            pass
        proj_cand = (proj_dir / sel).resolve()
        try:
            proj_cand.relative_to(proj_dir)
            if proj_cand.exists() and proj_cand.is_file():
                return proj_cand
        except ValueError:
            pass

    if project.singer.avatar_image:
        av = (proj_dir / project.singer.avatar_image).resolve()
        try:
            av.relative_to(proj_dir)
            if av.exists() and av.is_file():
                return av
        except ValueError:
            pass
    return get_default_avatar_path()


def _parse_and_assign_lyrics(project: Project, raw_text: str) -> int:
    """解析 LRC/SRT/VTT 或纯文本歌词，并在缺少时间轴时均匀分布到工程时长。"""
    project.lyrics_raw_text = raw_text
    if not raw_text.strip():
        project.lyrics = []
        return 0

    lines, pre_timed = parse_lyrics_input(
        lyrics_text=raw_text,
        total_duration=(project.duration if project.duration > 0 else None),
    )
    if pre_timed:
        project.lyrics = pre_timed
        if project.duration <= 0.0:
            project.duration = max(p.end for p in pre_timed)
        return len(pre_timed)

    if not lines:
        project.lyrics = []
        return 0

    total_dur = project.duration if project.duration > 0 else max(8.0, round(len(lines) * 4.0, 2))
    if project.duration <= 0:
        project.duration = total_dur
    step = total_dur / len(lines)
    timed_out: list[LyricLine] = []
    for idx, line in enumerate(lines):
        t0 = round(idx * step, 3)
        t1 = round(min(total_dur, (idx + 1) * step), 3)
        if t1 <= t0:
            t1 = round(t0 + 0.4, 3)
        timed_out.append(LyricLine(index=idx, start=t0, end=t1, text=line))
    project.lyrics = timed_out
    return len(timed_out)


def _ensure_project_shots_from_stage1(project: Project, proj_dir: Path, *, offline: bool) -> None:
    """从零生成初始分镜骨架并运行 AI 导演（若已有分镜则尊重现有分镜）。"""
    if not project.shots:
        total_dur = max(project.duration, 8.0)
        if project.duration <= 0:
            project.duration = total_dur
        if project.lyrics:
            project.shots = split_lyrics_into_shots(project.lyrics, total_dur, dynamic_frame=True)
        else:
            count = max(2, min(8, int(round(total_dur / 4.0))))
            seg = total_dur / count
            slots = [
                FramePosition.STAGE_CENTER,
                FramePosition.BOTTOM_LEFT,
                FramePosition.BOTTOM_RIGHT,
                FramePosition.CENTER_FOCUS,
            ]
            motions = [
                CameraMotion.STATIC,
                CameraMotion.ZOOM_IN,
                CameraMotion.PAN_RIGHT,
                CameraMotion.ZOOM_OUT,
            ]
            shots: list[Shot] = []
            for idx in range(count):
                s0 = round(idx * seg, 3)
                s1 = round(total_dur if idx == count - 1 else (idx + 1) * seg, 3)
                shots.append(
                    Shot(
                        id=f"shot_{idx + 1:02d}",
                        start=s0,
                        end=s1,
                        lyric_text="",
                        frame_position=slots[idx if idx < len(slots) else ((idx - 1) % 3 + 1)],
                        camera_motion=motions[idx % len(motions)],
                    )
                )
            project.shots = shots

    project.save(proj_dir / "project.json")
    try:
        direct_project_storyboard(
            proj_dir,
            concept=project.story_concept,
            character_card=project.character_card_zh,
            offline=offline,
        )
    except Exception:
        direct_project_storyboard(
            proj_dir,
            concept=project.story_concept,
            character_card=project.character_card_zh,
            offline=True,
        )


def _compute_pipeline_gates(proj_dir: Path, project: Project) -> dict[str, Any]:
    ps = project.pipeline_state
    preview_ok = (proj_dir / "output" / "preview.mp4").exists()
    stage1_ok = bool(ps.stage1_saved)
    stage2_ok = True if not project.virtual_module_enabled else bool(stage1_ok and ps.stage2_saved)
    stage3_ok = bool(stage1_ok and stage2_ok and ps.stage3_saved and len(project.shots) > 0)
    stage4_render_ok = bool(stage3_ok and project.audio_path and (proj_dir / project.audio_path).exists())
    stage4_export_ok = bool(stage3_ok and ps.stage4_rendered and preview_ok)

    if not stage1_ok:
        stage_text = "阶段 1/4：待输入素材与构思"
    elif project.virtual_module_enabled and not ps.stage2_saved:
        stage_text = "阶段 2/4：待配置虚拟歌手"
    elif not ps.stage3_saved:
        stage_text = "阶段 3/4：分镜编排与确认"
    elif not stage4_export_ok:
        stage_text = "阶段 4/4：待合成成片预览"
    else:
        stage_text = "阶段 4/4：已完成合成，可导出草稿"

    return {
        "stage1_saved": ps.stage1_saved,
        "stage2_saved": ps.stage2_saved,
        "stage3_saved": ps.stage3_saved,
        "stage4_rendered": bool(ps.stage4_rendered and preview_ok),
        "stage2_unlocked": stage1_ok,
        "stage3_unlocked": stage1_ok and stage2_ok,
        "stage4_render_unlocked": stage4_render_ok,
        "stage4_export_unlocked": stage4_export_ok,
        "stage_text": stage_text,
    }


def _build_orchestration_payload(project: Project) -> dict[str, Any]:
    project.apply_orchestration_to_shots()
    return {
        "strategy": project.orchestration.strategy,
        "shot_overrides": {
            k: v.model_dump(mode="json") for k, v in project.orchestration.shot_overrides.items()
        },
        "section_rules": [r.model_dump(mode="json") for r in project.orchestration.section_rules],
        "shots": [
            {
                "id": s.id,
                "start": s.start,
                "end": s.end,
                "lyric_text": s.lyric_text,
                "frame_position": s.frame_position.value,
                "camera_motion": s.camera_motion.value,
                "transition": s.transition.value,
                "has_override": s.id in project.orchestration.shot_overrides,
            }
            for s in project.shots
        ],
    }


def _build_project_payload(proj_dir: Path, project: Project, *, demo_mode: bool = False) -> dict[str, Any]:
    project.apply_orchestration_to_shots()
    data = project.model_dump(mode="json")
    now_ts = int(time.time())
    for s in data["shots"]:
        # 英文提示词为后端派生字段，不暴露给前端分镜编辑视图
        s.pop("prompt_en", None)
        img = s.get("image_path")
        vid = s.get("video_path")
        s["image_url"] = f"/media/{img}?t={now_ts}" if img and (proj_dir / img).exists() else None
        s["video_url"] = f"/media/{vid}?t={now_ts}" if vid and (proj_dir / vid).exists() else None

    preview_mp4 = proj_dir / "output" / "preview.mp4"
    out_dir = proj_dir / "output"
    mp4s = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True) if out_dir.exists() else []
    latest_mp4 = mp4s[0] if mp4s else (preview_mp4 if preview_mp4.exists() else None)

    gates = _compute_pipeline_gates(proj_dir, project)
    song_label = project.title.strip() or ("未命名作品" if gates["stage1_saved"] else "空白工作台")

    singer_src = project.singer.source_video
    driven_src = project.singer.driven_video
    sbs_src = project.singer.side_by_side_video
    jy_zip = proj_dir / "output" / "jianying_draft_bundle.zip"

    return {
        "project_name": proj_dir.name,
        "demo_mode": demo_mode,
        "workflow_status_text": f"{song_label} · {gates['stage_text']}",
        "pipeline_gates": gates,
        "project": data,
        "policy": _policy_status_payload(),
        "character_designer_url": get_character_designer_url(),
        "avatars": _list_available_avatars(),
        "singer_video_url": (
            f"/media/{singer_src}?t={now_ts}" if singer_src and (proj_dir / singer_src).exists() else None
        ),
        "driven_avatar_url": (
            f"/media/{driven_src}?t={now_ts}" if driven_src and (proj_dir / driven_src).exists() else None
        ),
        "side_by_side_avatar_url": (
            f"/media/{sbs_src}?t={now_ts}" if sbs_src and (proj_dir / sbs_src).exists() else None
        ),
        "jianying_zip_ready": jy_zip.exists(),
        "latest_video_url": (
            f"/media/{latest_mp4.relative_to(proj_dir).as_posix()}?t={now_ts}"
            if latest_mp4 is not None
            else None
        ),
    }


def _copy_project_tree(src_dir: Path, dst_dir: Path) -> None:
    """将示例工程目录复制到隔离活跃工作区，保留源目录只读不被破坏。"""
    if src_dir.resolve() == dst_dir.resolve():
        return
    if dst_dir.exists():
        shutil.rmtree(dst_dir, ignore_errors=True)
    shutil.copytree(src_dir, dst_dir)


def _reset_workspace_to_blank(active_dir: Path) -> Project:
    """将活跃工作区清空为全空初始状态。"""
    if active_dir.exists():
        for child in active_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    active_dir.mkdir(parents=True, exist_ok=True)
    blank = Project.create_blank()
    blank.save(active_dir / "project.json")
    return blank


def create_app(
    project_dir: Path | str,
    *,
    run_sync_for_tests: bool = False,
    start_blank: bool = False,
    demo_source_dir: Path | str | None = None,
) -> FastAPI:
    """创建本地翻唱视频工作台 FastAPI 实例。

    - `start_blank=True` 时在独立 `.studio_workspace` 中启动全空工作台，并将传入工程目录作为只读默认样例源；
    - `start_blank=False` 时直接绑定 `project_dir`（兼容既有测试及直接打开存量工程）。
    """
    source_path = Path(demo_source_dir or project_dir).resolve()
    given_path = Path(project_dir).resolve()
    if start_blank:
        if not (source_path / "project.json").exists():
            raise FileNotFoundError(f"[ERR_PROJECT_NOT_FOUND] 找不到示例工程文件: {source_path.name}")
        proj_dir = (given_path.parent / ".studio_workspace").resolve()
        _reset_workspace_to_blank(proj_dir)
    else:
        proj_dir = given_path
        if not (proj_dir / "project.json").exists():
            raise FileNotFoundError(f"[ERR_PROJECT_NOT_FOUND] 找不到工程文件: {(proj_dir / 'project.json').name}")

    pj_path = proj_dir / "project.json"

    @asynccontextmanager
    async def _studio_lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()
        prev_handler = loop.get_exception_handler()

        def _win_reset_filter(cur_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            exc = context.get("exception")
            if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
                return
            if prev_handler is not None:
                prev_handler(cur_loop, context)
            else:
                cur_loop.default_exception_handler(context)

        loop.set_exception_handler(_win_reset_filter)
        yield

    app = FastAPI(title="翻唱视频工作台", version="0.4.0", lifespan=_studio_lifespan)
    gpu_lock = threading.Lock()
    state_lock = threading.Lock()
    cancel_event = threading.Event()
    task_state = TaskState()
    app.state.gpu_lock = gpu_lock
    app.state.task_state = task_state
    app.state.demo_mode = False
    app.state.active_dir = proj_dir
    orchestrator = AgentOrchestrator(proj_dir)

    def _load_project() -> Project:
        if not pj_path.exists():
            raise HTTPException(
                status_code=404,
                detail={"error_code": "ERR_PROJECT_NOT_FOUND", "detail": "工程文件不存在"},
            )
        raw_text = pj_path.read_text(encoding="utf-8")
        raw_obj = json.loads(raw_text)
        proj = Project.model_validate(raw_obj)
        ps = proj.pipeline_state
        # 兼容既有测试直接传入完整工程目录（非空白启停，且尚未显式推进过阶段状态）
        if (
            not start_blank
            and not (ps.stage1_saved or ps.stage2_saved or ps.stage3_saved or ps.stage4_rendered)
            and proj.shots
            and proj.audio_path
        ):
            proj.pipeline_state = PipelineState(
                stage1_saved=True,
                stage2_saved=True,
                stage3_saved=True,
                stage4_rendered=(proj_dir / "output" / "preview.mp4").exists(),
            )
        return proj

    def _require_gate(condition: bool, msg: str) -> None:
        if not condition:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "ERR_STAGE_GATE_LOCKED", "detail": msg},
            )

    def _report_progress(pct: int, detail: str) -> None:
        clamped = max(0, min(100, int(pct)))
        clean_detail = detail.strip()
        with state_lock:
            task_state.progress = clamped
            if clean_detail:
                task_state.step_detail = clean_detail
                task_state.message = f"{clean_detail} ({clamped}%)"
                ts_line = f"[{time.strftime('%H:%M:%S')}] [{clamped}%] {clean_detail}"
                if not task_state.logs or task_state.logs[-1] != ts_line:
                    task_state.logs.append(ts_line)
            task_state.updated_at = time.time()

    def _launch_gpu_task(
        task_name: str,
        fn: Callable[[threading.Event], dict[str, Any]],
        *,
        action_key: str = "",
    ) -> JSONResponse:
        acquired = gpu_lock.acquire(blocking=False)
        if not acquired:
            return JSONResponse(
                status_code=409,
                content={
                    "error_code": "ERR_TASK_ALREADY_RUNNING",
                    "detail": f"当前已有任务正在执行（{task_state.task_name}），为防 8GB 显存溢出请等待完成或先取消。",
                },
            )

        cancel_event.clear()
        with state_lock:
            task_state.status = "running"
            task_state.task_name = task_name
            task_state.action_key = action_key
            task_state.progress = 5
            task_state.step_detail = f"准备执行：{task_name}"
            task_state.message = f"正在执行：{task_name} (5%)"
            task_state.error_code = ""
            task_state.logs = [f"[{time.strftime('%H:%M:%S')}] 开始执行 {task_name}"]
            task_state.updated_at = time.time()

        def _runner() -> None:
            try:
                res = fn(cancel_event)
                with state_lock:
                    if cancel_event.is_set():
                        task_state.status = "cancelled"
                        task_state.error_code = "ERR_TASK_CANCELLED"
                        task_state.step_detail = f"已取消：{task_name}"
                        task_state.message = f"已取消：{task_name}"
                    else:
                        task_state.status = "succeeded"
                        task_state.progress = 100
                        task_state.step_detail = f"完成：{task_name}"
                        task_state.message = f"完成：{task_name}"
                        task_state.last_result = res
                    task_state.logs.append(f"[{time.strftime('%H:%M:%S')}] {task_state.message}")
                    task_state.updated_at = time.time()
            except ShotLockedError as exc:
                with state_lock:
                    task_state.status = "failed"
                    task_state.error_code = "ERR_SHOT_LOCKED"
                    task_state.step_detail = str(exc)
                    task_state.message = str(exc)
                    task_state.logs.append(f"[ERR_SHOT_LOCKED] {exc}")
                    task_state.updated_at = time.time()
            except FreeModelPolicyError as exc:
                with state_lock:
                    task_state.status = "failed"
                    task_state.error_code = "ERR_MODEL_POLICY_BLOCKED"
                    task_state.step_detail = str(exc)
                    task_state.message = str(exc)
                    task_state.logs.append(f"[ERR_MODEL_POLICY_BLOCKED] {exc}")
                    task_state.updated_at = time.time()
            except FileNotFoundError as exc:
                with state_lock:
                    task_state.status = "failed"
                    task_state.error_code = "ERR_INVALID_STAGE_DEPENDENCY"
                    task_state.step_detail = str(exc)
                    task_state.message = str(exc)
                    task_state.logs.append(f"[ERR_INVALID_STAGE_DEPENDENCY] {exc}")
                    task_state.updated_at = time.time()
            except Exception as exc:  # noqa: BLE001
                with state_lock:
                    task_state.status = "failed"
                    task_state.error_code = "ERR_TASK_FAILED"
                    task_state.step_detail = str(exc)
                    task_state.message = str(exc)
                    task_state.logs.append(f"[FAILED] {exc}")
                    task_state.updated_at = time.time()
            finally:
                gpu_lock.release()

        if run_sync_for_tests:
            _runner()
        else:
            threading.Thread(target=_runner, daemon=True).start()

        return JSONResponse(
            status_code=202 if not run_sync_for_tests else 200,
            content={
                "status": task_state.status,
                "task_name": task_name,
                "action_key": action_key,
                "progress": task_state.progress,
                "step_detail": task_state.step_detail,
            },
        )

    @app.get("/", response_class=HTMLResponse)
    def index_page() -> HTMLResponse:
        if STATIC_INDEX.exists():
            return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>翻唱视频工作台静态页面缺失</h1>", status_code=500)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon_empty() -> Response:
        return Response(status_code=204)

    @app.get("/api/project")
    def get_project_api() -> dict[str, Any]:
        proj = _load_project()
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/workspace/demo-mode")
    def toggle_demo_mode_api(req: DemoModeRequest) -> dict[str, Any]:
        if req.enabled:
            if source_path.resolve() != proj_dir.resolve() and (source_path / "project.json").exists():
                _copy_project_tree(source_path, proj_dir)
            proj = Project.load(pj_path)
            if not proj.selected_avatar_path and get_default_avatar_path().exists():
                proj.selected_avatar_path = BUILTIN_AVATAR_ID
            proj.virtual_module_enabled = True
            proj.pipeline_state = PipelineState(
                stage1_saved=True,
                stage2_saved=True,
                stage3_saved=True,
                stage4_rendered=(proj_dir / "output" / "preview.mp4").exists(),
            )
            proj.save(pj_path)
            app.state.demo_mode = True
            sess = orchestrator._load_session()
            sess.checkpoint = AgentCheckpoint.FINAL if proj.pipeline_state.stage4_rendered else AgentCheckpoint.STORYBOARD
            sess.pending_confirmation = not proj.pipeline_state.stage4_rendered
            sess.append_message("assistant", f"已为你载入默认样例《{proj.title}》（共 {len(proj.shots)} 镜），可在右侧实时画布体验或继续对话微调。")
            orchestrator._save_session(sess)
            return _build_project_payload(proj_dir, proj, demo_mode=True)

        blank = _reset_workspace_to_blank(proj_dir)
        app.state.demo_mode = False
        orchestrator.reset_session()
        return _build_project_payload(proj_dir, blank, demo_mode=False)

    @app.post("/api/materials/media")
    async def upload_media_api(file: UploadFile = File(...)) -> dict[str, Any]:
        proj = _load_project()
        raw_name = Path(file.filename or "").name
        suffix = Path(raw_name).suffix.lower()
        if suffix not in ALLOWED_MEDIA_EXTS:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "ERR_INVALID_FILE_TYPE",
                    "detail": f"仅支持视频或音频格式: {sorted(ALLOWED_MEDIA_EXTS)}",
                },
            )
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail={"error_code": "ERR_EMPTY_FILE", "detail": "上传文件为空。"})
        if len(raw) > MAX_MEDIA_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail={"error_code": "ERR_FILE_TOO_LARGE", "detail": "音视频素材大小不能超过 500 MB。"},
            )

        media_dir = proj_dir / "assets" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        raw_dst = (media_dir / f"raw_upload{suffix}").resolve()
        raw_dst.relative_to(proj_dir)
        raw_dst.write_bytes(raw)
        proj.raw_media_path = raw_dst.relative_to(proj_dir).as_posix()

        audio_dst = media_dir / "audio_master.wav"
        if suffix in ALLOWED_VIDEO_EXTS:
            try:
                prep_res = prepare_singer_clip(raw_dst, proj_dir / "prep", size=512, mode="stable")
                singer_dst = media_dir / "singer_1x1.mp4"
                shutil.copy2(prep_res.video_path, singer_dst)
                proj.singer.source_video = singer_dst.relative_to(proj_dir).as_posix()
                if prep_res.audio_path and prep_res.audio_path.exists():
                    shutil.copy2(prep_res.audio_path, audio_dst)
                    proj.audio_path = audio_dst.relative_to(proj_dir).as_posix()
                    try:
                        proj.duration = max(0.5, float(probe_media_duration(audio_dst)))
                    except Exception:
                        proj.duration = max(0.5, float(prep_res.duration))
                else:
                    proj.duration = max(0.5, float(prep_res.duration))
                proj.singer.driven_video = None
            except Exception as exc:  # noqa: BLE001
                # 回退：直接拷贝为视频源并抽取音轨
                singer_dst = media_dir / f"singer_1x1{suffix}"
                shutil.copy2(raw_dst, singer_dst)
                proj.singer.source_video = singer_dst.relative_to(proj_dir).as_posix()
                try:
                    _, dur = extract_master_audio(raw_dst, audio_dst)
                    proj.audio_path = audio_dst.relative_to(proj_dir).as_posix()
                    proj.duration = dur
                except Exception:
                    try:
                        proj.duration = probe_media_duration(raw_dst)
                    except Exception as inner_exc:
                        raise HTTPException(
                            status_code=400,
                            detail={"error_code": "ERR_MEDIA_UNREADABLE", "detail": f"无法解析视频素材: {exc}"},
                        ) from inner_exc
        else:
            try:
                _, dur = extract_master_audio(raw_dst, audio_dst)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=400,
                    detail={"error_code": "ERR_MEDIA_UNREADABLE", "detail": f"无法解析音频素材: {exc}"},
                ) from exc
            proj.audio_path = audio_dst.relative_to(proj_dir).as_posix()
            proj.duration = dur

        if proj.lyrics_raw_text.strip():
            _parse_and_assign_lyrics(proj, proj.lyrics_raw_text)
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/materials/lyrics")
    async def upload_lyrics_api(
        request: Request,
        file: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        proj = _load_project()
        if file is not None:
            raw_name = Path(file.filename or "").name
            suffix = Path(raw_name).suffix.lower()
            if suffix not in ALLOWED_LYRICS_EXTS:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error_code": "ERR_INVALID_FILE_TYPE",
                        "detail": f"仅支持歌词格式: {sorted(ALLOWED_LYRICS_EXTS)}",
                    },
                )
            raw_bytes = await file.read()
            if len(raw_bytes) > MAX_LYRICS_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail={"error_code": "ERR_FILE_TOO_LARGE", "detail": "歌词文件大小不能超过 5 MB。"},
                )
            raw_text = raw_bytes.decode("utf-8-sig", errors="replace")
        else:
            try:
                body = await request.json()
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail="请提交歌词文本或上传歌词文件。") from exc
            parsed = LyricsTextRequest.model_validate(body)
            raw_text = parsed.text

        _parse_and_assign_lyrics(proj, raw_text)
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/pipeline/stage1/save")
    def save_stage1_api(req: Stage1SaveRequest) -> dict[str, Any]:
        proj = _load_project()
        if req.lyrics_text is not None:
            _parse_and_assign_lyrics(proj, req.lyrics_text)

        concept = req.story_concept.strip()
        has_material = bool(proj.audio_path or proj.singer.source_video or proj.lyrics_raw_text.strip() or proj.lyrics)
        if not concept or not has_material:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "ERR_STAGE1_INPUT_INCOMPLETE",
                    "detail": "请先填写「全片故事 / 氛围构思」，并上传视频/音频素材或输入歌词后再保存。",
                },
            )

        proj.title = req.title.strip() or "未命名翻唱作品"
        proj.story_concept = concept
        proj.character_card_zh = req.character_card_zh.strip()
        proj.singer.polaroid_caption = f"♪ {proj.title}"
        proj.singer.top_capsule_text = f"♪ {proj.title}"
        proj.save(pj_path)

        _ensure_project_shots_from_stage1(proj, proj_dir, offline=req.offline)
        proj = Project.load(pj_path)
        proj.pipeline_state.stage1_saved = True
        if not proj.virtual_module_enabled:
            proj.pipeline_state.stage2_saved = True
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/pipeline/stage1/clear")
    def clear_stage1_api() -> dict[str, Any]:
        proj = _load_project()
        proj.title = ""
        proj.story_concept = ""
        proj.character_card_zh = ""
        proj.lyrics_raw_text = ""
        proj.raw_media_path = None
        proj.audio_path = ""
        proj.duration = 0.0
        proj.lyrics = []
        proj.shots = []
        proj.singer.source_video = None
        proj.singer.driven_video = None
        proj.singer.polaroid_caption = ""
        proj.singer.top_capsule_text = ""
        proj.orchestration = OrchestrationConfig()
        proj.pipeline_state = PipelineState()
        proj.save(pj_path)
        app.state.demo_mode = False
        orchestrator.reset_session()
        return _build_project_payload(proj_dir, proj, demo_mode=False)

    @app.post("/api/pipeline/stage2/save")
    def save_stage2_api(req: Stage2SaveRequest) -> dict[str, Any]:
        proj = _load_project()
        _require_gate(proj.pipeline_state.stage1_saved, "请先完成并保存「一、故事 / 氛围与素材输入」。")
        proj.singer.lip_amplitude = req.lip_amplitude
        proj.singer.expression_amplitude = req.expression_amplitude
        proj.singer.eye_blink_amplitude = req.eye_blink_amplitude
        proj.singer.head_motion_amplitude = req.head_motion_amplitude
        proj.style.stage_to_frame_transition = req.stage_to_frame_transition
        if req.selected_avatar_path is not None:
            sel = req.selected_avatar_path.strip()
            if sel and sel != BUILTIN_AVATAR_ID:
                avatars_dir = get_avatars_dir().resolve()
                cand = (avatars_dir / sel).resolve()
                try:
                    cand.relative_to(avatars_dir)
                except ValueError as exc:
                    raise HTTPException(status_code=403, detail="禁止选择角色目录之外的文件。") from exc
                if not cand.exists() or not cand.is_file():
                    raise HTTPException(status_code=404, detail="所选角色图像文件不存在。")
            proj.selected_avatar_path = sel or None
        proj.pipeline_state.stage2_saved = True
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/pipeline/stage2/clear")
    def clear_stage2_api() -> dict[str, Any]:
        proj = _load_project()
        proj.singer.lip_amplitude = 1.0
        proj.singer.expression_amplitude = 1.25
        proj.singer.eye_blink_amplitude = 1.0
        proj.singer.head_motion_amplitude = 1.0
        proj.style.stage_to_frame_transition = "continuous_zoom_slide"
        proj.selected_avatar_path = None
        proj.singer.driven_video = None
        proj.singer.side_by_side_video = None
        proj.pipeline_state.stage2_saved = False
        proj.pipeline_state.stage3_saved = False
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/pipeline/stage3/save")
    def save_stage3_api() -> dict[str, Any]:
        proj = _load_project()
        gates = _compute_pipeline_gates(proj_dir, proj)
        _require_gate(gates["stage3_unlocked"], "请先保存前序步骤的素材与设置。")
        _require_gate(len(proj.shots) > 0, "当前分镜为空，请先新增或生成至少一条分镜。")
        proj.pipeline_state.stage3_saved = True
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.patch("/api/project")
    def patch_project_api(req: ProjectPatchRequest) -> dict[str, Any]:
        proj = _load_project()
        if req.title is not None:
            proj.title = req.title
        if req.story_concept is not None:
            proj.story_concept = req.story_concept
        if req.character_card_zh is not None:
            proj.character_card_zh = req.character_card_zh
        if req.lyrics_raw_text is not None:
            _parse_and_assign_lyrics(proj, req.lyrics_raw_text)
        avatar_or_motion_changed = False
        if req.aspect_ratio is not None and req.aspect_ratio != proj.aspect_ratio:
            proj.aspect_ratio = req.aspect_ratio
            proj.pipeline_state.stage4_rendered = False
        if req.layout_mode is not None and req.layout_mode != proj.style.layout_mode:
            proj.style.layout_mode = req.layout_mode
            proj.pipeline_state.stage4_rendered = False
        if req.frame_position_override is not None and req.frame_position_override != proj.style.frame_position_override:
            proj.style.frame_position_override = req.frame_position_override
            proj.pipeline_state.stage4_rendered = False
        if req.frame_scale is not None and abs(req.frame_scale - proj.style.frame_scale) > 1e-4:
            proj.style.frame_scale = req.frame_scale
            proj.pipeline_state.stage4_rendered = False
        if req.frame_offset_x is not None and req.frame_offset_x != proj.style.frame_offset_x:
            proj.style.frame_offset_x = req.frame_offset_x
            proj.pipeline_state.stage4_rendered = False
        if req.frame_offset_y is not None and req.frame_offset_y != proj.style.frame_offset_y:
            proj.style.frame_offset_y = req.frame_offset_y
            proj.pipeline_state.stage4_rendered = False
        if req.show_vinyl is not None and req.show_vinyl != proj.style.show_vinyl:
            proj.style.show_vinyl = req.show_vinyl
            proj.pipeline_state.stage4_rendered = False
        if req.reference_strength is not None:
            proj.reference_strength = req.reference_strength
        if req.virtual_module_enabled is not None:
            proj.virtual_module_enabled = req.virtual_module_enabled
            if not req.virtual_module_enabled and proj.pipeline_state.stage1_saved:
                proj.pipeline_state.stage2_saved = True
            proj.pipeline_state.stage4_rendered = False
        if req.selected_avatar_path is not None:
            sel = req.selected_avatar_path.strip()
            if sel and sel != BUILTIN_AVATAR_ID:
                avatars_dir = get_avatars_dir().resolve()
                cand = (avatars_dir / sel).resolve()
                try:
                    cand.relative_to(avatars_dir)
                except ValueError as exc:
                    raise HTTPException(status_code=403, detail="禁止选择角色目录之外的文件。") from exc
                if not cand.exists() or not cand.is_file():
                    raise HTTPException(status_code=404, detail="所选角色图像文件不存在。")
            new_sel = sel or None
            if new_sel != proj.selected_avatar_path:
                avatar_or_motion_changed = True
            proj.selected_avatar_path = new_sel
        if req.lip_amplitude is not None:
            if abs(req.lip_amplitude - proj.singer.lip_amplitude) > 1e-4:
                avatar_or_motion_changed = True
            proj.singer.lip_amplitude = req.lip_amplitude
        if req.expression_amplitude is not None:
            if abs(req.expression_amplitude - proj.singer.expression_amplitude) > 1e-4:
                avatar_or_motion_changed = True
            proj.singer.expression_amplitude = req.expression_amplitude
        if req.eye_blink_amplitude is not None:
            if abs(req.eye_blink_amplitude - proj.singer.eye_blink_amplitude) > 1e-4:
                avatar_or_motion_changed = True
            proj.singer.eye_blink_amplitude = req.eye_blink_amplitude
        if req.head_motion_amplitude is not None:
            if abs(req.head_motion_amplitude - proj.singer.head_motion_amplitude) > 1e-4:
                avatar_or_motion_changed = True
            proj.singer.head_motion_amplitude = req.head_motion_amplitude
        if avatar_or_motion_changed:
            proj.singer.driven_video = None
            proj.singer.side_by_side_video = None
            proj.pipeline_state.stage4_rendered = False
        if req.stage_to_frame_transition is not None:
            proj.style.stage_to_frame_transition = req.stage_to_frame_transition
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.get("/api/avatars")
    def list_avatars_api() -> dict[str, Any]:
        return {
            "character_designer_url": get_character_designer_url(),
            "avatars": _list_available_avatars(),
        }

    @app.post("/api/avatars", status_code=201)
    async def create_avatar_api(
        name: str = Form(...),
        description_zh: str = Form(""),
        file: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail={"error_code": "ERR_INVALID_AVATAR_NAME", "detail": "角色名称不能为空。"})

        avatars_dir = get_avatars_dir().resolve()
        avatars_dir.mkdir(parents=True, exist_ok=True)
        uid = uuid.uuid4().hex[:8]

        if file is not None and file.filename:
            raw_name = Path(file.filename).name
            suffix = Path(raw_name).suffix.lower()
            if suffix not in ALLOWED_IMAGE_EXTS:
                raise HTTPException(
                    status_code=400,
                    detail={"error_code": "ERR_INVALID_FILE_TYPE", "detail": f"仅支持图片格式: {sorted(ALLOWED_IMAGE_EXTS)}"},
                )
            raw = await file.read()
            if len(raw) > MAX_IMAGE_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail={"error_code": "ERR_FILE_TOO_LARGE", "detail": "角色图片大小不能超过 10 MB。"},
                )
            filename = f"char_{uid}{suffix}"
            dst = (avatars_dir / filename).resolve()
            dst.relative_to(avatars_dir)
            dst.write_bytes(raw)
        else:
            filename = f"char_{uid}.png"
            dst = (avatars_dir / filename).resolve()
            dst.relative_to(avatars_dir)
            _generate_placeholder_avatar_png(dst, clean_name)

        reg = _load_avatar_registry()
        reg[filename] = {
            "name": clean_name,
            "description_zh": description_zh.strip(),
            "updated_at": time.time(),
        }
        _save_avatar_registry(reg)
        created_item = {
            "id": filename,
            "name": clean_name,
            "description_zh": description_zh.strip(),
            "path": filename,
            "url": f"/api/avatars/file/{filename}",
            "builtin": False,
        }
        return {"avatar": created_item, "avatars": _list_available_avatars()}

    @app.patch("/api/avatars/{avatar_id}")
    async def update_avatar_api(
        avatar_id: str,
        name: str | None = Form(default=None),
        description_zh: str | None = Form(default=None),
        file: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        if avatar_id == BUILTIN_AVATAR_ID:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "ERR_BUILTIN_READONLY", "detail": "内置样例角色受保护，请新建自定义角色后修改。"},
            )
        if Path(avatar_id).name != avatar_id:
            raise HTTPException(status_code=403, detail="非法的角色 ID。")
        avatars_dir = get_avatars_dir().resolve()
        target = (avatars_dir / avatar_id).resolve()
        try:
            target.relative_to(avatars_dir)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="禁止访问角色目录之外的路径。") from exc
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail={"error_code": "ERR_AVATAR_NOT_FOUND", "detail": "角色不存在。"})

        reg = _load_avatar_registry()
        entry = dict(reg.get(avatar_id, {"name": target.stem, "description_zh": ""}))
        if name is not None and name.strip():
            entry["name"] = name.strip()
        if description_zh is not None:
            entry["description_zh"] = description_zh.strip()
        if file is not None and file.filename:
            suffix = Path(file.filename).suffix.lower()
            if suffix not in ALLOWED_IMAGE_EXTS:
                raise HTTPException(
                    status_code=400,
                    detail={"error_code": "ERR_INVALID_FILE_TYPE", "detail": f"仅支持图片格式: {sorted(ALLOWED_IMAGE_EXTS)}"},
                )
            raw = await file.read()
            if len(raw) > MAX_IMAGE_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail={"error_code": "ERR_FILE_TOO_LARGE", "detail": "图片超过 10 MB。"})
            target.write_bytes(raw)
        entry["updated_at"] = time.time()
        reg[avatar_id] = entry
        _save_avatar_registry(reg)
        return {"avatars": _list_available_avatars()}

    @app.delete("/api/avatars/{avatar_id}")
    def delete_avatar_api(avatar_id: str) -> dict[str, Any]:
        if avatar_id == BUILTIN_AVATAR_ID:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "ERR_BUILTIN_READONLY", "detail": "内置样例角色不可删除。"},
            )
        if Path(avatar_id).name != avatar_id:
            raise HTTPException(status_code=403, detail="非法的角色 ID。")
        avatars_dir = get_avatars_dir().resolve()
        target = (avatars_dir / avatar_id).resolve()
        try:
            target.relative_to(avatars_dir)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="禁止访问角色目录之外的路径。") from exc
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail={"error_code": "ERR_AVATAR_NOT_FOUND", "detail": "角色不存在。"})

        default_av = get_default_avatar_path()
        if default_av.exists() and target.resolve() == default_av.resolve():
            raise HTTPException(status_code=400, detail={"error_code": "ERR_BUILTIN_READONLY", "detail": "内置样例角色不可删除。"})

        target.unlink(missing_ok=True)
        reg = _load_avatar_registry()
        if avatar_id in reg:
            del reg[avatar_id]
            _save_avatar_registry(reg)

        proj = _load_project()
        if proj.selected_avatar_path == avatar_id:
            proj.selected_avatar_path = None
            proj.save(pj_path)

        return {"avatars": _list_available_avatars()}

    @app.get("/api/avatars/file/{filename}")
    def get_avatar_file_api(filename: str) -> FileResponse:
        if filename == BUILTIN_AVATAR_FILENAME:
            default_av = get_default_avatar_path()
            if not default_av.exists():
                raise HTTPException(status_code=404, detail="内置样例形象缺失。")
            return FileResponse(default_av)

        if Path(filename).name != filename:
            raise HTTPException(status_code=403, detail="非法的角色文件名。")
        avatars_dir = get_avatars_dir().resolve()
        target = (avatars_dir / filename).resolve()
        try:
            target.relative_to(avatars_dir)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="禁止访问角色目录之外的路径。") from exc
        if not target.exists() or not target.is_file() or target.suffix.lower() not in ALLOWED_IMAGE_EXTS:
            raise HTTPException(status_code=404, detail="找不到指定角色文件。")
        return FileResponse(target)

    @app.post("/api/actions/expand-prompt")
    def action_expand_prompt_api(req: ExpandPromptRequest) -> JSONResponse:
        try:
            expanded_text, backend = expand_creative_prompt(req.field, req.text, offline=req.offline)
            return JSONResponse(
                status_code=200,
                content={
                    "field": req.field,
                    "expanded_text": expanded_text,
                    "char_count": len(expanded_text),
                    "backend": backend,
                },
            )
        except FreeModelPolicyError as exc:
            return JSONResponse(
                status_code=403,
                content={"error_code": "ERR_MODEL_POLICY_BLOCKED", "detail": str(exc)},
            )
        except ValueError as exc:
            return JSONResponse(
                status_code=400,
                content={"error_code": "ERR_INVALID_EXPAND_INPUT", "detail": str(exc)},
            )

    @app.get("/api/orchestration")
    def get_orchestration_api() -> dict[str, Any]:
        proj = _load_project()
        return _build_orchestration_payload(proj)

    @app.post("/api/orchestration")
    def post_orchestration_api(req: OrchestrationUpdateRequest) -> dict[str, Any]:
        proj = _load_project()
        gates = _compute_pipeline_gates(proj_dir, proj)
        _require_gate(gates["stage3_unlocked"], "请先保存前序步骤，再编辑全片分镜编排。")
        valid_ids = {s.id for s in proj.shots}

        overrides = (
            req.shot_overrides
            if req.shot_overrides is not None
            else dict(proj.orchestration.shot_overrides)
        )
        rules = (
            req.section_rules
            if req.section_rules is not None
            else list(proj.orchestration.section_rules)
        )

        for sid, ov in overrides.items():
            if sid not in valid_ids or ov.shot_id not in valid_ids:
                raise HTTPException(
                    status_code=404,
                    detail={"error_code": "ERR_SHOT_ID_NOT_FOUND", "detail": f"编排包含未知分镜 ID: {sid}"},
                )
        for rule in rules:
            unknown = [sid for sid in rule.shot_ids if sid not in valid_ids]
            if unknown:
                raise HTTPException(
                    status_code=404,
                    detail={"error_code": "ERR_SHOT_ID_NOT_FOUND", "detail": f"段落规则包含未知分镜: {unknown}"},
                )

        if req.strategy is not None:
            strategy = req.strategy
        else:
            strategy = "manual_override" if (overrides or rules) else "ai_auto"

        proj.orchestration = OrchestrationConfig(
            strategy=strategy,
            shot_overrides=overrides,
            section_rules=rules,
        )
        proj.apply_orchestration_to_shots()
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return {
            "orchestration": _build_orchestration_payload(proj),
            **_build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode)),
        }

    @app.post("/api/shots", status_code=201)
    def create_shot_api(req: ShotCreateRequest) -> dict[str, Any]:
        proj = _load_project()
        gates = _compute_pipeline_gates(proj_dir, proj)
        _require_gate(gates["stage3_unlocked"], "请先保存前序步骤，再新增分镜卡片。")

        existing_nums = []
        for s in proj.shots:
            if s.id.startswith("shot_") and s.id[5:].isdigit():
                existing_nums.append(int(s.id[5:]))
        next_num = max(existing_nums, default=len(proj.shots)) + 1
        new_id = f"shot_{next_num:02d}"
        while any(s.id == new_id for s in proj.shots):
            next_num += 1
            new_id = f"shot_{next_num:02d}"

        t0 = round(proj.shots[-1].end, 3) if proj.shots else 0.0
        t1 = round(t0 + req.duration, 3)
        prompt_en = translate_zh_to_prompt_en(req.scene_description_zh, kind="scene", offline=True)
        new_shot = Shot(
            id=new_id,
            start=t0,
            end=t1,
            lyric_text=req.lyric_text.strip(),
            scene_description_zh=req.scene_description_zh.strip() or "新水彩回忆画面",
            prompt_en=prompt_en,
            visual_mode=req.visual_mode,
            frame_position=FramePosition.BOTTOM_LEFT if proj.shots else FramePosition.STAGE_CENTER,
            camera_motion=CameraMotion.ZOOM_IN,
        )
        proj.shots.append(new_shot)
        if t1 > proj.duration:
            proj.duration = t1
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.delete("/api/shots/{shot_id}")
    def delete_shot_api(shot_id: str) -> dict[str, Any]:
        proj = _load_project()
        target = next((s for s in proj.shots if s.id == shot_id), None)
        if target is None:
            raise HTTPException(
                status_code=404,
                detail={"error_code": "ERR_SHOT_ID_NOT_FOUND", "detail": f"未找到分镜 {shot_id}"},
            )
        if target.locked:
            raise HTTPException(
                status_code=409,
                detail={"error_code": "ERR_SHOT_LOCKED", "detail": f"分镜 {shot_id} 已锁定，请先解锁后再删除。"},
            )

        proj.shots = [s for s in proj.shots if s.id != shot_id]
        proj.orchestration.shot_overrides.pop(shot_id, None)
        proj.orchestration.section_rules = [
            SectionOrchestrationRule(
                name=r.name,
                shot_ids=[sid for sid in r.shot_ids if sid != shot_id],
                frame_position=r.frame_position,
                camera_motion=r.camera_motion,
                transition=r.transition,
            )
            for r in proj.orchestration.section_rules
            if any(sid != shot_id for sid in r.shot_ids)
        ]
        if proj.shots:
            proj.reorder_shots([s.id for s in proj.shots])
            if not proj.audio_path:
                proj.duration = proj.shots[-1].end
        else:
            proj.pipeline_state.stage3_saved = False
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/shots/reorder")
    def reorder_shots_api(req: ShotReorderRequest) -> dict[str, Any]:
        proj = _load_project()
        try:
            proj.reorder_shots(req.shot_ids)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "ERR_INVALID_SHOT_ORDER", "detail": str(exc)},
            ) from exc
        proj.apply_orchestration_to_shots()
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.patch("/api/shots/{shot_id}")
    def patch_shot_api(shot_id: str, req: ShotPatchRequest) -> dict[str, Any]:
        proj = _load_project()
        target = next((s for s in proj.shots if s.id == shot_id), None)
        if target is None:
            raise HTTPException(
                status_code=404,
                detail={"error_code": "ERR_SHOT_ID_NOT_FOUND", "detail": f"未找到分镜 {shot_id}"},
            )
        if req.lyric_text is not None:
            target.lyric_text = req.lyric_text
        new_start = req.start if req.start is not None else target.start
        new_end = req.end if req.end is not None else target.end
        if new_end <= new_start:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "ERR_INVALID_TIME_RANGE", "detail": "分镜结束时间必须大于起始时间。"},
            )
        target.start = round(new_start, 3)
        target.end = round(new_end, 3)
        if req.scene_description_zh is not None:
            target.scene_description_zh = req.scene_description_zh
            target.prompt_en = translate_zh_to_prompt_en(
                target.scene_description_zh,
                kind="scene",
                offline=True,
            )
        if req.i2v_prompt is not None:
            target.i2v_prompt = req.i2v_prompt
        if req.visual_mode is not None:
            target.visual_mode = req.visual_mode
        if req.locked is not None:
            target.locked = req.locked
        if req.seed is not None:
            target.seed = req.seed
        proj.pipeline_state.stage4_rendered = False
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/shots/{shot_id}/reroll")
    def reroll_shot_api(shot_id: str, req: RerollRequest | None = None) -> JSONResponse:
        proj = _load_project()
        target = next((s for s in proj.shots if s.id == shot_id), None)
        if target is None:
            return JSONResponse(
                status_code=404,
                content={"error_code": "ERR_SHOT_ID_NOT_FOUND", "detail": f"未找到分镜 {shot_id}"},
            )
        if target.locked:
            return JSONResponse(
                status_code=409,
                content={"error_code": "ERR_SHOT_LOCKED", "detail": f"分镜 {shot_id} 已锁定，请先解锁后再重抽。"},
            )
        body = req or RerollRequest()
        new_seed = body.seed if body.seed is not None else random.randint(100000, 99999999)

        def _do_reroll(ev: threading.Event) -> dict[str, Any]:
            if ev.is_set():
                return {"cancelled": True}
            p_cur = Project.load(pj_path)
            s_cur = next((s for s in p_cur.shots if s.id == shot_id), None)
            if s_cur is None:
                raise ValueError(f"未找到分镜 {shot_id}")
            if s_cur.locked:
                raise ShotLockedError(f"[ERR_SHOT_LOCKED] 分镜 {shot_id} 已锁定。")
            s_cur.seed = new_seed
            p_cur.pipeline_state.stage4_rendered = False
            p_cur.save(pj_path)
            _report_progress(25, f"正在重绘分镜 {shot_id}...")
            res = generate_story_images(proj_dir, backend=body.backend, shot_ids=[shot_id], force=True)
            _report_progress(95, f"分镜 {shot_id} 重绘完成")
            return {"generated": res.generated, "backend": res.backend, "seed": new_seed}

        return _launch_gpu_task(f"单镜重抽 {shot_id}", _do_reroll, action_key=f"reroll:{shot_id}")

    @app.post("/api/reference-image")
    async def upload_reference_image_api(file: UploadFile = File(...)) -> dict[str, Any]:
        """保留后端兼容接口（强扩展名白名单与 10MB 体积限制）。"""
        proj = _load_project()
        raw_name = Path(file.filename or "").name
        suffix = Path(raw_name).suffix.lower()
        if suffix not in ALLOWED_IMAGE_EXTS:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "ERR_INVALID_FILE_TYPE", "detail": f"仅支持图片格式: {sorted(ALLOWED_IMAGE_EXTS)}"},
            )
        raw = await file.read()
        if len(raw) > MAX_IMAGE_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail={"error_code": "ERR_FILE_TOO_LARGE", "detail": "参考图片大小不能超过 10 MB。"},
            )
        media_dir = proj_dir / "assets" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        dst = (media_dir / f"character_ref{suffix}").resolve()
        dst.relative_to(proj_dir)
        dst.write_bytes(raw)
        proj.reference_image_path = dst.relative_to(proj_dir).as_posix()
        proj.save(pj_path)
        return _build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode))

    @app.post("/api/actions/direct")
    def action_direct_api(req: DirectActionRequest | None = None) -> JSONResponse:
        proj = _load_project()
        _require_gate(proj.pipeline_state.stage1_saved, "请先保存步骤一的构思与素材后再刷新剧本。")
        body = req or DirectActionRequest()

        def _do_direct(ev: threading.Event) -> dict[str, Any]:
            if ev.is_set():
                return {"cancelled": True}
            _report_progress(30, "AI 导演正在重新编排分镜剧本...")
            res = direct_project_storyboard(proj_dir, offline=body.offline)
            _report_progress(95, "分镜剧本刷新完成")
            return {"backend": res.backend, "updated_shots": res.updated_shots, "skipped_locked": res.skipped_locked}

        return _launch_gpu_task("AI 导演刷新分镜剧本", _do_direct, action_key="direct")

    @app.post("/api/actions/drive-avatar")
    def action_drive_avatar_api() -> JSONResponse:
        proj = _load_project()
        if not proj.virtual_module_enabled:
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "ERR_VIRTUAL_MODULE_DISABLED",
                    "detail": "当前已关闭「启用虚拟人物模块」（纯实拍模式），无法执行虚拟人物驱动。",
                },
            )
        if not proj.singer.source_video:
            return JSONResponse(
                status_code=400,
                content={"error_code": "ERR_INVALID_STAGE_DEPENDENCY", "detail": "请先上传演唱视频素材再驱动虚拟人物。"},
            )

        def _do_drive(ev: threading.Event) -> dict[str, Any]:
            if ev.is_set():
                return {"cancelled": True}
            p_cur = Project.load(pj_path)
            if not p_cur.virtual_module_enabled:
                raise ValueError("[ERR_VIRTUAL_MODULE_DISABLED] 虚拟人物模块已关闭。")
            src_rel = p_cur.singer.source_video
            if not src_rel:
                raise FileNotFoundError("缺少 source_video")
            avatar_p = _resolve_avatar_file(p_cur, proj_dir)
            opts = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD, size=512).apply_motion_controls(
                lip_amplitude=p_cur.singer.lip_amplitude,
                head_motion_amplitude=p_cur.singer.head_motion_amplitude,
                expression_amplitude=p_cur.singer.expression_amplitude,
                eye_blink_amplitude=p_cur.singer.eye_blink_amplitude,
            )
            media_dir = proj_dir / "assets" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            dst_v = media_dir / "avatar_1x1.mp4"
            dst_sbs = media_dir / "avatar_sbs.mp4"
            audio_p = (proj_dir / p_cur.audio_path) if p_cur.audio_path and (proj_dir / p_cur.audio_path).exists() else None
            res = drive_avatar(
                avatar_image=avatar_p,
                driving_video=(proj_dir / src_rel),
                out_video=dst_v,
                audio_path=audio_p,
                side_by_side=dst_sbs,
                options=opts,
                progress_cb=_report_progress,
            )
            p_cur.singer.driven_video = res.video_path.relative_to(proj_dir).as_posix()
            if res.side_by_side_path and res.side_by_side_path.exists():
                p_cur.singer.side_by_side_video = res.side_by_side_path.relative_to(proj_dir).as_posix()
            p_cur.pipeline_state.stage2_saved = True
            p_cur.pipeline_state.stage4_rendered = False
            p_cur.save(pj_path)
            # 写入指纹缓存供后续一键合成直接复用
            st = avatar_p.stat()
            fp = {
                "driver_ver": "v2_padded_exp",
                "avatar_name": avatar_p.name,
                "avatar_size": st.st_size,
                "avatar_mtime_ns": st.st_mtime_ns,
                "source_video": p_cur.singer.source_video,
                "lip_amplitude": round(float(p_cur.singer.lip_amplitude), 3),
                "expression_amplitude": round(float(p_cur.singer.expression_amplitude), 3),
                "eye_blink_amplitude": round(float(p_cur.singer.eye_blink_amplitude), 3),
                "head_motion_amplitude": round(float(p_cur.singer.head_motion_amplitude), 3),
            }
            (media_dir / ".avatar_drive_meta.json").write_text(json.dumps(fp, ensure_ascii=False, indent=2), encoding="utf-8")
            return {
                "frame_count": res.frame_count,
                "missed_frames": res.missed_frames,
                "hit_rate": res.hit_rate,
                "driven_video": p_cur.singer.driven_video,
                "side_by_side_video": p_cur.singer.side_by_side_video,
            }

        return _launch_gpu_task("虚拟人物专项驱动与同步调优", _do_drive, action_key="drive-avatar")

    @app.post("/api/actions/gen-i2v")
    def action_gen_i2v_api(req: I2VActionRequest | None = None) -> JSONResponse:
        proj = _load_project()
        gates = _compute_pipeline_gates(proj_dir, proj)
        _require_gate(gates["stage3_unlocked"], "请先保存前序步骤再生成动态短片。")
        body = req or I2VActionRequest()

        def _do_i2v(ev: threading.Event) -> dict[str, Any]:
            if ev.is_set():
                return {"cancelled": True}
            res = generate_i2v_clips(
                proj_dir,
                shot_ids=body.shot_ids,
                force=body.force,
                progress_cb=_report_progress,
            )
            return {
                "generated": res.generated,
                "skipped": res.skipped,
                "fallback_static": res.fallback_static,
                "backend": res.backend,
            }

        return _launch_gpu_task("生成勾选分镜动态短片 (I2V)", _do_i2v, action_key="gen-i2v")

    @app.post("/api/actions/render")
    def action_render_api() -> JSONResponse:
        if gpu_lock.locked():
            return JSONResponse(
                status_code=409,
                content={
                    "error_code": "ERR_TASK_ALREADY_RUNNING",
                    "detail": f"当前已有任务正在执行（{task_state.task_name}），为防 8GB 显存溢出请等待完成或先取消。",
                },
            )
        proj = _load_project()
        gates = _compute_pipeline_gates(proj_dir, proj)
        _require_gate(
            gates["stage4_render_unlocked"],
            "请先完成步骤一至步骤三的保存（并确保已上传有效音频/视频素材），再执行一键合成预览。",
        )

        def _do_render(ev: threading.Event) -> dict[str, Any]:
            if ev.is_set():
                return {"cancelled": True}
            p_cur = Project.load(pj_path)
            orchestrator._sync_audio_duration(p_cur)
            p_cur = Project.load(pj_path)

            # 1. 自动补齐缺失分镜底图（无 GPU/云端密钥时使用治愈水彩空白画纸平滑兜底）
            missing = [s for s in p_cur.shots if not s.image_path or not (proj_dir / s.image_path).exists()]
            if missing:
                _report_progress(12, f"正在补齐 {len(missing)} 镜缺失分镜原画...")
                try:
                    generate_story_images(proj_dir, backend="auto")
                    p_cur = Project.load(pj_path)
                except Exception:
                    shots_dir = proj_dir / "assets" / "shots"
                    shots_dir.mkdir(parents=True, exist_ok=True)
                    w, h = (768, 1344) if p_cur.aspect_ratio in ("9:16", "3:4") else (1344, 768)
                    for idx, s in enumerate(p_cur.shots):
                        if not s.image_path or not (proj_dir / s.image_path).exists():
                            out_png = shots_dir / f"{s.id}.png"
                            generate_blank_watercolor_backdrop(w, h, out_png, seed=s.seed or (77 + idx))
                            s.image_path = out_png.relative_to(proj_dir).as_posix()
                    p_cur.save(pj_path)

            # 2. 若开启虚拟人物模块且具备演唱视频，自动基于当前选定角色立绘执行驱动（已驱动且参数未变则复用）
            drv_warn: str | None = None
            if p_cur.virtual_module_enabled and p_cur.singer.source_video:
                _report_progress(25, "检查并驱动选定虚拟人物形象...")
                _, drv_warn = orchestrator.ensure_virtual_avatar_driven(
                    p_cur,
                    run_id=uuid.uuid4().hex[:10],
                    checkpoint=AgentCheckpoint.FINAL.value,
                    offline=run_sync_for_tests,
                    progress_cb=lambda pct, msg: _report_progress(min(54, 25 + int(pct * 0.28)), msg),
                )
                p_cur = Project.load(pj_path)
                if drv_warn:
                    with state_lock:
                        task_state.logs.append(f"[{time.strftime('%H:%M:%S')}] [提示] {drv_warn}")

            # 3. 对勾选动态短片但未生成的分镜自动执行 I2V（无密钥自动静默回退静态）
            if any(s.visual_mode == VisualMode.I2V_CLIP and not s.video_path for s in p_cur.shots):
                _report_progress(56, "正在生成勾选分镜的动态短片 (I2V)...")
                generate_i2v_clips(
                    proj_dir,
                    progress_cb=lambda pct, msg: _report_progress(min(74, 56 + int(pct * 0.18)), msg),
                )

            _report_progress(76, "正在通过 FFmpeg 合成最终 MV 视频与字幕...")
            out_mp4 = render_project(proj_dir, out_path=proj_dir / "output" / "preview.mp4", use_hw_accel=True)
            _report_progress(96, "正在保存工程状态与校验成片...")
            p_done = Project.load(pj_path)
            p_done.pipeline_state.stage4_rendered = True
            p_done.save(pj_path)
            result: dict[str, Any] = {"output_video": out_mp4.relative_to(proj_dir).as_posix()}
            if drv_warn:
                result["warning"] = drv_warn
            return result

        return _launch_gpu_task("一键合成预览 MV", _do_render, action_key="render")

    @app.post("/api/actions/export-jianying")
    def action_export_jy_api() -> JSONResponse:
        if gpu_lock.locked():
            return JSONResponse(
                status_code=409,
                content={
                    "error_code": "ERR_TASK_ALREADY_RUNNING",
                    "detail": f"当前已有任务正在执行（{task_state.task_name}），为防 8GB 显存溢出请等待完成或先取消。",
                },
            )
        proj = _load_project()
        gates = _compute_pipeline_gates(proj_dir, proj)
        _require_gate(
            gates["stage4_export_unlocked"],
            "请先完成「一键合成预览」并生成成片与短片后，再导出剪辑草稿。",
        )

        def _do_export(ev: threading.Event) -> dict[str, Any]:
            if ev.is_set():
                return {"cancelled": True}
            _report_progress(25, "正在导出透明复合相框轨与剪映多轨草稿...")
            res = export_jianying_draft(proj_dir)
            _report_progress(75, "正在打包剪映草稿压缩包供保存...")
            p_cur = Project.load(pj_path)
            safe_title = "".join(ch for ch in (p_cur.title.strip() or "Singsing_MV") if ch not in r'\/:*?"<>|').strip() or "Singsing_MV"
            zip_path = proj_dir / "output" / "jianying_draft_bundle.zip"
            zip_path.parent.mkdir(parents=True, exist_ok=True)
            folder_root = f"Singsing_{safe_title}"
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for fpath in sorted(res.draft_dir.rglob("*")):
                    if fpath.is_file():
                        arcname = f"{folder_root}/{fpath.relative_to(res.draft_dir).as_posix()}"
                        zf.write(fpath, arcname=arcname)
                preview_mp4 = proj_dir / "output" / "preview.mp4"
                if preview_mp4.is_file():
                    zf.write(preview_mp4, arcname=f"{folder_root}/{preview_mp4.name}")
            _report_progress(95, "剪映草稿已就绪，即将保存")
            return {
                "draft_dir": res.draft_dir.relative_to(proj_dir).as_posix(),
                "download_url": "/api/actions/export-jianying/download",
                "suggested_filename": f"{safe_title}_剪映草稿.zip",
                "composite_singer_path": (
                    res.composite_singer_path.relative_to(proj_dir).as_posix()
                    if res.composite_singer_path
                    else None
                ),
            }

        return _launch_gpu_task("导出剪辑透明合并轨草稿", _do_export, action_key="export-jianying")

    @app.get("/api/actions/export-jianying/download")
    def download_jianying_draft_api() -> FileResponse:
        proj = _load_project()
        zip_path = (proj_dir / "output" / "jianying_draft_bundle.zip").resolve()
        try:
            zip_path.relative_to(proj_dir)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="禁止访问越权路径。") from exc
        if not zip_path.exists() or not zip_path.is_file():
            raise HTTPException(status_code=404, detail="尚未导出剪映草稿压缩包，请先点击「导出剪辑草稿」。")
        safe_title = "".join(ch for ch in (proj.title.strip() or "Singsing_MV") if ch not in r'\/:*?"<>|').strip() or "Singsing_MV"
        dl_name = f"{safe_title}_剪映草稿.zip"
        encoded = quote(dl_name)
        return FileResponse(
            zip_path,
            media_type="application/zip",
            headers={
                "Content-Disposition": f"attachment; filename=\"singsing_jianying_draft.zip\"; filename*=UTF-8''{encoded}"
            },
        )

    @app.post("/api/actions/cancel")
    def action_cancel_api() -> dict[str, Any]:
        cancel_event.set()
        with state_lock:
            if task_state.status == "running":
                task_state.message = f"正在安全取消：{task_state.task_name}..."
                task_state.logs.append(f"[{time.strftime('%H:%M:%S')}] 收到取消信号，等待当前安全点收尾。")
        return {"cancel_requested": True, "status": task_state.status}

    @app.get("/api/tasks/current")
    def get_task_status_api() -> dict[str, Any]:
        with state_lock:
            return {
                "status": task_state.status,
                "task_name": task_state.task_name,
                "action_key": task_state.action_key,
                "progress": task_state.progress,
                "step_detail": task_state.step_detail,
                "message": task_state.message,
                "error_code": task_state.error_code,
                "logs": list(task_state.logs[-30:]),
                "last_result": dict(task_state.last_result),
                "updated_at": task_state.updated_at,
            }

    @app.get("/media/{rel_path:path}")
    def get_media_file(rel_path: str) -> FileResponse:
        target = (proj_dir / rel_path).resolve()
        try:
            target.relative_to(proj_dir)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="禁止访问工程目录之外的路径。") from exc
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="找不到指定媒体文件。")
        return FileResponse(target)

    @app.get("/api/agent/state")
    def agent_state_api() -> dict[str, Any]:
        proj = _load_project()
        return {
            **orchestrator.get_state(),
            **_build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode)),
        }

    @app.post("/api/agent/chat")
    def agent_chat_api(req: AgentChatRequest) -> JSONResponse:
        if not gpu_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={
                    "error_code": "ERR_TASK_ALREADY_RUNNING",
                    "detail": f"当前已有任务正在执行（{task_state.task_name}），请稍候再发送指令。",
                },
            )
        try:
            state = orchestrator.handle_chat(req.message, offline=req.offline)
            proj = _load_project()
            return JSONResponse(
                status_code=200,
                content={
                    **state,
                    **_build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode)),
                },
            )
        except FreeModelPolicyError as exc:
            return JSONResponse(status_code=403, content={"error_code": "ERR_MODEL_POLICY_BLOCKED", "detail": str(exc)})
        finally:
            gpu_lock.release()

    @app.post("/api/agent/confirm")
    def agent_confirm_api(req: AgentConfirmRequest | None = None) -> JSONResponse:
        body = req or AgentConfirmRequest()
        cur_sess = orchestrator._load_session()
        if cur_sess.checkpoint in (AgentCheckpoint.STORYBOARD, AgentCheckpoint.VISUALS):
            next_label = "生成画面预览" if cur_sess.checkpoint == AgentCheckpoint.STORYBOARD else "合成最终成片"

            def _do_confirm_heavy(ev: threading.Event) -> dict[str, Any]:
                if ev.is_set():
                    return {"cancelled": True}
                return orchestrator.confirm_checkpoint(
                    offline=body.offline,
                    visual_backend=body.visual_backend,
                    progress_cb=_report_progress,
                )

            return _launch_gpu_task(f"Agent 确认推进：{next_label}", _do_confirm_heavy, action_key="agent-confirm")

        if not gpu_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={
                    "error_code": "ERR_TASK_ALREADY_RUNNING",
                    "detail": f"当前已有任务正在执行（{task_state.task_name}），请等待完成。",
                },
            )
        try:
            state = orchestrator.confirm_checkpoint(offline=body.offline, visual_backend=body.visual_backend)
            proj = _load_project()
            return JSONResponse(
                status_code=200,
                content={
                    **state,
                    **_build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode)),
                },
            )
        except FreeModelPolicyError as exc:
            return JSONResponse(status_code=403, content={"error_code": "ERR_MODEL_POLICY_BLOCKED", "detail": str(exc)})
        finally:
            gpu_lock.release()

    @app.post("/api/agent/undo")
    def agent_undo_api() -> JSONResponse:
        if not gpu_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={
                    "error_code": "ERR_TASK_ALREADY_RUNNING",
                    "detail": f"当前已有任务正在执行（{task_state.task_name}），请等待完成。",
                },
            )
        try:
            state = orchestrator.undo_checkpoint()
            proj = _load_project()
            return JSONResponse(
                status_code=200,
                content={
                    **state,
                    **_build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode)),
                },
            )
        except ValueError as exc:
            return JSONResponse(
                status_code=400,
                content={"error_code": "ERR_AGENT_UNDO_UNAVAILABLE", "detail": str(exc)},
            )
        finally:
            gpu_lock.release()

    @app.post("/api/agent/reset")
    def agent_reset_api() -> dict[str, Any]:
        orchestrator.reset_session()
        proj = _load_project()
        return {
            **orchestrator.get_state(),
            **_build_project_payload(proj_dir, proj, demo_mode=bool(app.state.demo_mode)),
        }

    return app


def run_studio(
    project_dir: Path | str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    start_blank: bool = False,
) -> None:
    """启动绑定本机回环地址的翻唱视频工作台。"""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("出于本地隐私与素材安全约束，工作台仅允许监听本机回环地址（127.0.0.1）。")
    app = create_app(project_dir, start_blank=start_blank)
    uvicorn.run(app, host=host, port=port, log_level="info")
