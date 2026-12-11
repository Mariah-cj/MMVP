"""物理量确定性 Critic 质检器（兼顾可插拔多模态审片 Hook）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Protocol

from PIL import Image
from pydantic import BaseModel, Field

from singsing.audio import probe_media_duration
from singsing.schemas import Project


class VisionCriticHook(Protocol):
    """预留二期多模态视觉审片模型扩展插槽。"""

    def inspect_shots(self, proj_dir: Path, project: Project) -> list[str]:
        """检查全片分镜视觉图并返回瑕疵提示列表（空列表表示通过）。"""
        ...


class CriticReport(BaseModel):
    """确定性物理指标与规则质检报告。"""

    passed: bool
    action: Literal["pass", "retry", "degrade"] = "pass"
    metrics: dict[str, Any] = Field(default_factory=dict)
    issues: list[str] = Field(default_factory=list)
    remediation: str = ""


def evaluate_lyrics_alignment(
    match_ratio: float,
    attempt: int = 0,
    max_retries: int = 2,
) -> CriticReport:
    """判定歌词强制对齐质量：低于 0.85 在上限内重试，超限温和降级。"""
    ratio = round(float(match_ratio), 3)
    if ratio >= 0.85:
        return CriticReport(
            passed=True,
            action="pass",
            metrics={"match_ratio": ratio, "attempt": attempt},
        )
    if attempt < max_retries:
        return CriticReport(
            passed=False,
            action="retry",
            metrics={"match_ratio": ratio, "attempt": attempt},
            issues=[f"歌词强制对齐命中率 {ratio:.2f} 低于阈值 0.85"],
            remediation="自动切换人声增强分离或重对齐参数重试",
        )
    return CriticReport(
        passed=False,
        action="degrade",
        metrics={"match_ratio": ratio, "attempt": attempt},
        issues=[f"连续重试 {max_retries} 次后歌词匹配率仍为 {ratio:.2f} (< 0.85)"],
        remediation="已按既定规则温和降级为均匀时间轴兜底切分，不阻断出片",
    )


def evaluate_storyboard(project: Project) -> CriticReport:
    """检验分镜脚本完整度、时间轴单调性、中文画面描述就绪率与跨镜文案去重率。"""
    issues: list[str] = []
    duplicate_ids: list[str] = []
    seen_desc: dict[str, str] = {}
    if not project.shots:
        issues.append("分镜列表为空")
    else:
        for idx, s in enumerate(project.shots):
            if s.end <= s.start:
                issues.append(f"{s.id} 时间区间非法 ({s.start}~{s.end})")
            desc_clean = "".join((s.scene_description_zh or "").split())
            if not desc_clean:
                issues.append(f"{s.id} 缺少中文画面描述")
            elif (s.lyric_text or "").strip():
                if desc_clean in seen_desc:
                    duplicate_ids.append(s.id)
                    issues.append(f"{s.id} 与 {seen_desc[desc_clean]} 画面描述完全雷同，需紧扣各自歌词意象区分")
                else:
                    seen_desc[desc_clean] = s.id
            if idx > 0 and s.start < project.shots[idx - 1].start:
                issues.append(f"{s.id} 起始时间早于上一镜")

    return CriticReport(
        passed=len(issues) == 0,
        action="pass" if not issues else "retry",
        metrics={"shot_count": len(project.shots), "duplicate_shot_ids": duplicate_ids},
        issues=issues,
        remediation="自动重新生成或按歌词意象补全差异化分镜文案" if issues else "",
    )


def evaluate_visuals(
    proj_dir: Path | str,
    project: Project,
    *,
    vision_hook: VisionCriticHook | None = None,
) -> CriticReport:
    """校验每镜静态底图文件存在性、像素可读性，并按需调用多模态扩展插槽。"""
    p_dir = Path(proj_dir).resolve()
    issues: list[str] = []
    missing_ids: list[str] = []
    readable = 0

    for s in project.shots:
        if not s.image_path:
            missing_ids.append(s.id)
            issues.append(f"{s.id} 未生成底图路径")
            continue
        img_p = (p_dir / s.image_path).resolve()
        if not img_p.exists():
            missing_ids.append(s.id)
            issues.append(f"{s.id} 底图文件不存在")
            continue
        try:
            with Image.open(img_p) as im:
                w, h = im.size
            if w < 64 or h < 64:
                issues.append(f"{s.id} 分辨率过低 ({w}x{h})")
            else:
                readable += 1
        except Exception as exc:  # noqa: BLE001
            missing_ids.append(s.id)
            issues.append(f"{s.id} 图像损坏无法读取 ({exc})")

    if vision_hook is not None and not issues:
        hook_issues = vision_hook.inspect_shots(p_dir, project)
        issues.extend(hook_issues)

    return CriticReport(
        passed=len(issues) == 0,
        action="pass" if not issues else ("degrade" if missing_ids else "retry"),
        metrics={
            "total_shots": len(project.shots),
            "readable_images": readable,
            "missing_ids": missing_ids,
        },
        issues=issues,
        remediation="使用日系治愈水彩空白底图平滑补齐缺失分镜" if missing_ids else "",
    )


def evaluate_final_render(
    proj_dir: Path | str,
    project: Project,
    preview_mp4: Path | str,
) -> CriticReport:
    """校验最终成片视频可读且与主音轨时长偏差 <= 0.05s（C-9 物理指标）。"""
    p_dir = Path(proj_dir).resolve()
    out_p = Path(preview_mp4).resolve()
    issues: list[str] = []
    video_dur = 0.0
    audio_dur = project.duration
    drift = 0.0

    if not out_p.exists() or out_p.stat().st_size == 0:
        issues.append("成片预览视频不存在或为空文件")
    else:
        try:
            video_dur = probe_media_duration(out_p)
            if project.audio_path and (p_dir / project.audio_path).exists():
                audio_dur = probe_media_duration(p_dir / project.audio_path)
            drift = round(abs(video_dur - audio_dur), 3)
            if drift > 0.05:
                issues.append(f"成片与音频时长偏差 {drift:.3f}s 超过 0.05s 安全阈值")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"无法校验成片元数据: {exc}")

    return CriticReport(
        passed=len(issues) == 0,
        action="pass" if not issues else "retry",
        metrics={"video_duration": video_dur, "audio_duration": audio_dur, "av_drift_sec": drift},
        issues=issues,
        remediation="重新按精确音频时长校准渲染合成" if issues else "",
    )
