"""故事分镜原画生成引擎（Level 3：支持 ComfyUI HTTP API、云端 OpenAI 图像 API、本地 RTX GPU Diffusers 与单镜重抽/锁定）。"""

from __future__ import annotations

import base64
import copy
import json
import os
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from rich.console import Console

from singsing.config import REPO_ROOT, get_canvas_preset
from singsing.engines.liveportrait import resolve_ml_python
from singsing.llm_policy import (
    ZHIPU_DEFAULT_BASE_URL,
    ZHIPU_FREE_IMAGE_MODELS,
    detect_provider,
    validate_model_access,
)
from singsing.render.assets import generate_blank_watercolor_backdrop
from singsing.schemas import FramePosition, Project, Shot

console = Console()

DEFAULT_WORKFLOW_PATH = REPO_ROOT / "workflows" / "story_t2i_sdxl.json"
DEFAULT_LOCAL_DIFFUSERS_MODEL = "segmind/SSD-1B"


class ShotLockedError(ValueError):
    """[ERR_SHOT_LOCKED] 当定向重绘或强制覆盖已锁定分镜时抛出。"""
DEFAULT_NEGATIVE_PROMPT = (
    "text, watermark, signature, logo, photo, photorealistic, 3d render, close-up human face, "
    "deformed, oversaturated, neon harsh contrast, cropped frame, border, split screen, frame"
)


@dataclass(frozen=True)
class StoryGenResult:
    """分镜原画批量/单镜生成结果。"""

    generated: list[str]
    skipped: list[str]
    backend: str


