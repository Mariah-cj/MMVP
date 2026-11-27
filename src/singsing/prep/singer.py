"""自拍唱歌视频预处理工具：人脸检测 + 防抖居中裁 1:1 + 严丝合缝原声 WAV 导出。

为什么需要这个工具？
1. 手机/相机自拍往往是 9:16 或 16:9，直接硬居中裁 1:1 极易切头、切下巴或偏离画面；
2. 唱歌时人会轻微自然晃动，如果每帧死盯人脸会导致画面发晕，因此默认提供
   `stable`（三脚架防抖中位数构图，最适合唱歌）与 `track`（高斯低通云台平滑跟随）双模式；
3. 同步从同一个 [start, start + duration] 窗口导出 `singer_1x1.mp4`（512×512 或 768×768）
   和无损 `audio_master.wav`，既可直接贴入拍立得框，也可直接喂给后续 LivePortrait/视频模型，
   保证口型与人声 0 毫秒漂移。
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from rich.console import Console

console = Console()


@dataclass(frozen=True)
class VideoProbe:
    width: int
    height: int
    fps: float
    duration: float
    has_audio: bool


@dataclass(frozen=True)
class PrepSingerResult:
    video_path: Path
    audio_path: Path | None
    preview_image_path: Path
    size: int
    duration: float
    fps: float
    crop_box: tuple[int, int, int, int]  # (x, y, side, side) 代表性裁剪框
    face_detect_rate: float
    mode: str


def probe_video(video_path: Path) -> VideoProbe:
    """用 ffprobe 读取原始视频的精确分辨率、帧率、时长与音轨状态。"""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    info = json.loads(res.stdout)

    v_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if v_stream is None:
        raise ValueError(f"文件中未找到视频流: {video_path}")
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))

    width = int(v_stream["width"])
    height = int(v_stream["height"])
    # 处理手机竖屏旋转元数据（rotation=90/-90/270 时宽高互换）
    side_data = v_stream.get("side_data_list", [])
    rot = 0
    for sd in side_data:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if abs(rot) in (90, 270):
        width, height = height, width

    fps_str = v_stream.get("r_frame_rate") or v_stream.get("avg_frame_rate") or "30/1"
    num, den = (fps_str.split("/") + ["1"])[:2]
    fps = float(num) / max(1.0, float(den))
    duration = float(info.get("format", {}).get("duration") or v_stream.get("duration") or 0.0)
    return VideoProbe(width=width, height=height, fps=fps, duration=duration, has_audio=has_audio)


class _FaceDetector:
    """零外网依赖的多级联人脸检测器（优先 alt2，回退 default，确保离线 100% 可用）。"""

    def __init__(self) -> None:
        haar_dir = Path(cv2.data.haarcascades)
        self.alt2 = cv2.CascadeClassifier(str(haar_dir / "haarcascade_frontalface_alt2.xml"))
        self.default = cv2.CascadeClassifier(str(haar_dir / "haarcascade_frontalface_default.xml"))

    def detect_primary(self, bgr: np.ndarray) -> tuple[float, float, float, float] | None:
        """检测画面中最显著的一张人脸，返回 (cx, cy, w, h)（原图坐标）。"""
        h, w = bgr.shape[:2]
        # 缩放到最大边 640px 加速检测，精度不受影响
        scale = min(1.0, 640.0 / max(w, h))
        small = cv2.resize(bgr, (int(w * scale), int(h * scale))) if scale < 1.0 else bgr
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)

        min_face = max(32, int(min(gray.shape[:2]) * 0.08))
        faces = self.alt2.detectMultiScale(
            gray,
            scaleFactor=1.1,
            minNeighbors=4,
            minSize=(min_face, min_face),
        )
        if len(faces) == 0:
            faces = self.default.detectMultiScale(
                gray,
                scaleFactor=1.12,
                minNeighbors=5,
                minSize=(min_face, min_face),
            )
        if len(faces) == 0:
            return None

        # 取面积最大的人脸作为主歌手
        x, y, fw, fh = max(faces, key=lambda b: int(b[2]) * int(b[3]))
        inv = 1.0 / scale
        return (
            (x + fw / 2.0) * inv,
            (y + fh / 2.0) * inv,
            fw * inv,
            fh * inv,
        )


def _clamp_square_box(cx: float, cy: float, side: float, width: int, height: int) -> tuple[int, int, int]:
    """将中心与边长规范化为严格落在画面内的整数正方形 (x1, y1, side)。"""
    max_side = min(width, height)
    s = int(round(max(64.0, min(side, float(max_side)))))
    # 保证偶数像素边长
    s = max(64, s & ~1)
    x1 = int(round(cx - s / 2.0))
    y1 = int(round(cy - s / 2.0))
    x1 = max(0, min(x1, width - s))
    y1 = max(0, min(y1, height - s))
    return x1, y1, s


def _gaussian_smooth_1d(arr: np.ndarray, sigma_frames: float) -> np.ndarray:
    """一维高斯低通平滑，模拟专业云台防抖跟随效果。"""
    if sigma_frames <= 0.5 or len(arr) <= 2:
        return arr.copy()
    radius = max(1, int(round(sigma_frames * 3.0)))
    xs = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-0.5 * (xs / sigma_frames) ** 2)
    kernel /= np.sum(kernel)
    padded = np.pad(arr.astype(np.float32), (radius, radius), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _save_crop_preview(
    frame_bgr: np.ndarray,
    box: tuple[int, int, int],
    size: int,
    out_path: Path,
) -> Path:
    """保存左右对照图（左：原图+绿色锁定框，右：最终 1:1 胸像效果），一眼核验裁剪构图。"""
    x1, y1, s = box
    h, w = frame_bgr.shape[:2]
    crop = frame_bgr[y1 : y1 + s, x1 : x1 + s]
    crop_resized = cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA)

    annotated = frame_bgr.copy()
    cv2.rectangle(annotated, (x1, y1), (x1 + s, y1 + s), (120, 225, 130), max(3, min(w, h) // 180))
    # 缩放到同高拼接
    ann_w = max(64, int(round(w * (size / h))))
    ann_resized = cv2.resize(annotated, (ann_w, size), interpolation=cv2.INTER_AREA)

    divider = np.full((size, 12, 3), 245, dtype=np.uint8)
    combined = np.hstack([ann_resized, divider, crop_resized])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # 用 imencode 兼容含中文的 Windows 路径
    ok, buf = cv2.imencode(".jpg", combined, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    if ok:
        out_path.write_bytes(buf.tobytes())
    return out_path


def prepare_singer_clip(
    input_video: Path | str,
    out_dir: Path | str,
    *,
    start: float = 0.0,
    duration: float | None = None,
    size: int = 512,
    mode: Literal["stable", "track"] = "stable",
    zoom_factor: float = 2.55,
    y_offset_ratio: float = 0.22,
) -> PrepSingerResult:
    """将原始自拍唱歌视频人脸防抖居中裁为标准 1:1 胸像视频，并同步导出无损主音轨 WAV。"""
    in_path = Path(input_video).resolve()
    if not in_path.exists():
        raise FileNotFoundError(f"找不到输入视频: {in_path}")

    dest_dir = Path(out_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    info = probe_video(in_path)
    clip_start = max(0.0, min(start, max(0.0, info.duration - 0.2)))
    max_avail = max(0.2, info.duration - clip_start)
    clip_dur = min(duration, max_avail) if duration is not None else max_avail

    console.print(
        f"[cyan]正在分析自拍人脸构图[/cyan]: {in_path.name} "
        f"({info.width}x{info.height} @ {info.fps:.2f}fps, 截取 {clip_start:.2f}s ~ {clip_start + clip_dur:.2f}s)..."
    )

    cap = cv2.VideoCapture(str(in_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV 无法打开视频: {in_path}")

    detector = _FaceDetector()
    start_frame = int(round(clip_start * info.fps))
    total_clip_frames = max(1, int(round(clip_dur * info.fps)))
    sample_step = max(1, int(round(info.fps / 6.0)))  # 每秒抽样约 6 帧做人脸追踪

    cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    frame_indices: list[int] = []
    detections: list[tuple[float, float, float, float] | None] = []
    mid_frame_bgr: np.ndarray | None = None
    mid_target = total_clip_frames // 2

    read_idx = 0
    while read_idx < total_clip_frames:
        ok, frame = cap.read()
        if not ok:
            break
        if mid_frame_bgr is None and read_idx >= mid_target:
            mid_frame_bgr = frame.copy()
        if read_idx % sample_step == 0:
            frame_indices.append(read_idx)
            detections.append(detector.detect_primary(frame))
        read_idx += 1

    if mid_frame_bgr is None:
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
        ok, frame = cap.read()
        if ok:
            mid_frame_bgr = frame.copy()
    cap.release()

    if mid_frame_bgr is None:
        raise RuntimeError("未能从目标时间段读取到有效视频帧。")

    frame_h, frame_w = mid_frame_bgr.shape[:2]
    valid = [d for d in detections if d is not None]
    detect_rate = len(valid) / max(1, len(detections))

    if valid:
        cxs = np.array([d[0] for d in valid], dtype=np.float32)
        cys = np.array([d[1] + d[3] * y_offset_ratio for d in valid], dtype=np.float32)
        sides = np.array([max(d[2], d[3]) * zoom_factor for d in valid], dtype=np.float32)

        # stable 模式用中位数锁定中心 + 85 分位边长留出唱歌晃动余量
        med_cx = float(np.median(cxs))
        med_cy = float(np.median(cys))
        p85_side = float(np.percentile(sides, 85))
        # 至少占短边 42%，避免特写过紧
        p85_side = max(p85_side, min(frame_w, frame_h) * 0.42)
        stable_box = _clamp_square_box(med_cx, med_cy, p85_side, frame_w, frame_h)
        console.print(
            f"[green]人脸锁定成功[/green] (命中率 {detect_rate * 100:.0f}%): "
            f"1:1 胸像裁剪框 x={stable_box[0]}, y={stable_box[1]}, 边长={stable_box[2]}px → 输出 {size}×{size}"
        )
    else:
        # 无人脸回退：画面偏中上 1:1 构图
        fallback_side = min(frame_w, frame_h) * 0.78
        stable_box = _clamp_square_box(frame_w / 2.0, frame_h * 0.42, fallback_side, frame_w, frame_h)
        console.print(
            "[yellow]未检测到清晰正面人脸，已回退为画面中上 1:1 构图[/yellow]: "
            f"x={stable_box[0]}, y={stable_box[1]}, 边长={stable_box[2]}px"
        )

    out_video = dest_dir / "singer_1x1.mp4"
    out_audio = (dest_dir / "audio_master.wav") if info.has_audio else None
    preview_path = _save_crop_preview(mid_frame_bgr, stable_box, size, dest_dir / "crop_preview.jpg")

    # 1. 导出与视频窗口 100% 同步的无损主音轨 WAV
    if out_audio is not None:
        audio_cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{clip_start:.3f}",
            "-t",
            f"{clip_dur:.3f}",
            "-i",
            str(in_path),
            "-vn",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(out_audio),
        ]
        res_a = subprocess.run(audio_cmd, capture_output=True, text=True, check=False)
        if res_a.returncode != 0:
            raise RuntimeError(f"提取同步主音轨 WAV 失败:\n{res_a.stderr}")

    # 2. 导出 1:1 标准驱动视频（stable 走 FFmpeg 单趟无损级裁剪，track 走平滑云台逐帧裁剪）
    if mode == "stable" or not valid:
        x1, y1, s = stable_box
        v_cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{clip_start:.3f}",
            "-t",
            f"{clip_dur:.3f}",
            "-i",
            str(in_path),
            "-vf",
            f"crop={s}:{s}:{x1}:{y1},scale={size}:{size}:flags=lanczos,setsar=1",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            *(["-c:a", "aac", "-b:a", "256k"] if info.has_audio else ["-an"]),
            "-movflags",
            "+faststart",
            str(out_video),
        ]
        res_v = subprocess.run(v_cmd, capture_output=True, text=True, check=False)
        if res_v.returncode != 0:
            raise RuntimeError(f"裁剪 1:1 歌手视频失败:\n{res_v.stderr}")
    else:
        # 云台平滑跟随模式：把抽样关键点插值到每一帧并做 1.2 秒高斯低通滤波
        all_t = np.arange(total_clip_frames, dtype=np.float32)
        valid_t = np.array([idx for idx, d in zip(frame_indices, detections) if d is not None], dtype=np.float32)
        raw_cx = np.interp(all_t, valid_t, np.array([d[0] for d in valid], dtype=np.float32))
        raw_cy = np.interp(all_t, valid_t, np.array([d[1] + d[3] * y_offset_ratio for d in valid], dtype=np.float32))
        smooth_cx = _gaussian_smooth_1d(raw_cx, sigma_frames=info.fps * 1.2)
        smooth_cy = _gaussian_smooth_1d(raw_cy, sigma_frames=info.fps * 1.2)
        fixed_side = stable_box[2]

        pipe_cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{size}x{size}",
            "-r",
            f"{info.fps:.6f}",
            "-i",
            "pipe:0",
            *(["-i", str(out_audio)] if out_audio is not None else []),
            "-map",
            "0:v:0",
            *(["-map", "1:a:0"] if out_audio is not None else []),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            *(["-c:a", "aac", "-b:a", "256k"] if out_audio is not None else []),
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_video),
        ]
        proc = subprocess.Popen(pipe_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None

        cap = cv2.VideoCapture(str(in_path))
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
        for fi in range(total_clip_frames):
            ok, frame = cap.read()
            if not ok:
                break
            x1, y1, s = _clamp_square_box(float(smooth_cx[fi]), float(smooth_cy[fi]), float(fixed_side), frame_w, frame_h)
            crop = frame[y1 : y1 + s, x1 : x1 + s]
            resized = cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA)
            proc.stdin.write(resized.tobytes())
        cap.release()
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f"平滑跟随裁剪 1:1 视频失败:\n{err}")

    return PrepSingerResult(
        video_path=out_video,
        audio_path=out_audio,
        preview_image_path=preview_path,
        size=size,
        duration=round(clip_dur, 3),
        fps=round(info.fps, 3),
        crop_box=(stable_box[0], stable_box[1], stable_box[2], stable_box[2]),
        face_detect_rate=round(detect_rate, 3),
        mode=mode,
    )
