"""FasterLivePortrait 虚拟形象驱动引擎（跨隔离 venv 子进程桥接）。

将已验证的卡通/手绘形象驱动参数（5 点校准兜底、温和眨眼、唇部开合增益、头帽双耳双肩耦合摆动）
正式封装进 Singsing 工程，供 `singsing drive-avatar` 与后续流水线直接调用。
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

from rich.console import Console

from singsing.config import REPO_ROOT

console = Console()

DEFAULT_FL_ROOT = REPO_ROOT / ".ml" / "FasterLivePortrait"
DEFAULT_CONDA_ML_PYTHON = Path(r"C:\Users\MCJ\miniconda3\envs\singsing-ml\python.exe")
DEFAULT_AVATAR_PATH = REPO_ROOT / "assets" / "avatars" / "ggbond_classic_early.png"
WORKER_SCRIPT = Path(__file__).resolve().with_name("liveportrait_worker.py")


def get_default_avatar_path() -> Path:
    """返回系统唯一内置的早期猪猪侠定稿头像路径。"""
    return DEFAULT_AVATAR_PATH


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
    driving_multiplier: float = 1.28
    flag_relative_motion: bool = False
    flag_normalize_lip: bool = False
    flag_eye_retargeting: bool = True
    flag_lip_retargeting: bool = True
    eye_retarget_scale: float = 0.45
    lip_boost: float = 2.00
    inner_pose_scale: float = 0.18
    enable_coupled_rig: bool = True
    rig_roll_scale: float = 0.46
    rig_yaw_px: float = 1.10
    rig_pitch_px: float = 0.70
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
                driving_multiplier=1.28,
                eye_retarget_scale=0.45,
                lip_boost=2.00,
                inner_pose_scale=0.18,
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
    ) -> "LivePortraitOptions":
        """按创作者滑块倍率同步缩放口型开合与头帽摆动幅度，契合不同歌曲节奏与风格。"""
        lip_amp = max(0.3, min(2.0, float(lip_amplitude)))
        head_amp = max(0.0, min(2.0, float(head_motion_amplitude)))
        self.lip_boost = round(self.lip_boost * lip_amp, 3)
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

    opts = options or LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD)
    payload = asdict(opts)
    payload["preset"] = opts.preset.value
    payload["avatar_path"] = str(avatar_p)
    payload["driving_video"] = str(driving_p)
    payload["audio_path"] = str(Path(audio_path).resolve()) if audio_path else None
    payload["out_video"] = str(out_p)
    payload["side_by_side"] = str(Path(side_by_side).resolve()) if side_by_side else None

    console.print(
        f"[cyan]启动 FasterLivePortrait 驱动虚拟形象[/cyan] "
        f"(预设: [bold]{opts.preset.value}[/bold], 输出: {opts.size}×{opts.size}, "
        f"头帽联动: [green]{'开启' if opts.enable_coupled_rig else '关闭'}[/green])..."
    )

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
