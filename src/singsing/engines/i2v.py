"""全镜按需动态短片（图生视频 I2V）生产调度器。

特性：
1. 全镜自由按需：仅生成 `visual_mode == VisualMode.I2V_CLIP` 且未锁定的分镜；
2. 严守免费白名单：云端优先调用经过 `llm_policy` 三模态守卫核验的智谱 `cogvideox-flash`，
   拦截任何收费视频模型（如 `cogvideox-3` / `cogvideox-2` / `wan2.1-i2v`）；
3. 锁定保护 & 安全回退：定向请求已锁定分镜时抛 `ShotLockedError`；任意镜头网络/限流/离线失败时，
   保留原有静态原画并标记回退，绝不中断出片流程。
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from dotenv import load_dotenv
from rich.console import Console

from singsing.engines.story import ShotLockedError
from singsing.llm_policy import (
    FreeModelPolicyError,
    ZHIPU_DEFAULT_BASE_URL,
    ZHIPU_FREE_VIDEO_MODELS,
    validate_model_access,
)
from singsing.schemas import CameraMotion, Project, Shot, VisualMode

console = Console()


@dataclass(frozen=True)
class I2VGenResult:
    """按需动态短片生成统计结果。"""

    generated: list[str]
    skipped: list[str]
    fallback_static: list[str]
    backend: str


_MOTION_CAMERA_MAP: dict[CameraMotion, str] = {
    CameraMotion.ZOOM_IN: "smooth cinematic dolly-in camera advancing forward",
    CameraMotion.ZOOM_OUT: "slow graceful camera pull-back revealing expansive scenery",
    CameraMotion.PAN_LEFT: "smooth sweeping camera panning left across the landscape",
    CameraMotion.PAN_RIGHT: "smooth sweeping camera panning right across the landscape",
    CameraMotion.PAN_UP: "gentle upward camera tilt rising toward the luminous sky",
    CameraMotion.STATIC: "gentle floating parallax camera drift with lively environmental motion",
}

_ACTION_MOTION_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("马尾", "长发", "发丝", "女子", "年轻", "女孩", "ponytail", "hair", "woman", "girl"),
        "flowing hair strands and dress hem swaying visibly in the breeze, gentle graceful turn",
    ),
    (
        ("笑", "微笑", "回头", "回眸", "smile", "turning"),
        "warm sunlight ripples shimmering across face and petals drifting steadily through air",
    ),
    (
        ("路", "走", "前行", "牵手", "背影", "walk", "path", "lane", "bridge", "hand"),
        "silhouettes walking forward gently along the path while tree leaves and sunlit dust sway",
    ),
    (
        ("星", "夜", "月", "萤火", "墓碑", "star", "milky", "night", "firefl", "twilight"),
        "twinkling starlight, glowing fireflies rising steadily upward and soft night clouds drifting",
    ),
    (
        ("水", "湖", "河", "海", "船", "舟", "lake", "river", "sea", "boat"),
        "shimmering water ripples flowing across surface, gentle boat gliding forward in mist",
    ),
    (
        ("云", "风", "草", "花", "树", "蒲公英", "cloud", "wind", "grass", "petal", "dandelion"),
        "drifting watercolor clouds, swaying meadow grass and luminous floating petals sweeping across frame",
    ),
)


def synthesize_i2v_prompt(shot: Shot) -> str:
    """结合分镜已填动态提示词、运镜意图与画面主体动词，合成具备明显动态幅度的 I2V 运动指令。"""
    if shot.i2v_prompt and shot.i2v_prompt.strip():
        return shot.i2v_prompt.strip()

    cam_phrase = _MOTION_CAMERA_MAP.get(shot.camera_motion, _MOTION_CAMERA_MAP[CameraMotion.ZOOM_IN])
    combined_ctx = f"{shot.scene_description_zh} {shot.lyric_text} {shot.prompt_en}".lower()
    action_parts: list[str] = []
    for kws, phrase in _ACTION_MOTION_RULES:
        if any(k in combined_ctx for k in kws):
            action_parts.append(phrase)
            if len(action_parts) >= 2:
                break
    if not action_parts:
        action_parts.append(
            "drifting painted clouds, swaying foliage, floating golden light particles and visible atmospheric movement"
        )

    subject_brief = ", ".join(seg.strip() for seg in (shot.prompt_en or "").split(",")[:3] if seg.strip())
    parts = [cam_phrase, *action_parts]
    if subject_brief:
        parts.append(subject_brief)
    parts.append("fluid cinematic hand-drawn animation motion, smooth natural continuous movement")
    return ", ".join(parts)


def _encode_image_data_uri(img_path: Path) -> str:
    suffix = img_path.suffix.lower().lstrip(".")
    mime = "image/jpeg" if suffix in {"jpg", "jpeg"} else f"image/{suffix or 'png'}"
    b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _submit_and_poll_zhipu_video(
    image_path: Path,
    prompt: str,
    *,
    api_key: str,
    base_url: str,
    model: str,
    out_video: Path,
    poll_interval: float = 4.0,
    timeout_sec: float = 180.0,
) -> Path:
    """调用智谱免费异步视频生成 API (`cogvideox-flash`) 并轮询下载成品 MP4。"""
    safe_model = validate_model_access("zhipu", model, modality="video")
    base = base_url.rstrip("/")
    submit_url = f"{base}/videos/generations"
    payload = {
        "model": safe_model,
        "prompt": prompt or "smooth cinematic dolly-in camera, drifting clouds, floating golden particles and visible animated motion",
        "image_url": _encode_image_data_uri(image_path),
        "quality": os.environ.get("SINGSING_I2V_QUALITY", "speed").strip() or "speed",
    }
    req = urllib.request.Request(
        submit_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        submitted = json.loads(resp.read().decode("utf-8"))

    task_id = submitted.get("id") or submitted.get("task_id")
    if not task_id:
        raise RuntimeError(f"智谱视频任务提交响应缺少任务 ID: {submitted}")

    deadline = time.time() + timeout_sec
    video_url: str | None = None
    query_urls = [f"{base}/async-result/{task_id}", f"{base}/videos/generations/{task_id}"]
    while time.time() < deadline:
        time.sleep(poll_interval)
        res_data: dict | None = None
        last_err: Exception | None = None
        for qurl in query_urls:
            try:
                qreq = urllib.request.Request(
                    qurl,
                    headers={"Authorization": f"Bearer {api_key}"},
                    method="GET",
                )
                with urllib.request.urlopen(qreq, timeout=20.0) as qresp:
                    res_data = json.loads(qresp.read().decode("utf-8"))
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
        if res_data is None:
            raise RuntimeError(f"查询视频任务状态失败: {last_err}")

        status = str(res_data.get("task_status", "")).upper()
        if status == "SUCCESS":
            results = res_data.get("video_result") or []
            if results and isinstance(results[0], dict) and results[0].get("url"):
                video_url = str(results[0]["url"])
                break
            raise RuntimeError(f"智谱视频任务成功但缺少视频下载 URL: {res_data}")
        if status == "FAIL":
            raise RuntimeError(f"智谱视频任务生成失败: {res_data}")

    if not video_url:
        raise TimeoutError(f"等待智谱视频生成超时 (task_id={task_id})")

    out_video.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(video_url, timeout=90.0) as vresp:
        out_video.write_bytes(vresp.read())
    return out_video


def generate_i2v_clips(
    project_dir: Path | str,
    *,
    shot_ids: list[str] | None = None,
    backend: Literal["auto", "zhipu"] = "auto",
    video_model: str | None = None,
    force: bool = False,
    progress_cb: Callable[[int, str], None] | None = None,
) -> I2VGenResult:
    """按需为标记了 `VisualMode.I2V_CLIP` 的分镜生成动态视频短片，任意单镜失败自动回退静态原画。"""
    load_dotenv(override=False)
    proj_dir = Path(project_dir).resolve()
    pj_path = proj_dir / "project.json"
    project = Project.load(pj_path)

    target_set = set(shot_ids) if shot_ids else None
    if target_set is not None:
        known = {s.id for s in project.shots}
        unknown = sorted(target_set - known)
        if unknown:
            raise ValueError(f"[ERR_SHOT_ID_NOT_FOUND] 未找到指定分镜编号: {', '.join(unknown)}")

    model_name = (video_model or os.environ.get("SINGSING_VIDEO_MODEL", ZHIPU_FREE_VIDEO_MODELS[0])).strip()
    # 严格免费三模态守卫：如果显式指定收费视频模型，立即抛 FreeModelPolicyError 阻断
    safe_model = validate_model_access("zhipu", model_name, modality="video")
    zhipu_key = os.environ.get("ZHIPU_API_KEY", "").strip()
    zhipu_base = os.environ.get("ZHIPU_BASE_URL", ZHIPU_DEFAULT_BASE_URL).strip() or ZHIPU_DEFAULT_BASE_URL

    chosen_backend = f"zhipu/{safe_model}" if zhipu_key else "static-fallback-only"
    shots_dir = proj_dir / "assets" / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    generated: list[str] = []
    skipped: list[str] = []
    fallback_static: list[str] = []

    eligible_shots = [
        s
        for s in project.shots
        if (target_set is None or s.id in target_set) and s.visual_mode == VisualMode.I2V_CLIP
    ]
    total_eligible = max(1, len(eligible_shots))
    done_eligible = 0

    for shot in project.shots:
        if target_set is not None and shot.id not in target_set:
            continue
        if shot.visual_mode != VisualMode.I2V_CLIP:
            skipped.append(shot.id)
            continue
        if shot.locked:
            if target_set is not None:
                raise ShotLockedError(f"[ERR_SHOT_LOCKED] 分镜 {shot.id} 已锁定，请先解锁后再生成动态短片。")
            skipped.append(shot.id)
            done_eligible += 1
            continue

        out_mp4 = shots_dir / f"{shot.id}_i2v.mp4"
        if out_mp4.exists() and not force and target_set is None:
            shot.video_path = out_mp4.relative_to(proj_dir).as_posix()
            skipped.append(shot.id)
            done_eligible += 1
            continue

        if not shot.image_path or not (proj_dir / shot.image_path).exists():
            console.print(f"[yellow]分镜 {shot.id} 尚无基础静态原画，保留静态模式等待先生成原画。[/yellow]")
            shot.video_path = None
            fallback_static.append(shot.id)
            done_eligible += 1
            continue

        if not zhipu_key:
            console.print(f"[yellow]未配置 ZHIPU_API_KEY，分镜 {shot.id} 自动安全回退至静态 2.5D 运镜。[/yellow]")
            shot.video_path = None
            fallback_static.append(shot.id)
            done_eligible += 1
            continue

        prompt = synthesize_i2v_prompt(shot)
        shot.i2v_prompt = prompt
        if progress_cb is not None:
            pct = min(95, int((done_eligible / total_eligible) * 90) + 5)
            progress_cb(pct, f"生成动态短片 {shot.id} ({done_eligible + 1}/{total_eligible})...")
        try:
            console.print(f"[cyan]正在按需生成动态短片[/cyan] {shot.id} ({chosen_backend})...")
            _submit_and_poll_zhipu_video(
                (proj_dir / shot.image_path).resolve(),
                prompt,
                api_key=zhipu_key,
                base_url=zhipu_base,
                model=safe_model,
                out_video=out_mp4,
            )
            shot.video_path = out_mp4.relative_to(proj_dir).as_posix()
            generated.append(shot.id)
        except FreeModelPolicyError:
            raise
        except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
            console.print(
                f"[yellow]分镜 {shot.id} 动态短片生成失败（{exc}），已安全回退至静态 2.5D 原画，不中断成片流程。[/yellow]"
            )
            shot.video_path = None
            fallback_static.append(shot.id)
        finally:
            done_eligible += 1
            if progress_cb is not None:
                pct = min(98, int((done_eligible / total_eligible) * 95))
                progress_cb(pct, f"动态短片进度 ({done_eligible}/{total_eligible})")

    project.save(pj_path)
    return I2VGenResult(
        generated=generated,
        skipped=skipped,
        fallback_static=fallback_static,
        backend=chosen_backend,
    )
