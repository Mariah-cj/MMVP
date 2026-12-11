"""FasterLivePortrait 虚拟形象驱动引擎（跨隔离 venv 子进程桥接）。

将已验证的卡通/手绘形象驱动参数（5 点校准兜底、温和眨眼、唇部开合增益、头帽双耳双肩耦合摆动）
正式封装进 Singsing 工程，供 `singsing drive-avatar` 与后续流水线直接调用。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image
from rich.console import Console

from singsing.config import REPO_ROOT

console = Console()

DEFAULT_FL_ROOT = REPO_ROOT / ".ml" / "FasterLivePortrait"


def _default_conda_ml_python() -> Path:
    """自动探测 Conda `singsing-ml` 解释器，避免在仓库中硬编码私人绝对路径（C-6）。"""
    env_name = "singsing-ml"
    conda_exe = os.environ.get("CONDA_EXE", "").strip()
    if conda_exe:
        cand = Path(conda_exe).resolve().parent.parent / "envs" / env_name / "python.exe"
        if cand.exists():
            return cand
    conda_prefix = os.environ.get("CONDA_PREFIX", "").strip()
    if conda_prefix:
        cand = Path(conda_prefix).resolve().parent.parent / "envs" / env_name / "python.exe"
        if cand.exists():
            return cand
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    for base in (home / "miniconda3", home / "anaconda3", Path("C:/ProgramData/miniconda3"), Path("C:/ProgramData/anaconda3")):
        cand = base / "envs" / env_name / "python.exe"
        if cand.exists():
            return cand
    return home / "miniconda3" / "envs" / env_name / "python.exe"


DEFAULT_CONDA_ML_PYTHON = _default_conda_ml_python()
DEFAULT_AVATAR_PATH = REPO_ROOT / "assets" / "avatars" / "ggbond_classic_early.png"
WORKER_SCRIPT = Path(__file__).resolve().with_name("liveportrait_worker.py")


def get_default_avatar_path() -> Path:
    """返回系统唯一内置的早期猪猪侠定稿头像路径。"""
    return DEFAULT_AVATAR_PATH


def resolve_project_avatar_path(
    project_dir: Path | str,
    selected_avatar_path: str | None = None,
    singer_avatar_image: str | None = None,
) -> Path:
    """统一按优先级解析虚拟歌手立绘路径：选定角色库立绘 > 工程内 avatar_image > 内置默认头像。"""
    proj_dir = Path(project_dir).resolve()
    avatars_dir = (REPO_ROOT / "assets" / "avatars").resolve()

    def _try_candidate(raw: str | None) -> Path | None:
        if not raw or not str(raw).strip():
            return None
        clean = str(raw).strip()
        # 1) 直接在公共角色库查找文件名（防止路径穿越）
        if "/" not in clean and "\\" not in clean:
            cand_lib = (avatars_dir / clean).resolve()
            if cand_lib.parent == avatars_dir and cand_lib.exists():
                return cand_lib
        # 2) 工程相对路径
        cand_proj = (proj_dir / clean).resolve()
        try:
            cand_proj.relative_to(proj_dir)
            if cand_proj.exists():
                return cand_proj
        except ValueError:
            pass
        # 3) 仓库相对路径（如 assets/avatars/xxx.png）
        cand_repo = (REPO_ROOT / clean).resolve()
        try:
            cand_repo.relative_to(REPO_ROOT.resolve())
            if cand_repo.exists():
                return cand_repo
        except ValueError:
            pass
        return None

    for candidate in (selected_avatar_path, singer_avatar_image):
        found = _try_candidate(candidate)
        if found is not None:
            return found
    return get_default_avatar_path().resolve()


def prepare_avatar_portrait_square(
    avatar_image: Path | str,
    out_image: Path | str,
    *,
    target_size: int = 768,
) -> Path:
    """对宽幅或全身立绘自动裁切居中 1:1 头像半身框，确保卡通五点关键点准确落在面部。

    - 若原图本身已接近 1:1 且主体饱满（如内置猪猪侠定稿头像），直接返回原图路径零改动；
    - 若原图为 16:9 宽幅或全身像（含大面积纯色留白），自动定位前景包围盒并聚焦头肩区域生成 1:1 RGB 图。
    """
    src_p = Path(avatar_image).resolve()
    out_p = Path(out_image).resolve()
    with Image.open(src_p) as im:
        w, h = im.size
        rgba = im.convert("RGBA")
        arr = np.asarray(rgba, dtype=np.uint8)

    alpha = arr[:, :, 3]
    has_transparency = bool(np.any(alpha < 240))
    if has_transparency:
        fg_mask = alpha > 24
        bg_rgb = np.array([247, 243, 234], dtype=np.uint8)
    else:
        corners = np.stack(
            [arr[0, 0, :3], arr[0, w - 1, :3], arr[h - 1, 0, :3], arr[h - 1, w - 1, :3]],
            axis=0,
        ).astype(np.float32)
        bg_rgb_f = np.median(corners, axis=0)
        bg_rgb = np.clip(np.round(bg_rgb_f), 0, 255).astype(np.uint8)
        diff = np.abs(arr[:, :, :3].astype(np.float32) - bg_rgb_f).max(axis=2)
        fg_mask = diff > 18.0

    ys, xs = np.where(fg_mask)
    if len(xs) < 64 or len(ys) < 64:
        return src_p

    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    fg_w = max(1, x1 - x0 + 1)
    fg_h = max(1, y1 - y0 + 1)

    aspect_diff = abs((w / max(1.0, float(h))) - 1.0)
    needs_crop = (
        aspect_diff > 0.12
        or (fg_w / max(1.0, float(w))) < 0.62
        or (fg_h / max(1.0, float(fg_w))) > 1.25
    )
    if not needs_crop:
        return src_p

    # 全身立绘聚焦上半身（头帽 + 脸 + 双肩），让五点关键点自然落在眼鼻嘴中央
    is_full_body = fg_h > fg_w * 1.15
    focus_h = int(round(min(fg_h, max(fg_w * 0.96, fg_h * 0.60)))) if is_full_body else fg_h
    cx = (x0 + x1) / 2.0
    cy = y0 + focus_h * (0.48 if is_full_body else 0.50)
    side = int(round(max(fg_w, focus_h) * (1.16 if is_full_body else 1.20)))
    side = max(128, side)

    # 先将透明区域铺上柔和背景色
    rgb_canvas = np.empty((h, w, 3), dtype=np.uint8)
    rgb_canvas[:, :] = bg_rgb
    a_norm = (alpha.astype(np.float32) / 255.0)[:, :, None]
    rgb_canvas = np.clip(
        arr[:, :, :3].astype(np.float32) * a_norm + rgb_canvas.astype(np.float32) * (1.0 - a_norm),
        0,
        255,
    ).astype(np.uint8)

    left = int(round(cx - side / 2.0))
    top = int(round(cy - side / 2.0))
    square = np.empty((side, side, 3), dtype=np.uint8)
    square[:, :] = bg_rgb

    src_x0 = max(0, left)
    src_y0 = max(0, top)
    src_x1 = min(w, left + side)
    src_y1 = min(h, top + side)
    if src_x1 > src_x0 and src_y1 > src_y0:
        dst_x0 = src_x0 - left
        dst_y0 = src_y0 - top
        square[dst_y0 : dst_y0 + (src_y1 - src_y0), dst_x0 : dst_x0 + (src_x1 - src_x0)] = rgb_canvas[
            src_y0:src_y1, src_x0:src_x1
        ]

    out_im = Image.fromarray(square, mode="RGB")
    if target_size > 0 and side != target_size:
        out_im = out_im.resize((target_size, target_size), Image.Resampling.LANCZOS)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_im.save(out_p, format="PNG")
    return out_p


class AvatarDrivePreset(str, Enum):
    """不同虚拟形象类型的实测驱动预设。"""

    CARTOON_HOOD = "cartoon_hood"  # 带连帽头套/耳朵/徽章的经典卡通形象（如猪猪侠）
    ANIME_FACE = "anime_face"  # 日系水彩/二次元拟人头像（无紧贴帽檐遮挡）
    HUMAN = "human"  # 写实人像


# 默认 5 点归一化兜底坐标（左右眼、鼻尖、左右嘴角），校准自内置早期猪猪侠定稿图
DEFAULT_CARTOON_PT5: list[list[float]] = [
    [0.348, 0.435],
    [0.652, 0.435],
    [0.500, 0.525],
    [0.355, 0.630],
    [0.645, 0.630],
]

DEFAULT_ANIME_PT5: list[list[float]] = [
    [0.370, 0.480],
    [0.630, 0.480],
    [0.500, 0.580],
    [0.420, 0.665],
    [0.580, 0.665],
]


@dataclass
class LivePortraitOptions:
    """FasterLivePortrait 精细驱动参数。"""

    preset: AvatarDrivePreset = AvatarDrivePreset.CARTOON_HOOD
    size: int = 512
    src_scale: float = 2.12
    src_vy_ratio: float = 0.01
    driving_multiplier: float = 1.40
    flag_relative_motion: bool = False
    flag_normalize_lip: bool = False
    flag_eye_retargeting: bool = True
    flag_lip_retargeting: bool = True
    eye_retarget_scale: float = 0.85
    lip_boost: float = 2.15
    expression_scale: float = 1.25
    inner_pose_scale: float = 0.34
    enable_coupled_rig: bool = True
    rig_roll_scale: float = 0.52
    rig_yaw_px: float = 1.35
    rig_pitch_px: float = 0.90
    ear_bounce_scale: float = 0.55
    breath_amp: float = 0.011
    pad_top_ratio: float = 0.21
    pad_side_ratio: float = 0.105
    fallback_pt5_norm: list[list[float]] | None = None

    @classmethod
    def from_preset(cls, preset: AvatarDrivePreset, size: int = 512) -> "LivePortraitOptions":
        if preset == AvatarDrivePreset.CARTOON_HOOD:
            return cls(
                preset=preset,
                size=size,
                src_scale=2.12,
                src_vy_ratio=0.01,
                driving_multiplier=1.40,
                eye_retarget_scale=0.85,
                lip_boost=2.15,
                expression_scale=1.25,
                inner_pose_scale=0.34,
                enable_coupled_rig=True,
                ear_bounce_scale=0.55,
                fallback_pt5_norm=DEFAULT_CARTOON_PT5,
            )
        if preset == AvatarDrivePreset.ANIME_FACE:
            return cls(
                preset=preset,
                size=size,
                src_scale=2.30,
                src_vy_ratio=-0.06,
                driving_multiplier=1.12,
                eye_retarget_scale=0.65,
                lip_boost=1.45,
                inner_pose_scale=0.42,
                enable_coupled_rig=True,
                rig_roll_scale=0.35,
                ear_bounce_scale=0.0,
                fallback_pt5_norm=DEFAULT_ANIME_PT5,
            )
        return cls(
            preset=AvatarDrivePreset.HUMAN,
            size=size,
            src_scale=2.30,
            src_vy_ratio=-0.12,
            driving_multiplier=1.0,
            flag_relative_motion=True,
            flag_normalize_lip=True,
            flag_eye_retargeting=False,
            flag_lip_retargeting=False,
            eye_retarget_scale=1.0,
            lip_boost=1.0,
            inner_pose_scale=1.0,
            enable_coupled_rig=False,
            fallback_pt5_norm=None,
        )

    def apply_motion_controls(
        self,
        *,
        lip_amplitude: float = 1.0,
        head_motion_amplitude: float = 1.0,
        expression_amplitude: float = 1.0,
        eye_blink_amplitude: float = 1.0,
    ) -> "LivePortraitOptions":
        """按创作者四项滑块倍率同步缩放口型、表情生动度、眨眼与头帽摆动幅度。"""
        lip_amp = max(0.3, min(2.0, float(lip_amplitude)))
        head_amp = max(0.0, min(2.0, float(head_motion_amplitude)))
        exp_amp = max(0.3, min(2.0, float(expression_amplitude)))
        eye_amp = max(0.0, min(2.0, float(eye_blink_amplitude)))
        self.lip_boost = round(self.lip_boost * lip_amp, 3)
        self.expression_scale = round(self.expression_scale * exp_amp, 3)
        self.eye_retarget_scale = round(self.eye_retarget_scale * eye_amp, 3)
        self.inner_pose_scale = round(self.inner_pose_scale * head_amp, 3)
        self.rig_roll_scale = round(self.rig_roll_scale * head_amp, 3)
        self.rig_yaw_px = round(self.rig_yaw_px * head_amp, 3)
        self.rig_pitch_px = round(self.rig_pitch_px * head_amp, 3)
        self.ear_bounce_scale = round(self.ear_bounce_scale * head_amp, 3)
        if head_amp <= 0.001:
            self.enable_coupled_rig = False
        return self


@dataclass(frozen=True)
class DriveAvatarResult:
    """虚拟形象驱动输出结果。"""

    video_path: Path
    side_by_side_path: Path | None
    frame_count: int
    missed_frames: int
    fps: float
    elapsed_sec: float

    @property
    def hit_rate(self) -> float:
        """驱动帧人脸有效检出命中率（0.0~1.0）。"""
        if self.frame_count <= 0:
            return 0.0
        return round(max(0, self.frame_count - self.missed_frames) / self.frame_count, 3)


def resolve_fl_root(fl_root: Path | None = None) -> Path:
    """解析 FasterLivePortrait 根目录（优先参数 > 环境变量 > 项目内 .ml/FasterLivePortrait）。"""
    if fl_root is not None:
        return fl_root.resolve()
    env_dir = os.environ.get("SINGSING_LIVEPORTRAIT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    return DEFAULT_FL_ROOT


def resolve_ml_python(fl_root: Path | None = None, *, optional: bool = False) -> Path | None:
    """解析独立 GPU 推理 Python 解释器（优先 Conda singsing-ml，不触碰 aicode 等既有环境）。"""
    candidates: list[Path] = []
    for key in ("SINGSING_ML_PYTHON", "SINGSING_LOCAL_DIFFUSERS_PYTHON"):
        raw = os.environ.get(key, "").strip()
        if raw:
            candidates.append(Path(raw))
    candidates.append(DEFAULT_CONDA_ML_PYTHON)
    root = resolve_fl_root(fl_root)
    candidates.append(root / ".venv" / "Scripts" / "python.exe")
    for py in candidates:
        if py.exists():
            return py.resolve()
    if optional:
        return None
    raise FileNotFoundError(
        "未找到独立 GPU 推理 Python 解释器（Conda 环境 `singsing-ml` 或 `.ml/FasterLivePortrait/.venv`）。\n"
        "请运行 `powershell -File scripts/setup_ml_env.ps1` 初始化独立的 `singsing-ml` 环境，或在 .env 中设置 SINGSING_ML_PYTHON。"
    )


def drive_avatar(
    avatar_image: Path | str | None,
    driving_video: Path | str,
    out_video: Path | str,
    *,
    audio_path: Path | str | None = None,
    side_by_side: Path | str | None = None,
    options: LivePortraitOptions | None = None,
    fl_root: Path | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> DriveAvatarResult:
    """调用独立隔离环境中的 FasterLivePortrait 将真人 1:1 唱歌视频迁移到虚拟形象上。"""
    avatar_p = Path(avatar_image).resolve() if avatar_image is not None else get_default_avatar_path().resolve()
    driving_p = Path(driving_video).resolve()
    out_p = Path(out_video).resolve()
    if not avatar_p.exists():
        raise FileNotFoundError(f"找不到虚拟形象图: {avatar_p}")
    if not driving_p.exists():
        raise FileNotFoundError(f"找不到真人驱动视频: {driving_p}")

    root = resolve_fl_root(fl_root)
    if not root.exists():
        raise FileNotFoundError(
            f"未找到 FasterLivePortrait 引擎目录: {root}\n"
            "请运行 `powershell -File scripts/setup_ml_env.ps1` 初始化 `.ml/FasterLivePortrait`。"
        )
    py_exe = resolve_ml_python(root, optional=False)
    assert py_exe is not None

    # 自动将宽幅/全身角色立绘裁切居中为 1:1 头像半身图，保证驱动面部关键点对准
    prepared_avatar_p = avatar_p
    temp_prepared: Path | None = None
    try:
        cand_crop = out_p.parent / f".{avatar_p.stem}_portrait_1x1.png"
        prepared_avatar_p = prepare_avatar_portrait_square(avatar_p, cand_crop, target_size=768)
        if prepared_avatar_p != avatar_p:
            temp_prepared = prepared_avatar_p
            console.print(f"[cyan]已自动将角色立绘构图裁切为 1:1 头像框[/cyan] ({avatar_p.name})")
    except Exception:  # noqa: BLE001
        prepared_avatar_p = avatar_p

    opts = options or LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD)
    payload = asdict(opts)
    payload["preset"] = opts.preset.value
    payload["avatar_path"] = str(prepared_avatar_p)
    payload["driving_video"] = str(driving_p)
    payload["audio_path"] = str(Path(audio_path).resolve()) if audio_path else None
    payload["out_video"] = str(out_p)
    payload["side_by_side"] = str(Path(side_by_side).resolve()) if side_by_side else None

    console.print(
        f"[cyan]启动 FasterLivePortrait 驱动虚拟形象[/cyan] "
        f"(预设: [bold]{opts.preset.value}[/bold], 输出: {opts.size}×{opts.size}, "
        f"头帽联动: [green]{'开启' if opts.enable_coupled_rig else '关闭'}[/green])..."
    )
    if progress_cb is not None:
        progress_cb(5, "加载虚拟形象驱动模型...")

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(payload, tf, ensure_ascii=False, indent=2)
        cfg_json = Path(tf.name)

    try:
        cmd = [str(py_exe), str(WORKER_SCRIPT), "--fl-root", str(root), "--config-json", str(cfg_json)]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        result_dict: dict | None = None
        last_lines: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.strip()
            if s.startswith("[LivePortrait]"):
                console.print(f"  [dim]{s}[/dim]")
                if progress_cb is not None:
                    m_prog = re.search(r"(\d+)\s*/\s*(\d+)", s)
                    if m_prog:
                        cur_f = int(m_prog.group(1))
                        tot_f = max(1, int(m_prog.group(2)))
                        pct = min(96, max(10, int(10 + (cur_f / tot_f) * 85)))
                        progress_cb(pct, f"虚拟人物口型与表情驱动中 ({cur_f}/{tot_f} 帧)")
            elif s.startswith("RESULT_JSON:"):
                result_dict = json.loads(s[len("RESULT_JSON:") :])
            elif s:
                last_lines.append(s)
                if len(last_lines) > 30:
                    last_lines.pop(0)

        rc = proc.wait()
        if rc != 0 or result_dict is None:
            tail = "\n".join(last_lines[-15:])
            raise RuntimeError(f"FasterLivePortrait 驱动失败 (exit={rc}):\n{tail}")
        if progress_cb is not None:
            progress_cb(100, "虚拟人物驱动完成")

        return DriveAvatarResult(
            video_path=Path(result_dict["video_path"]),
            side_by_side_path=Path(result_dict["side_by_side_path"]) if result_dict.get("side_by_side_path") else None,
            frame_count=int(result_dict["frame_count"]),
            missed_frames=int(result_dict["missed_frames"]),
            fps=float(result_dict["fps"]),
            elapsed_sec=float(result_dict["elapsed_sec"]),
        )
    finally:
        cfg_json.unlink(missing_ok=True)
        if temp_prepared is not None:
            temp_prepared.unlink(missing_ok=True)
