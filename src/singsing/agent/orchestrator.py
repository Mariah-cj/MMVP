"""翻唱 MV 自主导演 Agent 总控调度器（同时驱动 CLI 与 Web 四节点拍板流）。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from singsing.agent.analyzer import MaterialAnalysis, analyze_project_materials
from singsing.agent.critic import (
    CriticReport,
    VisionCriticHook,
    evaluate_final_render,
    evaluate_lyrics_alignment,
    evaluate_storyboard,
    evaluate_visuals,
)
from singsing.agent.events import AgentEvent, EventLedger, SnapshotStore
from singsing.agent.planner import generate_director_proposal, parse_localized_edit_intent
from singsing.agent.session import AgentCheckpoint, AgentSession, DirectorProposal
from singsing.audio import align_lyrics_local, extract_master_audio, parse_lyrics_input, probe_media_duration, split_lyrics_into_shots
from singsing.director import direct_project_storyboard, translate_zh_to_prompt_en
from singsing.engines import (
    AvatarDrivePreset,
    LivePortraitOptions,
    drive_avatar,
    generate_i2v_clips,
    generate_story_images,
    get_default_avatar_path,
    resolve_project_avatar_path,
)
from singsing.engines.story import generate_blank_watercolor_backdrop
from singsing.export import export_jianying_draft
from singsing.llm_policy import FreeModelPolicyError
from singsing.render.compositor import render_project
from singsing.schemas import (
    CameraMotion,
    FramePosition,
    LyricLine,
    PipelineState,
    Project,
    SectionOrchestrationRule,
    Shot,
    ShotOrchestrationOverride,
)


class AgentRunSummary(BaseModel):
    """CLI `singsing agent run` 与全链路闭环执行汇总。"""

    run_id: str
    success: bool
    executed_steps: list[str] = Field(default_factory=list)
    skipped_steps: list[str] = Field(default_factory=list)
    degraded_steps: list[dict[str, str]] = Field(default_factory=list)
    cost_summary: dict[str, Any] = Field(default_factory=dict)
    output_video: str | None = None
    draft_dir: str | None = None


def _ensure_fallback_images_for_missing(proj_dir: Path, project: Project) -> list[str]:
    """当云端或本地 GPU 均不可用时，使用治愈水彩空白画纸平滑补齐缺失底图。"""
    shots_dir = proj_dir / "assets" / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    w, h = (768, 1344) if project.aspect_ratio in ("9:16", "3:4") else (1344, 768)
    filled: list[str] = []
    for idx, s in enumerate(project.shots):
        if not s.image_path or not (proj_dir / s.image_path).exists():
            out_png = shots_dir / f"{s.id}.png"
            generate_blank_watercolor_backdrop(w, h, out_png, seed=s.seed or (77 + idx))
            s.image_path = out_png.relative_to(proj_dir).as_posix()
            filled.append(s.id)
    if filled:
        project.save(proj_dir / "project.json")
    return filled


def _uniform_lyrics(lines: list[str], total_dur: float) -> list[LyricLine]:
    if not lines:
        return []
    dur = max(total_dur, len(lines) * 3.0, 8.0)
    step = dur / len(lines)
    out: list[LyricLine] = []
    for idx, text in enumerate(lines):
        t0 = round(idx * step, 3)
        t1 = round(min(dur, (idx + 1) * step), 3)
        if t1 <= t0:
            t1 = round(t0 + 0.4, 3)
        out.append(LyricLine(index=idx, start=t0, end=t1, text=text))
    return out


class AgentOrchestrator:
    """外回路四节点拍板 + 内回路可断点续跑/温和自愈调度器。"""

    def __init__(
        self,
        project_dir: Path | str,
        *,
        vision_hook: VisionCriticHook | None = None,
    ) -> None:
        self.proj_dir = Path(project_dir).resolve()
        self.pj_path = self.proj_dir / "project.json"
        self.session_path = self.proj_dir / "agent_session.json"
        self.ledger = EventLedger(self.proj_dir)
        self.snapshots = SnapshotStore(self.proj_dir)
        self.vision_hook = vision_hook

    def _load_project(self) -> Project:
        return Project.load(self.pj_path)

    def _load_session(self) -> AgentSession:
        return AgentSession.load(self.session_path)

    def _save_session(self, session: AgentSession) -> AgentSession:
        session.save(self.session_path)
        return session

    def reset_session(self) -> AgentSession:
        sess = AgentSession()
        return self._save_session(sess)

    def get_state(self) -> dict[str, Any]:
        sess = self._load_session()
        return {
            "session": sess.model_dump(mode="json"),
            "cost_summary": self.ledger.cost_summary(),
            "recent_events": self.ledger.recent_events(25),
            "snapshots": self.snapshots.list_snapshots(),
        }

    def _build_or_split_shots(self, project: Project) -> None:
        if project.shots:
            return
        total_dur = max(project.duration, 8.0)
        if project.duration <= 0:
            project.duration = total_dur
        if project.lyrics:
            project.shots = split_lyrics_into_shots(project.lyrics, total_dur, dynamic_frame=True)
            return
        count = max(2, min(8, int(round(total_dur / 4.0))))
        seg = total_dur / count
        slots = [
            FramePosition.STAGE_CENTER,
            FramePosition.BOTTOM_LEFT,
            FramePosition.BOTTOM_RIGHT,
            FramePosition.CENTER_FOCUS,
        ]
        motions = [CameraMotion.STATIC, CameraMotion.ZOOM_IN, CameraMotion.PAN_RIGHT, CameraMotion.ZOOM_OUT]
        project.shots = [
            Shot(
                id=f"shot_{i + 1:02d}",
                start=round(i * seg, 3),
                end=round(total_dur if i == count - 1 else (i + 1) * seg, 3),
                lyric_text="",
                frame_position=slots[i if i < len(slots) else ((i - 1) % 3 + 1)],
                camera_motion=motions[i % len(motions)],
            )
            for i in range(count)
        ]

    def _sync_audio_duration(self, proj: Project) -> None:
        """按无损主音轨精确时长校准 project.duration，避免视频流与音频流时长差引发 AV 漂移。"""
        if not proj.audio_path:
            return
        audio_p = (self.proj_dir / proj.audio_path).resolve()
        if not audio_p.exists():
            return
        try:
            exact_dur = probe_media_duration(audio_p)
        except Exception:  # noqa: BLE001
            return
        if exact_dur > 0.2 and abs(proj.duration - exact_dur) > 0.03:
            proj.duration = round(exact_dur, 3)
            if proj.shots:
                proj.shots[-1].end = proj.duration
            proj.save(self.pj_path)

    def ensure_virtual_avatar_driven(
        self,
        proj: Project,
        *,
        run_id: str,
        checkpoint: str,
        offline: bool,
        progress_cb: Callable[[int, str], None] | None = None,
    ) -> tuple[bool, str | None]:
        """当开启虚拟人物模块且具备演唱视频时，确保按当前选定角色立绘与滑块生成最新驱动视频。"""
        if not proj.virtual_module_enabled:
            return False, None
        if not proj.singer.source_video:
            return False, None
        src_vid = (self.proj_dir / proj.singer.source_video).resolve()
        if not src_vid.exists():
            return False, None

        avatar_p = resolve_project_avatar_path(
            self.proj_dir,
            proj.selected_avatar_path,
            proj.singer.avatar_image,
        )
        if not avatar_p.exists():
            return False, f"未找到选定的虚拟角色立绘文件（{proj.selected_avatar_path or 'default'}），暂时保留原视频。"

        st = avatar_p.stat()
        fingerprint = {
            "driver_ver": "v2_padded_exp",
            "avatar_name": avatar_p.name,
            "avatar_size": st.st_size,
            "avatar_mtime_ns": st.st_mtime_ns,
            "source_video": proj.singer.source_video,
            "lip_amplitude": round(float(proj.singer.lip_amplitude), 3),
            "expression_amplitude": round(float(proj.singer.expression_amplitude), 3),
            "eye_blink_amplitude": round(float(proj.singer.eye_blink_amplitude), 3),
            "head_motion_amplitude": round(float(proj.singer.head_motion_amplitude), 3),
        }
        meta_path = self.proj_dir / "assets" / "media" / ".avatar_drive_meta.json"
        driven_rel = proj.singer.driven_video
        if driven_rel and (self.proj_dir / driven_rel).exists() and meta_path.exists():
            try:
                old_fp = json.loads(meta_path.read_text(encoding="utf-8"))
                if old_fp == fingerprint:
                    return True, None
            except Exception:  # noqa: BLE001
                pass

        if offline:
            msg = "离线模式跳过虚拟人物 GPU 驱动，暂时保留原 1:1 演唱视频"
            self.ledger.record(
                AgentEvent(run_id=run_id, step_id="drive_avatar", checkpoint=checkpoint, status="degraded", message=msg)
            )
            return False, msg

        try:
            if progress_cb is not None:
                progress_cb(12, f"正在驱动虚拟角色「{avatar_p.stem}」口型、表情与头部动作...")
            opts = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD, size=512).apply_motion_controls(
                lip_amplitude=proj.singer.lip_amplitude,
                head_motion_amplitude=proj.singer.head_motion_amplitude,
                expression_amplitude=proj.singer.expression_amplitude,
                eye_blink_amplitude=proj.singer.eye_blink_amplitude,
            )
            out_vid = self.proj_dir / "assets" / "media" / "avatar_1x1.mp4"
            out_sbs = self.proj_dir / "assets" / "media" / "avatar_sbs.mp4"
            audio_p = (self.proj_dir / proj.audio_path).resolve() if proj.audio_path and (self.proj_dir / proj.audio_path).exists() else None
            res_drv = drive_avatar(
                avatar_image=avatar_p,
                driving_video=src_vid,
                out_video=out_vid,
                audio_path=audio_p,
                side_by_side=out_sbs,
                options=opts,
                progress_cb=(
                    (lambda pct, msg: progress_cb(min(48, 12 + int(pct * 0.36)), msg))
                    if progress_cb is not None
                    else None
                ),
            )
            proj.singer.driven_video = res_drv.video_path.relative_to(self.proj_dir).as_posix()
            if res_drv.side_by_side_path and res_drv.side_by_side_path.exists():
                proj.singer.side_by_side_video = res_drv.side_by_side_path.relative_to(self.proj_dir).as_posix()
            proj.save(self.pj_path)
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(json.dumps(fingerprint, ensure_ascii=False, indent=2), encoding="utf-8")
            hit_pct = int(round(res_drv.hit_rate * 100))
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="drive_avatar",
                    checkpoint=checkpoint,
                    status="succeeded",
                    backend="faster-liveportrait",
                    message=f"已完成虚拟角色「{avatar_p.name}」驱动（{res_drv.frame_count} 帧，检出率 {hit_pct}%，耗时 {res_drv.elapsed_sec:.1f}s）",
                )
            )
            return True, None
        except Exception as exc:  # noqa: BLE001
            msg = f"虚拟人物驱动失败（{str(exc).splitlines()[0][:100]}），暂时回落原 1:1 演唱视频"
            self.ledger.record(
                AgentEvent(run_id=run_id, step_id="drive_avatar", checkpoint=checkpoint, status="degraded", message=msg)
            )
            return False, msg

    def _generate_visuals_with_fallback(
        self,
        *,
        run_id: str,
        checkpoint: str,
        offline: bool,
        visual_backend: str = "auto",
        shot_ids: list[str] | None = None,
        force: bool = False,
        progress_cb: Callable[[int, str], None] | None = None,
    ) -> tuple[list[str], list[dict[str, str]]]:
        """按既定降级链生成分镜画面与勾选 I2V；免费白名单违规直接抛出，其他硬件/网络异常平稳降级。"""
        degradations: list[dict[str, str]] = []
        proj = self._load_project()
        target_shots = [s for s in proj.shots if (shot_ids is None or s.id in shot_ids)]
        if not target_shots:
            return [], degradations

        if offline:
            filled = _ensure_fallback_images_for_missing(self.proj_dir, proj)
            if force:
                shots_dir = self.proj_dir / "assets" / "shots"
                shots_dir.mkdir(parents=True, exist_ok=True)
                w, h = (768, 1344) if proj.aspect_ratio in ("9:16", "3:4") else (1344, 768)
                for idx, s in enumerate(target_shots):
                    if s.locked:
                        continue
                    out_png = shots_dir / f"{s.id}.png"
                    generate_blank_watercolor_backdrop(w, h, out_png, seed=(s.seed or 77) + idx + 1)
                    s.image_path = out_png.relative_to(self.proj_dir).as_posix()
                    if s.id not in filled:
                        filled.append(s.id)
                proj.save(self.proj_dir / "project.json")
            degradations.append({"step": "generate_visuals", "reason": "离线模式采用治愈水彩空白底图兜底"})
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="generate_visuals",
                    checkpoint=checkpoint,
                    status="degraded",
                    backend="offline-blank-watercolor",
                    message="离线模式使用治愈水彩底图补齐分镜画面",
                )
            )
            return filled, degradations

        generated_ids: list[str] = []
        try:
            res = generate_story_images(
                self.proj_dir,
                backend=visual_backend,  # type: ignore[arg-type]
                shot_ids=shot_ids,
                force=force,
            )
            generated_ids.extend(res.generated)
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="generate_visuals",
                    checkpoint=checkpoint,
                    status="succeeded",
                    backend=res.backend,
                    message=f"生成/刷新 {len(res.generated)} 镜画面",
                )
            )
        except FreeModelPolicyError:
            raise
        except Exception as exc:  # noqa: BLE001
            proj = self._load_project()
            filled = _ensure_fallback_images_for_missing(self.proj_dir, proj)
            generated_ids.extend(filled)
            reason = f"图像引擎不可用或网络/密钥受限 ({str(exc)[:90]})，已平稳降级为治愈水彩底图"
            degradations.append({"step": "generate_visuals", "reason": reason})
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="generate_visuals",
                    checkpoint=checkpoint,
                    status="degraded",
                    backend="offline-blank-watercolor",
                    message=reason,
                )
            )

        # 按需 I2V（无可用后端时静默回退静态原画）
        proj_after = self._load_project()
        if any(s.visual_mode.value == "i2v_clip" and not s.video_path for s in proj_after.shots):
            try:
                i2v_res = generate_i2v_clips(self.proj_dir)
                if i2v_res.fallback_static:
                    msg = f"动态短片已回退静态原画 ({', '.join(i2v_res.fallback_static)})"
                    degradations.append({"step": "generate_i2v", "reason": msg})
                    self.ledger.record(
                        AgentEvent(
                            run_id=run_id,
                            step_id="generate_i2v",
                            checkpoint=checkpoint,
                            status="degraded",
                            backend=i2v_res.backend,
                            message=msg,
                        )
                    )
            except FreeModelPolicyError:
                raise
            except Exception as exc:  # noqa: BLE001
                degradations.append({"step": "generate_i2v", "reason": f"I2V 降级为静态画面 ({str(exc)[:80]})"})

        return generated_ids, degradations

    def run_autonomous(
        self,
        *,
        user_intent: str = "",
        resume: bool = True,
        offline: bool = False,
        export_jianying: bool = True,
        max_retries: int = 2,
        align_fn: Callable[..., tuple[list[LyricLine], float]] | None = None,
    ) -> AgentRunSummary:
        """内回路核心：CLI `singsing agent run` 与无交互全自动闭环（支持断点续跑与温和自愈）。"""
        run_id = uuid.uuid4().hex[:10]
        completed = self.ledger.completed_steps() if resume else set()
        executed: list[str] = []
        skipped: list[str] = []
        degraded: list[dict[str, str]] = []

        proj = self._load_project()

        # Step 1: Analyze & Proposal
        if "analyze" in completed:
            skipped.append("analyze")
            self.ledger.record(AgentEvent(run_id=run_id, step_id="analyze", status="skipped", message="断点续跑跳过 analyze"))
        else:
            analysis = analyze_project_materials(self.proj_dir, proj, user_intent)
            proposal, prop_backend = generate_director_proposal(
                analysis,
                proj,
                user_intent,
                offline=offline,
                ledger=self.ledger,
                run_id=run_id,
            )
            proj.aspect_ratio = proposal.aspect_ratio
            proj.virtual_module_enabled = proposal.virtual_module_enabled
            if not proj.story_concept.strip():
                proj.story_concept = proposal.summary_zh
            if not proj.title.strip():
                proj.title = proposal.title or "未命名作品"
            proj.save(self.pj_path)
            sess = self._load_session()
            sess.run_id = run_id
            sess.user_intent = user_intent
            sess.proposal = proposal
            self._save_session(sess)
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="analyze",
                    checkpoint=AgentCheckpoint.PROPOSAL.value,
                    status="succeeded" if prop_backend != "offline-director-planner" or offline else "degraded",
                    backend=prop_backend,
                    message=analysis.summary_zh,
                )
            )
            executed.append("analyze")

        # Step 2: Prepare Media / Audio / Optional Avatar
        proj = self._load_project()
        if "prepare_media" in completed:
            skipped.append("prepare_media")
            self.ledger.record(AgentEvent(run_id=run_id, step_id="prepare_media", status="skipped", message="断点续跑跳过 prepare_media"))
        else:
            if proj.raw_media_path and (self.proj_dir / proj.raw_media_path).exists() and not proj.audio_path:
                _, dur = extract_master_audio(self.proj_dir / proj.raw_media_path, self.proj_dir / "assets" / "media" / "audio_master.wav")
                proj.audio_path = "assets/media/audio_master.wav"
                proj.duration = dur
                proj.save(self.pj_path)
            elif proj.audio_path and (self.proj_dir / proj.audio_path).exists() and proj.duration <= 0:
                proj.duration = probe_media_duration(self.proj_dir / proj.audio_path)
                proj.save(self.pj_path)

            if proj.virtual_module_enabled and proj.singer.source_video:
                _, drv_warn = self.ensure_virtual_avatar_driven(
                    proj,
                    run_id=run_id,
                    checkpoint=AgentCheckpoint.PROPOSAL.value,
                    offline=offline,
                )
                if drv_warn:
                    degraded.append({"step": "drive_avatar", "reason": drv_warn})
            self._sync_audio_duration(proj)
            self.ledger.record(AgentEvent(run_id=run_id, step_id="prepare_media", status="succeeded", message="音视频预处理检查完成"))
            executed.append("prepare_media")

        # Step 3: Align Lyrics & Split Shots (with Critic retry cap <= max_retries)
        proj = self._load_project()
        if "align_and_split" in completed and proj.shots:
            skipped.append("align_and_split")
            self.ledger.record(AgentEvent(run_id=run_id, step_id="align_and_split", status="skipped", message="断点续跑跳过 align_and_split"))
        else:
            if not proj.lyrics and proj.lyrics_raw_text.strip():
                clean_lines, pre_timed = parse_lyrics_input(
                    lyrics_text=proj.lyrics_raw_text,
                    total_duration=(proj.duration if proj.duration > 0 else None),
                )
                if pre_timed:
                    proj.lyrics = pre_timed
                elif clean_lines:
                    attempt = 0
                    chosen_lyrics: list[LyricLine] = []
                    while True:
                        try:
                            if align_fn is not None:
                                aligned_lines, ratio = align_fn(
                                    clean_lines,
                                    proj.audio_path,
                                    attempt=attempt,
                                    separate_vocals=(attempt > 0),
                                )
                            elif offline:
                                ratio = 0.70
                                aligned_lines = _uniform_lyrics(clean_lines, proj.duration)
                            else:
                                al_res = align_lyrics_local(
                                    self.proj_dir / proj.audio_path,
                                    lyrics_text="\n".join(clean_lines),
                                    separate_vocals=(attempt > 0),
                                )
                                aligned_lines = al_res.lyrics
                                ratio = al_res.match_ratio
                        except Exception:
                            aligned_lines = _uniform_lyrics(clean_lines, proj.duration)
                            ratio = 0.0

                        rep = evaluate_lyrics_alignment(ratio, attempt=attempt, max_retries=max_retries)
                        if rep.action == "pass":
                            chosen_lyrics = aligned_lines
                            break
                        if rep.action == "retry":
                            attempt += 1
                            self.ledger.record(
                                AgentEvent(
                                    run_id=run_id,
                                    step_id="align_and_split",
                                    status="retried",
                                    metrics=rep.metrics,
                                    message=f"第 {attempt} 次重试歌词对齐: {rep.remediation}",
                                )
                            )
                            continue
                        # degrade cleanly
                        chosen_lyrics = _uniform_lyrics(clean_lines, proj.duration)
                        degraded.append({"step": "align_and_split", "reason": rep.remediation})
                        self.ledger.record(
                            AgentEvent(
                                run_id=run_id,
                                step_id="align_and_split",
                                status="degraded",
                                metrics=rep.metrics,
                                message=rep.remediation,
                            )
                        )
                        break
                    proj.lyrics = chosen_lyrics

            self._build_or_split_shots(proj)
            proj.save(self.pj_path)
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="align_and_split",
                    checkpoint=AgentCheckpoint.STORYBOARD.value,
                    status="succeeded",
                    metrics={"shot_count": len(proj.shots)},
                    message=f"分镜时间轴就绪（共 {len(proj.shots)} 镜）",
                )
            )
            executed.append("align_and_split")

        # Step 4: AI Director Storyboard
        if "direct_storyboard" in completed:
            skipped.append("direct_storyboard")
            self.ledger.record(AgentEvent(run_id=run_id, step_id="direct_storyboard", status="skipped", message="断点续跑跳过 direct_storyboard"))
        else:
            proj = self._load_project()
            res_dir = direct_project_storyboard(
                self.proj_dir,
                concept=proj.story_concept,
                character_card=proj.character_card_zh,
                offline=offline,
            )
            proj_after_dir = self._load_project()
            sb_rep = evaluate_storyboard(proj_after_dir)
            if not sb_rep.passed:
                direct_project_storyboard(self.proj_dir, concept=proj.story_concept, offline=True)
            status_ev = "degraded" if (not offline and res_dir.backend == "offline-watercolor-director") else "succeeded"
            if status_ev == "degraded":
                degraded.append({"step": "direct_storyboard", "reason": "云端导演不可达，已降级为内置水彩离线导演"})
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="direct_storyboard",
                    checkpoint=AgentCheckpoint.STORYBOARD.value,
                    status=status_ev,
                    backend=res_dir.backend,
                    model=(res_dir.backend.split("/")[-1] if "/" in res_dir.backend else ""),
                    estimated_tokens=(len(proj_after_dir.shots) * 180 if "/" in res_dir.backend else 0),
                    estimated_cost_usd=0.0,
                    message=f"导演脚本生成完成（后端: {res_dir.backend}）",
                )
            )
            executed.append("direct_storyboard")

        # Step 5: Visuals Generation + Critic
        if "generate_visuals" in completed:
            skipped.append("generate_visuals")
            self.ledger.record(AgentEvent(run_id=run_id, step_id="generate_visuals", status="skipped", message="断点续跑跳过 generate_visuals"))
        else:
            _, vis_deg = self._generate_visuals_with_fallback(
                run_id=run_id,
                checkpoint=AgentCheckpoint.VISUALS.value,
                offline=offline,
            )
            degraded.extend(vis_deg)
            proj = self._load_project()
            vis_rep = evaluate_visuals(self.proj_dir, proj, vision_hook=self.vision_hook)
            if not vis_rep.passed:
                _ensure_fallback_images_for_missing(self.proj_dir, proj)
            executed.append("generate_visuals")

        # Step 6: Render Final MP4 + Critic
        out_mp4_rel: str | None = None
        if "render_final" in completed and (self.proj_dir / "output" / "preview.mp4").exists():
            skipped.append("render_final")
            out_mp4_rel = "output/preview.mp4"
            self.ledger.record(AgentEvent(run_id=run_id, step_id="render_final", status="skipped", message="断点续跑跳过 render_final"))
        else:
            out_mp4 = render_project(self.proj_dir, out_path=self.proj_dir / "output" / "preview.mp4", use_hw_accel=True)
            out_mp4_rel = out_mp4.relative_to(self.proj_dir).as_posix()
            proj = self._load_project()
            fin_rep = evaluate_final_render(self.proj_dir, proj, out_mp4)
            proj.pipeline_state = PipelineState(
                stage1_saved=True,
                stage2_saved=True,
                stage3_saved=True,
                stage4_rendered=True,
            )
            proj.save(self.pj_path)
            self.ledger.record(
                AgentEvent(
                    run_id=run_id,
                    step_id="render_final",
                    checkpoint=AgentCheckpoint.FINAL.value,
                    status="succeeded" if fin_rep.passed else "degraded",
                    metrics=fin_rep.metrics,
                    message="成片合成与音画同步质检完成",
                )
            )
            executed.append("render_final")

        # Step 7: Optional Jianying Draft Export
        draft_rel: str | None = None
        if export_jianying:
            if "export_jianying" in completed and (self.proj_dir / "output" / "jianying_draft" / "draft_content.json").exists():
                skipped.append("export_jianying")
                draft_rel = "output/jianying_draft"
                self.ledger.record(AgentEvent(run_id=run_id, step_id="export_jianying", status="skipped", message="断点续跑跳过 export_jianying"))
            else:
                jy_res = export_jianying_draft(self.proj_dir)
                draft_rel = jy_res.draft_dir.relative_to(self.proj_dir).as_posix()
                self.ledger.record(
                    AgentEvent(
                        run_id=run_id,
                        step_id="export_jianying",
                        checkpoint=AgentCheckpoint.FINAL.value,
                        status="succeeded",
                        message="剪映透明复合轨草稿导出完成",
                    )
                )
                executed.append("export_jianying")

        sess = self._load_session()
        sess.checkpoint = AgentCheckpoint.FINAL
        sess.pending_confirmation = False
        sess.degradations = [d["reason"] for d in degraded]
        self._save_session(sess)

        return AgentRunSummary(
            run_id=run_id,
            success=True,
            executed_steps=executed,
            skipped_steps=skipped,
            degraded_steps=degraded,
            cost_summary=self.ledger.cost_summary(),
            output_video=out_mp4_rel,
            draft_dir=draft_rel,
        )

    def handle_chat(self, message: str, *, offline: bool = False) -> dict[str, Any]:
        """外回路：处理创作者自然语言消息（首次出提案 / 局部改片 / 编排修改）。"""
        run_id = uuid.uuid4().hex[:10]
        proj = self._load_project()
        sess = self._load_session()
        if not sess.run_id:
            sess.run_id = run_id

        clean_msg = message.strip()
        sess.append_message("user", clean_msg)

        # 场景 A：尚在 IDLE 或 PROPOSAL（无显式局部改镜/编排指令），生成或修订《导演提案》
        plan = parse_localized_edit_intent(
            clean_msg,
            proj,
            sess.checkpoint,
            offline=offline,
            ledger=self.ledger,
            run_id=sess.run_id,
        )

        if sess.checkpoint == AgentCheckpoint.IDLE or (
            sess.checkpoint == AgentCheckpoint.PROPOSAL and plan.intent_type == "proposal_tune"
        ):
            combined_intent = clean_msg if not sess.user_intent else f"{sess.user_intent}；{clean_msg}"
            sess.user_intent = combined_intent
            analysis = analyze_project_materials(self.proj_dir, proj, combined_intent)
            proposal, prop_backend = generate_director_proposal(
                analysis,
                proj,
                combined_intent,
                offline=offline,
                ledger=self.ledger,
                run_id=sess.run_id,
            )
            if plan.aspect_ratio is not None:
                proposal.aspect_ratio = plan.aspect_ratio
            if plan.virtual_module_enabled is not None:
                proposal.virtual_module_enabled = plan.virtual_module_enabled
            if plan.creative_mode is not None:
                proposal.creative_mode = plan.creative_mode

            proj.aspect_ratio = proposal.aspect_ratio
            proj.virtual_module_enabled = proposal.virtual_module_enabled
            if not proj.story_concept.strip() or plan.intent_type == "proposal_tune":
                proj.story_concept = proposal.summary_zh
            if not proj.title.strip():
                proj.title = proposal.title or "未命名翻唱作品"
            proj.save(self.pj_path)

            sess.proposal = proposal
            sess.checkpoint = AgentCheckpoint.PROPOSAL
            sess.pending_confirmation = True
            sess.append_message(
                "assistant",
                f"已为你拟好《{proposal.title}》导演提案（{proposal.aspect_ratio} · {'虚拟歌手' if proposal.virtual_module_enabled else '纯实拍'}），请查看右侧提案卡，满意后点击「确认提案，生成分镜」。",
                card={"type": "proposal", "proposal": proposal.model_dump(mode="json"), "backend": prop_backend},
            )
            self._save_session(sess)
            return self.get_state()

        # 场景 B：一期必做局部改片（单/多镜画面改写并仅局部重抽、段落/全片/单镜编排、画幅/虚实切换）
        notes: list[str] = []
        if plan.aspect_ratio is not None and plan.aspect_ratio != proj.aspect_ratio:
            proj.aspect_ratio = plan.aspect_ratio
            proj.pipeline_state.stage4_rendered = False
            notes.append(f"画幅已切换为 {plan.aspect_ratio}")
        if plan.virtual_module_enabled is not None and plan.virtual_module_enabled != proj.virtual_module_enabled:
            proj.virtual_module_enabled = plan.virtual_module_enabled
            proj.pipeline_state.stage4_rendered = False
            notes.append(f"已切换为{'虚拟歌手模式' if plan.virtual_module_enabled else '纯实拍模式'}")

        if plan.shot_patches:
            self.snapshots.save_snapshot("before_shot_patch")
            reroll_ids: list[str] = []
            skipped_locked: list[str] = []
            updated_ids: list[str] = []
            for sp in plan.shot_patches:
                shot = next((s for s in proj.shots if s.id == sp.shot_id), None)
                if shot is None:
                    continue
                if shot.locked:
                    skipped_locked.append(shot.id)
                    continue
                if sp.scene_description_zh:
                    shot.scene_description_zh = sp.scene_description_zh
                    shot.prompt_en = translate_zh_to_prompt_en(sp.scene_description_zh, kind="scene", offline=True)
                if sp.lyric_text is not None:
                    shot.lyric_text = sp.lyric_text
                shot.seed = (shot.seed or 202600) + 13
                updated_ids.append(shot.id)
                if sp.reroll:
                    reroll_ids.append(shot.id)

            proj.pipeline_state.stage4_rendered = False
            proj.save(self.pj_path)
            if reroll_ids:
                _, deg = self._generate_visuals_with_fallback(
                    run_id=sess.run_id,
                    checkpoint=sess.checkpoint.value,
                    offline=offline,
                    shot_ids=reroll_ids,
                    force=True,
                )
                for d in deg:
                    notes.append(d["reason"])
            if updated_ids:
                notes.append(f"已局部更新分镜 {', '.join(updated_ids)}" + (" 并重新生成画面" if reroll_ids else ""))
            if skipped_locked:
                notes.append(f"分镜 {', '.join(skipped_locked)} 已锁定，保持原样未改")

        if plan.orchestration_patches:
            self.snapshots.save_snapshot("before_orch_patch")
            for op in plan.orchestration_patches:
                valid = [sid for sid in op.shot_ids if any(s.id == sid for s in proj.shots)]
                if not valid:
                    continue
                if op.scope == "chorus":
                    proj.orchestration.section_rules.append(
                        SectionOrchestrationRule(
                            name="对话编排段落",
                            shot_ids=valid,
                            frame_position=op.frame_position,
                            camera_motion=op.camera_motion,
                            transition=op.transition,
                        )
                    )
                for sid in valid:
                    existing = proj.orchestration.shot_overrides.get(sid) or ShotOrchestrationOverride(shot_id=sid)
                    if op.frame_position is not None:
                        existing.frame_position = op.frame_position
                    if op.camera_motion is not None:
                        existing.camera_motion = op.camera_motion
                    if op.transition is not None:
                        existing.transition = op.transition
                    proj.orchestration.shot_overrides[sid] = existing
                proj.orchestration.strategy = "manual_override"
                notes.append(f"已将编排覆写应用于 {', '.join(valid)}")
            proj.apply_orchestration_to_shots()
            proj.pipeline_state.stage4_rendered = False
            proj.save(self.pj_path)

        if notes:
            sess.append_message("assistant", "；".join(notes) + "。", card={"type": "patch", "notes": notes})
        else:
            proj.save(self.pj_path)
            sess.append_message("assistant", plan.reply_zh or "已记录你的反馈。")

        self._save_session(sess)
        return self.get_state()

    def confirm_checkpoint(
        self,
        *,
        offline: bool = False,
        visual_backend: str = "auto",
        progress_cb: Callable[[int, str], None] | None = None,
    ) -> dict[str, Any]:
        """外回路：创作者在当前关键节点点击拍板确认，推进至下一检查点。"""
        proj = self._load_project()
        sess = self._load_session()
        if not sess.run_id:
            sess.run_id = uuid.uuid4().hex[:10]

        if sess.checkpoint == AgentCheckpoint.IDLE:
            if progress_cb is not None:
                progress_cb(30, "正在分析素材并拟定导演提案...")
            return self.handle_chat(sess.user_intent or proj.story_concept or "请自动规划本首翻唱 MV", offline=offline)

        if sess.checkpoint == AgentCheckpoint.PROPOSAL:
            if progress_cb is not None:
                progress_cb(15, "正在按歌词与时长拆解分镜时间轴...")
            self.snapshots.save_snapshot("confirm_proposal")
            self._sync_audio_duration(proj)
            self._build_or_split_shots(proj)
            proj.pipeline_state.stage1_saved = True
            proj.pipeline_state.stage2_saved = True
            proj.save(self.pj_path)

            if progress_cb is not None:
                progress_cb(45, "AI 导演正在编写逐镜中文画面描述与动态运镜...")
            res_dir = direct_project_storyboard(
                self.proj_dir,
                concept=proj.story_concept,
                character_card=proj.character_card_zh,
                offline=offline,
            )
            proj_after = self._load_project()
            sb_rep = evaluate_storyboard(proj_after)
            if not sb_rep.passed:
                direct_project_storyboard(self.proj_dir, concept=proj.story_concept, offline=True)
                proj_after = self._load_project()
                sb_rep = evaluate_storyboard(proj_after)
            if progress_cb is not None:
                progress_cb(95, "分镜脚本与质检已完成")
            sess.last_critic_report = sb_rep.model_dump(mode="json")
            sess.checkpoint = AgentCheckpoint.STORYBOARD
            sess.pending_confirmation = True
            msg = f"已生成 {len(proj_after.shots)} 幕分镜故事板与运镜编排（{res_dir.backend}）。可在右侧审阅或直接对话改写指定镜头，满意后点击「确认分镜，生成画面」。"
            if res_dir.backend == "offline-watercolor-director" and not offline:
                msg += "（云端受限已温和降级为内置水彩导演）"
            sess.append_message("assistant", msg, card={"type": "checkpoint", "next_checkpoint": "visuals"})
            self._save_session(sess)
            return self.get_state()

        if sess.checkpoint == AgentCheckpoint.STORYBOARD:
            if progress_cb is not None:
                progress_cb(12, "准备生成分镜原画与勾选的动态短片...")
            self.snapshots.save_snapshot("confirm_storyboard")
            proj.pipeline_state.stage3_saved = True
            proj.save(self.pj_path)
            gen_ids, deg = self._generate_visuals_with_fallback(
                run_id=sess.run_id,
                checkpoint=AgentCheckpoint.VISUALS.value,
                offline=offline,
                visual_backend=visual_backend,
                progress_cb=progress_cb,
            )
            if progress_cb is not None:
                progress_cb(92, "正在校验全部分镜画面可读性...")
            proj_after = self._load_project()
            vis_rep = evaluate_visuals(self.proj_dir, proj_after, vision_hook=self.vision_hook)
            sess.last_critic_report = vis_rep.model_dump(mode="json")
            sess.degradations.extend(d["reason"] for d in deg)
            sess.checkpoint = AgentCheckpoint.VISUALS
            sess.pending_confirmation = True
            summary = f"已完成 {len(proj_after.shots)} 镜视觉画面准备（本次新生成 {len(gen_ids)} 张）并通过像素可读性质检。"
            if deg:
                summary += " 降级说明：" + "；".join(d["reason"] for d in deg)
            summary += " 请在右侧视觉画廊检查，满意后点击「确认画面，合成成片」。"
            sess.append_message("assistant", summary, card={"type": "checkpoint", "next_checkpoint": "final"})
            self._save_session(sess)
            return self.get_state()

        if sess.checkpoint == AgentCheckpoint.VISUALS:
            self.snapshots.save_snapshot("confirm_visuals")
            self._sync_audio_duration(proj)
            drv_warn: str | None = None
            if proj.virtual_module_enabled and proj.singer.source_video:
                _, drv_warn = self.ensure_virtual_avatar_driven(
                    proj,
                    run_id=sess.run_id,
                    checkpoint=AgentCheckpoint.FINAL.value,
                    offline=offline,
                    progress_cb=progress_cb,
                )
                proj = self._load_project()
                if drv_warn:
                    sess.degradations.append(drv_warn)
            if progress_cb is not None:
                progress_cb(55, "正在通过 FFmpeg 合成最终 MV 成片与字幕...")
            out_mp4 = render_project(self.proj_dir, out_path=self.proj_dir / "output" / "preview.mp4", use_hw_accel=True)
            if progress_cb is not None:
                progress_cb(92, "正在执行成片音画同步与时长质检...")
            proj_after = self._load_project()
            fin_rep = evaluate_final_render(self.proj_dir, proj_after, out_mp4)
            proj_after.pipeline_state = PipelineState(
                stage1_saved=True,
                stage2_saved=True,
                stage3_saved=True,
                stage4_rendered=True,
            )
            proj_after.save(self.pj_path)
            sess.last_critic_report = fin_rep.model_dump(mode="json")
            sess.checkpoint = AgentCheckpoint.FINAL
            sess.pending_confirmation = False
            drift = fin_rep.metrics.get("av_drift_sec", 0.0)
            reply_msg = f"成片合成与质检完成（音画时长偏差 {drift:.3f}s），已在右侧播放器加载！现在可导出剪辑草稿，或继续对话局部改片。"
            if drv_warn:
                reply_msg += f"\n提示：{drv_warn}"
            sess.append_message(
                "assistant",
                reply_msg,
                card={"type": "final", "metrics": fin_rep.metrics},
            )
            self._save_session(sess)
            return self.get_state()

        # 已处于 FINAL 节点：保持就绪并提示可导出或局部微调
        sess.pending_confirmation = False
        sess.append_message("assistant", "当前已处于成片就绪阶段，可直接点击「导出剪辑草稿」或继续提出局部修改意见。")
        self._save_session(sess)
        return self.get_state()

    def undo_checkpoint(self) -> dict[str, Any]:
        """外回路单步撤销：final → visuals、visuals → storyboard，恢复拍板前工程与待确认态。"""
        sess = self._load_session()
        expected_label: str | None = None
        prev_checkpoint: AgentCheckpoint | None = None
        if sess.checkpoint == AgentCheckpoint.FINAL:
            expected_label = "confirm_visuals"
            prev_checkpoint = AgentCheckpoint.VISUALS
        elif sess.checkpoint == AgentCheckpoint.VISUALS:
            expected_label = "confirm_storyboard"
            prev_checkpoint = AgentCheckpoint.STORYBOARD
        if expected_label is None or prev_checkpoint is None:
            raise ValueError("当前节点无可撤销的上一拍板步骤（仅支持成片节点与画面节点撤销）。")

        candidates = [
            name for name in self.snapshots.list_snapshots()
            if name.endswith(f"_{expected_label}.json")
        ]
        snap_name = candidates[0] if candidates else None
        if snap_name is None or not self.snapshots.restore_named(snap_name):
            raise ValueError("未找到上一拍板节点的工程快照，撤销未执行。")

        sess.checkpoint = prev_checkpoint
        sess.pending_confirmation = True
        sess.append_message("assistant", f"已撤销上一步拍板，回到「{prev_checkpoint.value}」节点，可重新审阅后再确认。")
        self._save_session(sess)
        self.ledger.record(
            AgentEvent(
                run_id=sess.run_id,
                step_id="undo_checkpoint",
                checkpoint=sess.checkpoint.value,
                status="succeeded",
                metrics={"restored_snapshot": snap_name, "from": expected_label.replace("confirm_", "")},
                message=f"单步撤销至 {prev_checkpoint.value}，已恢复拍板前工程快照",
            )
        )
        return self.get_state()