class ComfyUIClient:
    """极简零额外依赖的 ComfyUI HTTP API 客户端（支持 Prompt/Seed 注入、轮询与原图拉取）。"""

    def __init__(self, base_url: str = "http://127.0.0.1:8188", timeout_sec: float = 180.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.client_id = f"singsing-{uuid.uuid4().hex[:8]}"

    def is_alive(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base_url}/system_stats", timeout=3.0) as resp:
                return resp.status == 200
        except Exception:  # noqa: BLE001
            return False

    def prepare_workflow(
        self,
        template: dict,
        *,
        prompt_en: str,
        negative_prompt: str,
        width: int,
        height: int,
        seed: int,
    ) -> dict:
        """按标准占位标记或节点类型将 Prompt / 尺寸 / Seed 注入 ComfyUI API Workflow JSON。"""
        wf = copy.deepcopy(template)
        for _nid, node in wf.items():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            ctype = str(node.get("class_type", ""))
            if ctype == "CLIPTextEncode":
                txt = str(inputs.get("text", ""))
                if "__NEGATIVE__" in txt:
                    inputs["text"] = negative_prompt
                elif "__POSITIVE__" in txt:
                    inputs["text"] = prompt_en
            elif ctype in ("EmptyLatentImage", "EmptySD3LatentImage"):
                inputs["width"] = width
                inputs["height"] = height
            elif ctype in ("KSampler", "KSamplerAdvanced"):
                if "seed" in inputs:
                    inputs["seed"] = int(seed)
                if "noise_seed" in inputs:
                    inputs["noise_seed"] = int(seed)
        return wf

    def generate_image(
        self,
        workflow_path: Path,
        *,
        prompt_en: str,
        width: int,
        height: int,
        seed: int,
        out_path: Path,
        negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    ) -> Path:
        template = json.loads(workflow_path.read_text(encoding="utf-8"))
        wf = self.prepare_workflow(
            template,
            prompt_en=prompt_en,
            negative_prompt=negative_prompt,
            width=width,
            height=height,
            seed=seed,
        )

        payload = json.dumps({"prompt": wf, "client_id": self.client_id}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/prompt",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            queued = json.loads(resp.read().decode("utf-8"))
        prompt_id = queued["prompt_id"]

        deadline = time.time() + self.timeout_sec
        image_meta: dict | None = None
        while time.time() < deadline:
            with urllib.request.urlopen(f"{self.base_url}/history/{prompt_id}", timeout=10.0) as hresp:
                hist = json.loads(hresp.read().decode("utf-8"))
            if prompt_id in hist:
                outputs = hist[prompt_id].get("outputs", {})
                for node_out in outputs.values():
                    imgs = node_out.get("images")
                    if imgs:
                        image_meta = imgs[0]
                        break
                if image_meta:
                    break
            time.sleep(1.0)

        if not image_meta:
            raise TimeoutError(f"ComfyUI 出图超时 (prompt_id={prompt_id})")

        query = urllib.parse.urlencode(
            {
                "filename": image_meta["filename"],
                "subfolder": image_meta.get("subfolder", ""),
                "type": image_meta.get("type", "output"),
            }
        )
        with urllib.request.urlopen(f"{self.base_url}/view?{query}", timeout=30.0) as vresp:
            img_bytes = vresp.read()

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(img_bytes)
        return out_path


def _generate_via_openai_image(
    prompt_en: str,
    aspect_ratio: str,
    out_path: Path,
    *,
    api_key: str,
    base_url: str,
    model: str,
) -> Path:
    provider = detect_provider(base_url)
    safe_model = validate_model_access(provider, model, modality="image")

    if provider == "zhipu":
        zhipu_sizes = {
            "9:16": "768x1344",
            "16:9": "1344x768",
            "3:4": "896x1152",
            "4:3": "1152x896",
        }
        size = zhipu_sizes.get(aspect_ratio, "768x1344")
        body_obj = {
            "model": safe_model,
            "prompt": prompt_en,
            "size": size,
            "quality": "standard",
        }
    else:
        size = "1024x1536" if aspect_ratio in ("9:16", "3:4") else "1536x1024"
        body_obj = {
            "model": safe_model,
            "prompt": prompt_en,
            "size": size,
            "n": 1,
            "response_format": "b64_json",
        }

    endpoint = base_url.rstrip("/") + "/images/generations"
    payload = json.dumps(body_obj).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    item = data["data"][0]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if "b64_json" in item:
        out_path.write_bytes(base64.b64decode(item["b64_json"]))
    elif "url" in item:
        with urllib.request.urlopen(item["url"], timeout=60.0) as ir:
            out_path.write_bytes(ir.read())
    else:
        raise RuntimeError(f"图像 API 返回格式未知: {list(item)}")
    return out_path


def _resolve_local_gpu_python() -> Path | None:
    """探测具备 CUDA + diffusers 的本地隔离 Python 解释器路径（优先 Conda singsing-ml）。"""
    return resolve_ml_python(optional=True)


def _run_local_diffusers_batch(
    jobs: list[dict],
    *,
    python_exe: Path,
    model_id: str,
    steps: int = 26,
    guidance: float = 7.5,
) -> None:
    """在独立 CUDA 虚拟环境中一次性加载模型并批量渲染所有待生成分镜（避免重复加载权重）。"""
    worker_script = Path(__file__).with_name("story_diffusers_worker.py")
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(jobs, tf, ensure_ascii=False, indent=2)
        manifest_path = Path(tf.name)

    try:
        cmd = [
            str(python_exe),
            str(worker_script),
            "--manifest",
            str(manifest_path),
            "--model",
            model_id,
            "--steps",
            str(steps),
            "--guidance",
            str(guidance),
        ]
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        proc = subprocess.run(cmd, env=env, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"本地 GPU Diffusers 生图 Worker 执行失败（exit={proc.returncode}）。")
    finally:
        manifest_path.unlink(missing_ok=True)


def generate_story_images(
    project_dir: Path | str,
    *,
    backend: Literal["auto", "comfyui", "zhipu", "openai", "local"] = "auto",
    shot_ids: list[str] | None = None,
    force: bool = False,
    workflow_path: Path | None = None,
    comfyui_url: str | None = None,
    local_model: str | None = None,
    steps: int = 26,
    ref_image: Path | str | None = None,
    ref_strength: float | None = None,
) -> StoryGenResult:
    """按 project.json 批量或单镜生成日系治愈水彩分镜原画，严格执行锁定保护并支持主角参考图控制。"""
    load_dotenv()
    proj_dir = Path(project_dir).resolve()
    pj_path = proj_dir / "project.json"
    project = Project.load(pj_path)
    project.apply_orchestration_to_shots()
    preset = get_canvas_preset(project.aspect_ratio)

    if ref_image is not None:
        ref_src = Path(ref_image).resolve()
        if not ref_src.exists():
            raise FileNotFoundError(f"找不到主角外观参考图: {ref_src}")
        media_dir = proj_dir / "assets" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        dst_ref = media_dir / f"character_ref{ref_src.suffix.lower()}"
        if ref_src != dst_ref:
            import shutil

            shutil.copy2(ref_src, dst_ref)
        project.reference_image_path = dst_ref.relative_to(proj_dir).as_posix()
    if ref_strength is not None:
        project.reference_strength = max(0.0, min(1.0, float(ref_strength)))

    ref_abs: Path | None = None
    if project.reference_image_path:
        cand_ref = (proj_dir / project.reference_image_path).resolve()
        if cand_ref.exists():
            ref_abs = cand_ref

    # SDXL / SSD-1B / CogView 友好分辨率（覆盖 9:16 / 16:9 / 3:4 / 4:3）
    story_sizes = {
        "9:16": (768, 1344),
        "16:9": (1344, 768),
        "3:4": (896, 1152),
        "4:3": (1152, 896),
    }
    gen_w, gen_h = story_sizes.get(preset.aspect_ratio, (768, 1344))

    target_set = set(shot_ids) if shot_ids else None
    if target_set is not None:
        existing_ids = {s.id for s in project.shots}
        unknown = sorted(target_set - existing_ids)
        if unknown:
            raise ValueError(f"[ERR_SHOT_ID_NOT_FOUND] 未找到指定分镜编号: {', '.join(unknown)}")
        for shot in project.shots:
            if shot.id in target_set and shot.locked:
                raise ShotLockedError(f"[ERR_SHOT_LOCKED] 分镜 {shot.id} 已处于锁定状态，请先解锁后再单镜重抽。")

    shots_dir = proj_dir / "assets" / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    pending: list[tuple[Shot, Path, str, int]] = []
    generated: list[str] = []
    skipped: list[str] = []
    for idx, shot in enumerate(project.shots):
        if target_set is not None and shot.id not in target_set:
            continue
        if shot.locked:
            skipped.append(shot.id)
            continue

        out_img = shots_dir / f"{shot.id}.png"
        if out_img.exists() and not force and target_set is None:
            skipped.append(shot.id)
            continue

        # 空白开场记忆镜（STAGE_CENTER 且无歌词）直接绘制纯净暖象牙水彩空白底图，避免模型画出多余杂物抢夺人物神态
        if shot.frame_position == FramePosition.STAGE_CENTER and not (shot.lyric_text or "").strip():
            generate_blank_watercolor_backdrop(preset.width, preset.height, out_img, seed=shot.seed or 77)
            shot.image_path = out_img.relative_to(proj_dir).as_posix()
            generated.append(shot.id)
            console.print(f"[green]已生成空白水彩记忆背景[/green] {shot.id} -> {shot.image_path}")
            continue

        prompt = shot.prompt_en.strip()
        if not prompt:
            from singsing.director.storyboard import (
                STYLE_ANCHOR_EN,
                _composition_hint_for_slot,
                _inject_character_card,
                translate_zh_to_prompt_en,
            )

            base_scene_en = translate_zh_to_prompt_en(shot.scene_description_zh, kind="scene")
            char_anchor_en = (
                translate_zh_to_prompt_en(project.character_card_zh, kind="character")
                if project.character_card_zh.strip()
                else ""
            )
            comp_hint = _composition_hint_for_slot(shot.frame_position)
            prompt = _inject_character_card(
                f"{base_scene_en}, {comp_hint}, {STYLE_ANCHOR_EN}" if base_scene_en else f"{comp_hint}, {STYLE_ANCHOR_EN}",
                char_anchor_en,
                shot,
            )
            shot.prompt_en = prompt
        seed = shot.seed if shot.seed is not None else (202600 + (idx + 1) * 17)
        pending.append((shot, out_img, prompt, seed))

    if not pending:
        project.save(pj_path)
        return StoryGenResult(generated=generated, skipped=skipped, backend="blank-only" if generated else "skipped-all")

    # 仅在确实存在需要生图模型渲染的镜头时再校验与连接重型后端
    url = (comfyui_url or os.environ.get("SINGSING_COMFYUI_URL", "http://127.0.0.1:8188")).strip()
    wf_file = (workflow_path or DEFAULT_WORKFLOW_PATH).resolve()
    zhipu_key = os.environ.get("ZHIPU_API_KEY", "").strip()
    zhipu_base = (os.environ.get("ZHIPU_BASE_URL", ZHIPU_DEFAULT_BASE_URL).strip() or ZHIPU_DEFAULT_BASE_URL)
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    api_base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
    img_model = os.environ.get("SINGSING_IMAGE_MODEL", ZHIPU_FREE_IMAGE_MODELS[0]).strip()
    diffusers_model = (
        local_model or os.environ.get("SINGSING_LOCAL_DIFFUSERS_MODEL", DEFAULT_LOCAL_DIFFUSERS_MODEL)
    ).strip()
    local_py = _resolve_local_gpu_python()

    chosen: str
    client = ComfyUIClient(base_url=url)
    if backend == "comfyui":
        if not client.is_alive():
            raise ConnectionError(f"无法连接 ComfyUI 服务 ({url})，请先启动 ComfyUI。")
        chosen = "comfyui"
    elif backend == "zhipu":
        if not zhipu_key:
            raise ValueError("未配置 ZHIPU_API_KEY，无法调用智谱 CogView-3-Flash 免费生图。")
        safe_zhipu_img = validate_model_access("zhipu", img_model, modality="image")
        chosen = f"zhipu/{safe_zhipu_img}"
    elif backend == "openai":
        if not api_key:
            raise ValueError("未配置 OPENAI_API_KEY，无法调用云端生图 API。")
        det = detect_provider(api_base)
        safe_api_img = validate_model_access(det, img_model, modality="image")
        chosen = f"{det}/{safe_api_img}"
    elif backend == "local":
        if local_py is None:
            raise RuntimeError("未找到可用的本地 CUDA Python 环境（可通过 SINGSING_ML_PYTHON 指定）。")
        chosen = f"local/{diffusers_model}"
    else:
        if client.is_alive():
            chosen = "comfyui"
        elif local_py is not None:
            chosen = f"local/{diffusers_model}"
        elif zhipu_key:
            safe_zhipu_img = validate_model_access("zhipu", img_model, modality="image")
            chosen = f"zhipu/{safe_zhipu_img}"
        elif api_key:
            det = detect_provider(api_base)
            safe_api_img = validate_model_access(det, img_model, modality="image")
            chosen = f"{det}/{safe_api_img}"
        else:
            raise RuntimeError(
                f"未检测到运行中的本地 ComfyUI ({url})、本地 Conda `singsing-ml` 环境或智谱免费图像 Key。\n"
                "提示：请运行 `scripts/setup_ml_env.ps1` 或在 .env 中配置 ZHIPU_API_KEY。"
            )

    if pending and ref_abs is not None and not chosen.startswith("local/"):
        console.print(
            f"[yellow]提示：当前后端 {chosen} 不支持像素级参考图注入，已自动由全局固定角色外观卡引导人物一致性。[/yellow]"
        )

    if pending and chosen.startswith("local/"):
        assert local_py is not None
        console.print(
            f"[cyan]启动本地 RTX GPU Diffusers 引擎[/cyan] ({diffusers_model}"
            f"{' + IP-Adapter' if (ref_abs and project.reference_strength > 0) else ''}) "
            f"批量生成 {len(pending)} 张 {gen_w}×{gen_h} 水彩原画..."
        )
        jobs = [
            {
                "id": shot.id,
                "prompt": prompt,
                "negative_prompt": DEFAULT_NEGATIVE_PROMPT,
                "width": gen_w,
                "height": gen_h,
                "seed": seed,
                "steps": steps,
                "out_path": str(out_img),
                "reference_image": str(ref_abs) if ref_abs is not None else None,
                "reference_strength": float(project.reference_strength),
            }
            for shot, out_img, prompt, seed in pending
        ]
        _run_local_diffusers_batch(jobs, python_exe=local_py, model_id=diffusers_model, steps=steps)
        for shot, out_img, _prompt, seed in pending:
            shot.image_path = out_img.relative_to(proj_dir).as_posix()
            shot.seed = seed
            generated.append(shot.id)
    else:
        for shot, out_img, prompt, seed in pending:
            console.print(f"[cyan]正在生成分镜原画[/cyan] {shot.id} ({chosen}, seed={seed})...")
            if chosen == "comfyui":
                client.generate_image(
                    wf_file,
                    prompt_en=prompt,
                    width=gen_w,
                    height=gen_h,
                    seed=seed,
                    out_path=out_img,
                )
            elif chosen.startswith("zhipu/"):
                _generate_via_openai_image(
                    prompt,
                    project.aspect_ratio,
                    out_img,
                    api_key=zhipu_key,
                    base_url=zhipu_base,
                    model=img_model,
                )
            else:
                _generate_via_openai_image(
                    prompt,
                    project.aspect_ratio,
                    out_img,
                    api_key=api_key,
                    base_url=api_base,
                    model=img_model,
                )

            shot.image_path = out_img.relative_to(proj_dir).as_posix()
            shot.seed = seed
            generated.append(shot.id)

    project.apply_orchestration_to_shots()
    project.save(pj_path)
    return StoryGenResult(generated=generated, skipped=skipped, backend=chosen)
