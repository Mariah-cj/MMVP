"""FasterLivePortrait 独立隔离环境工作脚本（由 D:\\ML\\FasterLivePortrait\\.venv 执行）。

设计要点：
1. 自动将隔离环境中的 nvidia/*/bin (cuDNN 8.9 + CUDA 12.1) 加入 DLL 搜索路径；
2. 针对手绘/卡通形象支持：
   - 校准 5 点关键点兜底（仅作用于源头像，真人驱动帧走原生 InsightFace）；
   - 修复 FasterLivePortraitPipeline.run 中 calc_combined_eye_ratio 的 (1,2)->(1,1) 形状报错，
     并支持温和缩放眨眼权重防止干扰口型；
   - 外层颈部支点刚柔耦合网格（头/帽子/徽章/双耳滞后弹性微颤/衣领双肩呼吸联动），
     配合内层小范围神经微表情，兼顾口型精准与帽檐徽章零扭曲。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path


def _inject_nvidia_dlls(fl_root: Path) -> None:
    candidates = [
        Path(sys.prefix) / "Lib" / "site-packages" / "nvidia",
        fl_root / ".venv" / "Lib" / "site-packages" / "nvidia",
    ]
    bins: list[str] = []
    for nv_root in candidates:
        if nv_root.exists():
            bins.extend(str(p / "bin") for p in nv_root.iterdir() if (p / "bin").is_dir())
    if bins:
        os.environ["PATH"] = os.pathsep.join(bins) + os.pathsep + os.environ.get("PATH", "")
        for b in bins:
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(b)


def _probe_video_stream(path: Path) -> tuple[int, float]:
    """使用 ffprobe 精确读取源视频总帧数与帧率，消除 OpenCV 计数尾部误差。"""
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_packets",
                "-show_entries",
                "stream=nb_read_packets,nb_frames,r_frame_rate",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            info = json.loads(res.stdout)
            stream = (info.get("streams") or [{}])[0]
            raw_fps = str(stream.get("r_frame_rate", "30/1"))
            if "/" in raw_fps:
                num, den = raw_fps.split("/", 1)
                fps = float(num) / max(1.0, float(den))
            else:
                fps = float(raw_fps)
            nb = stream.get("nb_frames") or stream.get("nb_read_packets") or 0
            return max(0, int(nb)), fps
    except Exception:  # noqa: BLE001
        pass
    return 0, 0.0


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Singsing FasterLivePortrait Worker")
    p.add_argument("--fl-root", type=Path, required=True)
    p.add_argument("--config-json", type=Path, required=True)
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    fl_root: Path = args.fl_root.resolve()
    _inject_nvidia_dlls(fl_root)

    cfg_data = json.loads(args.config_json.read_text(encoding="utf-8"))

    import cv2
    import numpy as np
    from omegaconf import OmegaConf

    os.chdir(fl_root)
    sys.path.insert(0, str(fl_root))

    from src.pipelines.faster_live_portrait_pipeline import FasterLivePortraitPipeline
    from src.utils.utils import OneEuroFilter, get_rotation_matrix

    class _CartoonAwareFaceAnalysis:
        def __init__(self, inner_detector, fallback_pt5_norm: np.ndarray | None) -> None:
            self.inner = inner_detector
            self.fallback_pt5_norm = fallback_pt5_norm

        def predict(self, img_bgr: np.ndarray):
            res = self.inner.predict(img_bgr)
            if res is not None and len(res) > 0:
                return res
            if self.fallback_pt5_norm is None:
                return []
            ih, iw = img_bgr.shape[:2]
            pt5 = self.fallback_pt5_norm.copy()
            pt5[:, 0] *= iw
            pt5[:, 1] *= ih
            return [pt5]

    avatar_path = Path(cfg_data["avatar_path"]).resolve()
    driving_path = Path(cfg_data["driving_video"]).resolve()
    audio_path = Path(cfg_data["audio_path"]).resolve() if cfg_data.get("audio_path") else None
    out_final = Path(cfg_data["out_video"]).resolve()
    out_final.parent.mkdir(parents=True, exist_ok=True)
    out_raw = out_final.with_name(out_final.stem + "_raw.mp4")
    out_sbs = Path(cfg_data["side_by_side"]).resolve() if cfg_data.get("side_by_side") else None
    if out_sbs:
        out_sbs.parent.mkdir(parents=True, exist_ok=True)

    output_size = int(cfg_data.get("size", 512))
    enable_rig = bool(cfg_data.get("enable_coupled_rig", True))
    pad_top_ratio = float(cfg_data.get("pad_top_ratio", 0.21)) if enable_rig else 0.0
    pad_side_ratio = float(cfg_data.get("pad_side_ratio", 0.105)) if enable_rig else 0.0

    raw_img = cv2.imread(str(avatar_path))
    if raw_img is None:
        raise FileNotFoundError(f"无法读取虚拟形象基准图: {avatar_path}")
    h0, w0 = raw_img.shape[:2]

    # 统一扩边到正方形并记录偏置，确保头帽大幅摆动时绝不穿帮或裁边
    pad_top = int(round(h0 * pad_top_ratio))
    pad_side = int(round(w0 * pad_side_ratio))
    if pad_top > 0 or pad_side > 0:
        # 保证扩边后画布为正方形（以最大边为准）
        target_h = h0 + pad_top
        target_w = w0 + 2 * pad_side
        if target_h > target_w:
            extra = target_h - target_w
            pad_l = pad_side + extra // 2
            pad_r = pad_side + extra - extra // 2
            pad_t = pad_top
        else:
            pad_l = pad_side
            pad_r = pad_side
            pad_t = pad_top + (target_w - target_h)
        padded = cv2.copyMakeBorder(raw_img, pad_t, 0, pad_l, pad_r, borderType=cv2.BORDER_REPLICATE)
        src_for_pipe = out_final.with_name(out_final.stem + "_src_pad.jpg")
        cv2.imwrite(str(src_for_pipe), padded)
        canvas_h, canvas_w = padded.shape[:2]
    else:
        pad_l, pad_t = 0, 0
        src_for_pipe = avatar_path
        canvas_h, canvas_w = h0, w0

    cfg = OmegaConf.load("configs/onnx_infer.yaml")
    cfg.infer_params.flag_pasteback = True
    cfg.infer_params.flag_do_crop = True
    cfg.infer_params.flag_crop_driving_video = True
    cfg.infer_params.flag_stitching = True
    cfg.infer_params.flag_relative_motion = bool(cfg_data.get("flag_relative_motion", False))
    cfg.infer_params.flag_normalize_lip = bool(cfg_data.get("flag_normalize_lip", False))
    cfg.infer_params.flag_eye_retargeting = bool(cfg_data.get("flag_eye_retargeting", True))
    cfg.infer_params.flag_lip_retargeting = bool(cfg_data.get("flag_lip_retargeting", True))
    cfg.infer_params.animation_region = str(cfg_data.get("animation_region", "all"))
    cfg.infer_params.driving_multiplier = float(cfg_data.get("driving_multiplier", 1.28))
    cfg.crop_params.src_scale = float(cfg_data.get("src_scale", 2.12))
    cfg.crop_params.src_vy_ratio = float(cfg_data.get("src_vy_ratio", 0.01))

    pipe = FasterLivePortraitPipeline(cfg=cfg, is_animal=False)

    # 修复 calc_combined_eye_ratio 接收 (1,2) 维度报错，并支持缩放眨眼强度
    eye_scale = float(cfg_data.get("eye_retarget_scale", 0.45))
    orig_calc_eye = pipe.calc_combined_eye_ratio
    orig_retarget_eye = pipe.retarget_eye

    def _safe_calc_eye(c_d_eyes_i, source_lmk):
        arr = np.asarray(c_d_eyes_i, dtype=np.float32)
        if arr.size >= 2:
            c_d_eyes_i = [[float(arr.ravel()[:2].mean())]]
        return orig_calc_eye(c_d_eyes_i, source_lmk)

    pipe.calc_combined_eye_ratio = _safe_calc_eye
    if eye_scale != 1.0:
        pipe.retarget_eye = lambda kp_src, eye_ratio: orig_retarget_eye(kp_src, eye_ratio) * eye_scale

    # 5 点兜底种子（相对原图归一化坐标 -> 映射到扩边画布）
    pt5_raw_list = cfg_data.get("fallback_pt5_norm")
    pt5_pad = None
    if pt5_raw_list is not None:
        pt5_raw = np.asarray(pt5_raw_list, dtype=np.float32).reshape(5, 2)
        pt5_pad = pt5_raw.copy()
        pt5_pad[:, 0] = (pad_l + pt5_raw[:, 0] * w0) / canvas_w
        pt5_pad[:, 1] = (pad_t + pt5_raw[:, 1] * h0) / canvas_h

    orig_fa = pipe.model_dict["face_analysis"]
    pipe.model_dict["face_analysis"] = _CartoonAwareFaceAnalysis(orig_fa, pt5_pad)
    ok = pipe.prepare_source(str(src_for_pipe), realtime=False)
    if not ok:
        raise RuntimeError(f"FasterLivePortrait prepare_source 失败: {avatar_path}")
    pipe.model_dict["face_analysis"] = orig_fa

    # 包装内部 _run：记录实时头部姿态 + 应用表情生动增益、内层姿态阻尼与口型增益
    orig_inner_run = pipe._run
    inner_pose_scale = float(cfg_data.get("inner_pose_scale", 0.34))
    lip_boost = float(cfg_data.get("lip_boost", 2.15))
    exp_scale = float(cfg_data.get("expression_scale", 1.25))
    latest_pose = {"pitch": 0.0, "yaw": 0.0, "roll": 0.0}

    def _wrapped_inner_run(
        src_info, x_d_i_info, x_d_0_info, R_d_i, R_d_0, realtime, input_eye_ratio, input_lip_ratio, I_p_pstbk, **kwargs
    ):
        latest_pose["pitch"] = float(x_d_i_info["pitch"].ravel()[0])
        latest_pose["yaw"] = float(x_d_i_info["yaw"].ravel()[0])
        latest_pose["roll"] = float(x_d_i_info["roll"].ravel()[0])

        R_mod = get_rotation_matrix(
            x_d_i_info["pitch"] * inner_pose_scale,
            x_d_i_info["yaw"] * inner_pose_scale,
            x_d_i_info["roll"] * inner_pose_scale,
        )
        x_d_i_mod = dict(x_d_i_info)
        x_d_i_mod["t"] = x_d_i_info["t"] * inner_pose_scale
        if "exp" in x_d_i_mod and abs(exp_scale - 1.0) > 0.01:
            if x_d_0_info is not None and "exp" in x_d_0_info:
                x_d_i_mod["exp"] = x_d_0_info["exp"] + (x_d_i_info["exp"] - x_d_0_info["exp"]) * exp_scale
            else:
                x_d_i_mod["exp"] = x_d_i_info["exp"] * exp_scale
        lip_mod = np.clip(input_lip_ratio * lip_boost, 0.0, 0.98).astype(np.float32)
        return orig_inner_run(
            src_info, x_d_i_mod, x_d_0_info, R_mod, R_d_0, realtime, input_eye_ratio, lip_mod, I_p_pstbk, **kwargs
        )

    pipe._run = _wrapped_inner_run

    # 外层头帽/双耳/肩部耦合刚柔网格
    rig_roll = float(cfg_data.get("rig_roll_scale", 0.46))
    rig_yaw = float(cfg_data.get("rig_yaw_px", 1.10))
    rig_pitch = float(cfg_data.get("rig_pitch_px", 0.70))
    ear_bounce = float(cfg_data.get("ear_bounce_scale", 0.55))
    breath_amp = float(cfg_data.get("breath_amp", 0.011))

    yy, xx = np.mgrid[0:canvas_h, 0:canvas_w].astype(np.float32)
    xn, yn = xx / canvas_w, yy / canvas_h
    t_neck = np.clip((0.93 - yn) / (0.93 - 0.70), 0.0, 1.0)
    w_head = 0.24 + 0.76 * (0.5 - 0.5 * np.cos(np.pi * t_neck))
    w_ear_l = np.exp(-((xn - 0.27) ** 2 / 0.011 + (yn - 0.35) ** 2 / 0.011))
    w_ear_r = np.exp(-((xn - 0.73) ** 2 / 0.011 + (yn - 0.35) ** 2 / 0.011))
    pivot_x, pivot_y = canvas_w * 0.50, canvas_h * 0.78

    pose_filter = OneEuroFilter(4.0, 0.25)
    ear_lag_roll = 0.0

    # 裁剪窗口：在扩边后的画布中截取稍大于原图的居中正方形（保留头顶帽檐晃动余量）
    crop_side = min(canvas_h, canvas_w, int(round(w0 * 1.055))) if enable_rig else min(canvas_h, canvas_w)
    crop_x0 = max(0, (canvas_w - crop_side) // 2)
    crop_y0 = max(0, min(canvas_h - crop_side, int(round(pad_t * 0.50))))

    def _post_process(img_bgr: np.ndarray, t_sec: float) -> np.ndarray:
        nonlocal ear_lag_roll
        if not enable_rig:
            return cv2.resize(img_bgr, (output_size, output_size), interpolation=cv2.INTER_AREA)

        sp, sy, sr = pose_filter.process(
            np.array([latest_pose["pitch"], latest_pose["yaw"], latest_pose["roll"]], dtype=np.float32)
        )
        ear_lag_roll = ear_lag_roll * 0.78 + float(sr) * 0.22

        ang_rad = math.radians(-float(sr) * rig_roll)
        dx_sway = float(sy) * rig_yaw
        dy_bob = float(sp) * rig_pitch + math.sin(t_sec * 2.3) * 4.0
        breath = 1.0 + breath_amp * math.sin(t_sec * 2.0)

        theta = ang_rad * w_head
        cos_t = np.cos(theta)
        sin_t = np.sin(theta)
        rx = xx - pivot_x
        ry = yy - pivot_y
        src_x = pivot_x + (rx * cos_t + ry * sin_t) / (1.0 + (breath - 1.0) * (1.0 - w_head)) - dx_sway * w_head
        src_y = pivot_y + (-rx * sin_t + ry * cos_t) / (1.0 + (breath - 1.0) * 0.45) - dy_bob * w_head

        if ear_bounce > 0.001:
            ear_dy_l = (float(sr) - ear_lag_roll) * ear_bounce + math.sin(t_sec * 2.3 - 0.5) * 3.5
            ear_dy_r = -(float(sr) - ear_lag_roll) * ear_bounce + math.sin(t_sec * 2.3 - 0.5) * 3.5
            src_y = src_y - (w_ear_l * ear_dy_l + w_ear_r * ear_dy_r)

        warped = cv2.remap(
            img_bgr,
            src_x.astype(np.float32),
            src_y.astype(np.float32),
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )
        cropped = warped[crop_y0 : crop_y0 + crop_side, crop_x0 : crop_x0 + crop_side]
        return cv2.resize(cropped, (output_size, output_size), interpolation=cv2.INTER_AREA)

    cap = cv2.VideoCapture(str(driving_path))
    if not cap.isOpened():
        raise RuntimeError(f"无法打开驱动视频: {driving_path}")
    probe_frames, probe_fps = _probe_video_stream(driving_path)
    fps = probe_fps if probe_fps > 0.1 else float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    cap_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    total = probe_frames if probe_frames > 0 else cap_frames

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    w_out = cv2.VideoWriter(str(out_raw), fourcc, fps, (output_size, output_size))
    out_sbs_raw = out_sbs.with_name(out_sbs.stem + "_raw.mp4") if out_sbs else None
    w_sbs = cv2.VideoWriter(str(out_sbs_raw), fourcc, fps, (output_size * 2, output_size)) if out_sbs_raw else None

    def _pad_driving_frame(frame_bgr: np.ndarray) -> np.ndarray:
        fh, fw = frame_bgr.shape[:2]
        pad_px = max(64, int(round(max(fh, fw) * 0.40)))
        return cv2.copyMakeBorder(frame_bgr, pad_px, pad_px, pad_px, pad_px, borderType=cv2.BORDER_REPLICATE)

    last_out = cv2.resize(raw_img, (output_size, output_size), interpolation=cv2.INTER_AREA)
    last_dri = last_out.copy()
    t0 = time.time()
    idx = 0
    missed = 0
    has_first_detected = False
    prefer_padded_driving = False

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        first_flag = not has_first_detected
        cur_in = _pad_driving_frame(frame) if prefer_padded_driving else frame
        dri_crop, _out_crop, out_org, _ = pipe.run(
            cur_in, pipe.src_imgs[0], pipe.src_infos[0], first_frame=first_flag
        )
        # 紧裁切方画幅自拍（如 512x512）容易触发 RetinaFace 漏检，自动扩边 40% 重试并记忆该策略
        if out_org is None and not prefer_padded_driving:
            padded_frame = _pad_driving_frame(frame)
            dri_crop, _out_crop, out_org, _ = pipe.run(
                padded_frame, pipe.src_imgs[0], pipe.src_infos[0], first_frame=first_flag
            )
            if out_org is not None:
                prefer_padded_driving = True
                print("[LivePortrait] 已自动启用紧裁切驱动帧扩边检测兜底，显著提升人脸检出率。", flush=True)

        if out_org is None:
            missed += 1
            out_frame = last_out
            dri_vis = cv2.resize(frame, (output_size, output_size))
        else:
            has_first_detected = True
            out_bgr = cv2.cvtColor(out_org, cv2.COLOR_RGB2BGR)
            out_frame = _post_process(out_bgr, idx / fps)
            last_out = out_frame
            dri_vis = (
                cv2.resize(frame, (output_size, output_size), interpolation=cv2.INTER_AREA)
                if prefer_padded_driving
                else cv2.resize(cv2.cvtColor(dri_crop, cv2.COLOR_RGB2BGR), (output_size, output_size))
            )
            last_dri = dri_vis

        w_out.write(out_frame)
        if w_sbs is not None:
            w_sbs.write(np.hstack([dri_vis, out_frame]))

        idx += 1
        if idx == 1 or idx % 60 == 0 or idx == total:
            dt = max(0.1, time.time() - t0)
            print(f"[LivePortrait] {idx}/{total} frames ({idx / dt:.2f} fps), missed={missed}", flush=True)

    # 零帧误差保障：若视频流尾端解码少于预期帧数，自动补齐最后稳定帧
    while total > 0 and idx < total:
        w_out.write(last_out)
        if w_sbs is not None:
            w_sbs.write(np.hstack([last_dri, last_out]))
        idx += 1

    cap.release()
    w_out.release()
    if w_sbs is not None:
        w_sbs.release()

    # 用标准 H.264 yuv420p + 可选原声封装成品 MP4（显式锁定精确帧数，不用 -shortest 以防尾帧截断）
    audio_source = audio_path if (audio_path and audio_path.exists()) else driving_path
    ff_cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(out_raw),
        "-i",
        str(audio_source),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0?",
        "-frames:v",
        str(idx),
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "256k",
        "-movflags",
        "+faststart",
        str(out_final),
    ]
    subprocess.run(ff_cmd, check=True)
    out_raw.unlink(missing_ok=True)
    if out_sbs is not None and out_sbs_raw is not None and out_sbs_raw.exists():
        ff_sbs = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(out_sbs_raw),
            "-i",
            str(audio_source),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0?",
            "-frames:v",
            str(idx),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(out_sbs),
        ]
        subprocess.run(ff_sbs, check=True)
        out_sbs_raw.unlink(missing_ok=True)
    if src_for_pipe != avatar_path:
        src_for_pipe.unlink(missing_ok=True)

    result = {
        "video_path": str(out_final),
        "side_by_side_path": str(out_sbs) if out_sbs else None,
        "frame_count": idx,
        "missed_frames": missed,
        "fps": round(fps, 3),
        "elapsed_sec": round(time.time() - t0, 2),
    }
    print("RESULT_JSON:" + json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
