"""Agent 导演规划与一期自然语言局部改片意图解析（100% 经由 llm_policy 路由）。"""

from __future__ import annotations

import json
import re
import urllib.error
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from singsing.agent.analyzer import MaterialAnalysis
from singsing.agent.events import AgentEvent, EventLedger
from singsing.agent.session import AgentCheckpoint, DirectorProposal
from singsing.config import AspectRatioLiteral
from singsing.director.storyboard import _extract_json_object, _post_chat_completion
from singsing.llm_policy import FreeModelPolicyError, resolve_director_targets, validate_model_access
from singsing.schemas import CameraMotion, FramePosition, Project, ShotTransitionType


class LocalizedShotPatch(BaseModel):
    """单镜局部画面或歌词补丁。"""

    shot_id: str
    scene_description_zh: str | None = None
    lyric_text: str | None = None
    reroll: bool = False


class LocalizedOrchestrationPatch(BaseModel):
    """自然语言编排覆写补丁（写入 OrchestrationConfig）。"""

    scope: Literal["all", "chorus", "shot"] = "shot"
    shot_ids: list[str] = Field(default_factory=list)
    frame_position: FramePosition | None = None
    camera_motion: CameraMotion | None = None
    transition: ShotTransitionType | None = None


class LocalizedEditPlan(BaseModel):
    """创作者对话指令解析后的结构化改片/编排计划。"""

    intent_type: Literal[
        "proposal_tune",
        "localized_shot_edit",
        "orchestration_edit",
        "general_reply",
    ] = "general_reply"
    reply_zh: str = ""
    aspect_ratio: AspectRatioLiteral | None = None
    virtual_module_enabled: bool | None = None
    creative_mode: Literal["story_narrative", "stage_atmosphere"] | None = None
    story_concept: str | None = None
    shot_patches: list[LocalizedShotPatch] = Field(default_factory=list)
    orchestration_patches: list[LocalizedOrchestrationPatch] = Field(default_factory=list)


def _estimate_tokens(text: str) -> int:
    return max(32, int(len(text) * 1.4))


def _extract_lyrics_lines(project: Project) -> list[str]:
    """提取工程内全部有效歌词（优先带时间轴，其次原始歌词正文），供导演提案严格紧扣歌词。"""
    if project.lyrics:
        lines = [
            f"[{line.start:.1f}s-{line.end:.1f}s] {line.text.strip()}"
            for line in project.lyrics
            if line.text and line.text.strip()
        ]
        if lines:
            return lines
    if project.lyrics_raw_text and project.lyrics_raw_text.strip():
        raw_lines = [ln.strip() for ln in project.lyrics_raw_text.splitlines() if ln.strip()]
        if raw_lines:
            return raw_lines
    return [
        f"[{s.start:.1f}s-{s.end:.1f}s] {s.lyric_text.strip()}"
        for s in project.shots
        if s.lyric_text and s.lyric_text.strip()
    ]


def _offline_proposal(
    analysis: MaterialAnalysis,
    project: Project,
    user_intent: str,
) -> DirectorProposal:
    title = project.title.strip() or ("未命名作品" if analysis.has_audio else "新翻唱 MV")
    mode = analysis.suggested_mode
    style_zh = (
        "炫彩光影演唱会舞美风格，柔光光晕与律动粒子"
        if mode == "stage_atmosphere"
        else "日系治愈手绘水彩绘本风，暖杏纸纹与温柔光尘"
    )
    lyrics_lines = _extract_lyrics_lines(project)
    plain_lyrics = [re.sub(r"^\[[^\]]+\]\s*", "", ln).strip() for ln in lyrics_lines if ln.strip()]
    if plain_lyrics:
        excerpt = " / ".join(plain_lyrics[:3])
        intent_prefix = f"{user_intent.strip()}。" if user_intent.strip() else ""
        concept = f"{intent_prefix}紧扣歌词「{excerpt}」展开细腻回忆叙事，让每一句歌词意象逐镜自然流转。"
        arc = [f"呼应「{ln[:16]}」" for ln in plain_lyrics[:4]]
        shot_cnt = max(3, min(10, len(plain_lyrics)))
    else:
        concept = (
            user_intent.strip()
            or project.story_concept.strip()
            or f"围绕《{title}》呈现「{'、'.join(analysis.key_themes)}」的视听氛围。"
        )
        arc = ["晨曦微光引入", "主歌温情递进", "副歌情绪聚焦", "星夜余韵收尾"]
        shot_cnt = max(3, min(10, int(round(max(12.0, analysis.duration) / 5.0))))
    rationale = (
        f"基于 {analysis.duration:.1f}s 素材与「{', '.join(analysis.key_themes)}」主题，"
        f"建议采用 {analysis.suggested_aspect_ratio} 画幅与{'虚拟人物相框' if analysis.suggested_virtual else '纯实拍直入相框'}方案。"
    )
    return DirectorProposal(
        title=title,
        creative_mode=mode,
        visual_style_zh=style_zh,
        aspect_ratio=analysis.suggested_aspect_ratio,
        virtual_module_enabled=analysis.suggested_virtual,
        summary_zh=concept,
        mood_arc=arc,
        recommended_shot_count=shot_cnt,
        rationale_zh=rationale,
    )


def generate_director_proposal(
    analysis: MaterialAnalysis,
    project: Project,
    user_intent: str = "",
    *,
    offline: bool = False,
    ledger: EventLedger | None = None,
    run_id: str = "",
) -> tuple[DirectorProposal, str]:
    """结合素材分析与用户意图生成《导演提案》（经 llm_policy 严格路由，失败平滑降级离线规则）。"""
    load_dotenv(override=False)
    fallback = _offline_proposal(analysis, project, user_intent)

    if offline:
        return fallback, "offline-director-planner"

    targets = resolve_director_targets()
    if not targets:
        return fallback, "offline-director-planner"

    lyrics_lines = _extract_lyrics_lines(project)
    system_prompt = (
        "你是翻唱 MV 自主导演策划大脑。请基于素材分析、完整歌词内容与创作者想法输出严格 JSON：\n"
        '{"title":"作品标题","creative_mode":"story_narrative|stage_atmosphere","visual_style_zh":"画风描述",'
        '"aspect_ratio":"9:16|16:9|3:4|4:3","virtual_module_enabled":true,"summary_zh":"全片核心构思(80-150字)",'
        '"mood_arc":["分段1","分段2","分段3"],"recommended_shot_count":6,"rationale_zh":"推荐理由"}\n'
        "【硬性原则】：\n"
        "1. 若输入提供了 lyrics_timeline / lyrics_full_text，你的 title、summary_zh、mood_arc 必须严格紧扣歌词里的真实人物、具体意象、事件与情感走向（例如相遇、外貌细节、回忆对话、星空思念、告别等），严禁脱离歌词凭空编造毫无关系的剧情（如草丛萤火虫或害怕黑暗等套话）！\n"
        "2. mood_arc 的每一段都应自然对应歌词的前中后发展脉络；recommended_shot_count 优先贴合歌词句数。\n"
        "3. 只输出纯 JSON 对象，不要包含解释或 Markdown 代码块。"
    )
    user_prompt = json.dumps(
        {
            "analysis": analysis.model_dump(mode="json"),
            "existing_title": project.title,
            "existing_concept": project.story_concept,
            "lyrics_timeline": lyrics_lines,
            "lyrics_full_text": "\n".join(lyrics_lines),
            "user_intent": user_intent,
        },
        ensure_ascii=False,
    )

    last_err = ""
    for target in targets:
        safe_model = validate_model_access(target.provider, target.model, modality="text")
        try:
            content = _post_chat_completion(
                target,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=768,
                temperature=0.5,
                expect_json=True,
                timeout=20,
            )
            parsed = _extract_json_object(content)
            # 尊重显式意图关键词，不让云端幻觉覆盖明确用户约束
            ratio = parsed.get("aspect_ratio")
            if ratio not in ("9:16", "16:9", "3:4", "4:3") or any(
                k in user_intent for k in ("16:9", "3:4", "4:3", "9:16", "横屏", "竖屏")
            ):
                ratio = analysis.suggested_aspect_ratio
            virtual_flag = analysis.suggested_virtual
            if isinstance(parsed.get("virtual_module_enabled"), bool) and not any(
                k in user_intent for k in ("纯实拍", "不要虚拟", "不用虚拟", "虚拟")
            ):
                virtual_flag = bool(parsed["virtual_module_enabled"])
            mode = parsed.get("creative_mode")
            if mode not in ("story_narrative", "stage_atmosphere"):
                mode = analysis.suggested_mode

            proposal = DirectorProposal(
                title=str(parsed.get("title") or fallback.title),
                creative_mode=mode,
                visual_style_zh=str(parsed.get("visual_style_zh") or fallback.visual_style_zh),
                aspect_ratio=ratio,
                virtual_module_enabled=virtual_flag,
                summary_zh=str(parsed.get("summary_zh") or fallback.summary_zh),
                mood_arc=[str(x) for x in (parsed.get("mood_arc") or fallback.mood_arc)][:6],
                recommended_shot_count=max(1, int(parsed.get("recommended_shot_count") or fallback.recommended_shot_count)),
                rationale_zh=str(parsed.get("rationale_zh") or fallback.rationale_zh),
            )
            if ledger is not None:
                ledger.record(
                    AgentEvent(
                        run_id=run_id,
                        step_id="plan_proposal",
                        checkpoint=AgentCheckpoint.PROPOSAL.value,
                        status="succeeded",
                        backend=f"{target.provider}/{safe_model}",
                        model=safe_model,
                        estimated_tokens=_estimate_tokens(user_prompt + content),
                        estimated_cost_usd=0.0,
                        message="云端免费白名单模型生成《导演提案》成功",
                    )
                )
            return proposal, f"{target.provider}/{safe_model}"
        except FreeModelPolicyError:
            raise
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError) as exc:
            last_err = str(exc)[:120]
            continue

    if ledger is not None:
        ledger.record(
            AgentEvent(
                run_id=run_id,
                step_id="plan_proposal",
                checkpoint=AgentCheckpoint.PROPOSAL.value,
                status="degraded",
                backend="offline-director-planner",
                message=f"云端提案调用失败或网络受限，已平稳降级为本地策划规则 ({last_err or 'offline'})",
            )
        )
    return fallback, "offline-director-planner"


def _extract_target_shot_ids(message: str, project: Project) -> list[str]:
    valid_ids = {s.id for s in project.shots}
    chosen: list[str] = []
    for m in re.finditer(r"\b(shot_\d+)\b", message, flags=re.IGNORECASE):
        sid = m.group(1).lower()
        if sid in valid_ids and sid not in chosen:
            chosen.append(sid)
    for m in re.finditer(r"第\s*(\d+)\s*[镜幕卡]", message):
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(project.shots):
            sid = project.shots[idx].id
            if sid not in chosen:
                chosen.append(sid)
    return chosen


def _detect_orchestration_enums(
    message: str,
) -> tuple[FramePosition | None, CameraMotion | None, ShotTransitionType | None]:
    slot: FramePosition | None = None
    motion: CameraMotion | None = None
    trans: ShotTransitionType | None = None

    slot_rules: tuple[tuple[tuple[str, ...], FramePosition], ...] = (
        (("center_focus", "居中放大", "居中特写"), FramePosition.CENTER_FOCUS),
        (("stage_center", "无框大特写", "无框居中"), FramePosition.STAGE_CENTER),
        (("bottom_right", "右下"), FramePosition.BOTTOM_RIGHT),
        (("bottom_left", "左下"), FramePosition.BOTTOM_LEFT),
        (("bottom_center", "下方居中"), FramePosition.BOTTOM_CENTER),
        (("hidden", "隐藏相框", "纯故事空镜"), FramePosition.HIDDEN),
    )
    for kws, val in slot_rules:
        if any(k in message for k in kws):
            slot = val
            break

    motion_rules: tuple[tuple[tuple[str, ...], CameraMotion], ...] = (
        (("zoom_out", "拉远"), CameraMotion.ZOOM_OUT),
        (("zoom_in", "推进", "拉近"), CameraMotion.ZOOM_IN),
        (("pan_left", "左移", "向左"), CameraMotion.PAN_LEFT),
        (("pan_right", "右移", "向右"), CameraMotion.PAN_RIGHT),
        (("pan_up", "上摇", "向上"), CameraMotion.PAN_UP),
        (("static", "静止", "固定镜头"), CameraMotion.STATIC),
    )
    for kws, val in motion_rules:
        if any(k in message for k in kws):
            motion = val
            break

    trans_rules: tuple[tuple[tuple[str, ...], ShotTransitionType], ...] = (
        (("硬切", "cut"), ShotTransitionType.CUT),
        (("溶解", "淡入淡出", "crossfade"), ShotTransitionType.CROSSFADE),
        (("入框", "缩放位移", "continuous_zoom_slide"), ShotTransitionType.CONTINUOUS_ZOOM_SLIDE),
    )
    for kws, val in trans_rules:
        if any(k in message.lower() for k in kws):
            trans = val
            break

    return slot, motion, trans


def parse_localized_edit_intent(
    message: str,
    project: Project,
    checkpoint: AgentCheckpoint,
    *,
    offline: bool = False,
    ledger: EventLedger | None = None,
    run_id: str = "",
) -> LocalizedEditPlan:
    """将创作者自然语言改片指令解析为精准的局部补丁或编排修改计划。"""
    text = message.strip()
    slot, motion, trans = _detect_orchestration_enums(text)
    target_ids = _extract_target_shot_ids(text, project)

    # 1. 检测全局画幅/虚实模式/舞美切换（提案或全流程均可改）
    aspect: AspectRatioLiteral | None = None
    if "16:9" in text or "16：9" in text or "横屏" in text:
        aspect = "16:9"
    elif "3:4" in text or "3：4" in text:
        aspect = "3:4"
    elif "4:3" in text or "4：3" in text:
        aspect = "4:3"
    elif "9:16" in text or "9：16" in text or "竖屏" in text:
        aspect = "9:16"

    virtual_flag: bool | None = None
    if any(k in text for k in ("纯实拍", "不要虚拟", "不用虚拟", "关闭虚拟")):
        virtual_flag = False
    elif any(k in text for k in ("启用虚拟", "开启虚拟", "用虚拟人", "猪猪侠")):
        virtual_flag = True

    creative_mode: Literal["story_narrative", "stage_atmosphere"] | None = None
    if any(k in text for k in ("舞美", "演唱会", "舞台灯光")):
        creative_mode = "stage_atmosphere"
    elif any(k in text for k in ("绘本", "故事风", "水彩故事")):
        creative_mode = "story_narrative"

    # 2. 检测局部编排调整（全片/副歌段落/指定镜头）
    orch_patches: list[LocalizedOrchestrationPatch] = []
    if (slot or motion or trans) and project.shots:
        if any(k in text for k in ("副歌", "高潮")):
            chorus_ids = [
                s.id
                for idx, s in enumerate(project.shots)
                if s.frame_position == FramePosition.CENTER_FOCUS or idx >= max(1, len(project.shots) // 2)
            ]
            orch_patches.append(
                LocalizedOrchestrationPatch(
                    scope="chorus",
                    shot_ids=chorus_ids or [project.shots[-1].id],
                    frame_position=slot,
                    camera_motion=motion,
                    transition=trans,
                )
            )
        elif target_ids:
            orch_patches.append(
                LocalizedOrchestrationPatch(
                    scope="shot",
                    shot_ids=target_ids,
                    frame_position=slot,
                    camera_motion=motion,
                    transition=trans,
                )
            )
        else:
            orch_patches.append(
                LocalizedOrchestrationPatch(
                    scope="all",
                    shot_ids=[s.id for s in project.shots],
                    frame_position=slot,
                    camera_motion=motion,
                    transition=trans,
                )
            )

    # 3. 检测单镜/多镜画面描述修改并局部重抽
    shot_patches: list[LocalizedShotPatch] = []
    reroll_req = any(k in text for k in ("重抽", "重画", "重绘", "重新生成", "换一张", "改成", "改为", "换成"))
    desc_match = re.search(r"(?:改成|改为|换成|描述为|画成)[：:\s]*(.+)$", text)
    if target_ids and not (slot or motion or trans):
        new_desc = desc_match.group(1).strip("。；， ") if desc_match else None
        if new_desc:
            new_desc = re.sub(r"(?:并|并且|然后)?(?:重抽|重画|重绘|重新生成)$", "", new_desc).strip("。；， ")
        for sid in target_ids:
            shot_patches.append(
                LocalizedShotPatch(
                    shot_id=sid,
                    scene_description_zh=new_desc or None,
                    reroll=bool(reroll_req),
                )
            )

    if shot_patches:
        return LocalizedEditPlan(
            intent_type="localized_shot_edit",
            reply_zh=f"已识别局部改镜需求，准备更新分镜 {', '.join(p.shot_id for p in shot_patches)}。",
            aspect_ratio=aspect,
            virtual_module_enabled=virtual_flag,
            creative_mode=creative_mode,
            shot_patches=shot_patches,
            orchestration_patches=orch_patches,
        )

    if orch_patches:
        return LocalizedEditPlan(
            intent_type="orchestration_edit",
            reply_zh="已将你的自然语言运镜/相框/转场要求转为全片分镜编排覆写。",
            aspect_ratio=aspect,
            virtual_module_enabled=virtual_flag,
            creative_mode=creative_mode,
            orchestration_patches=orch_patches,
        )

    if aspect is not None or virtual_flag is not None or creative_mode is not None or checkpoint == AgentCheckpoint.PROPOSAL:
        return LocalizedEditPlan(
            intent_type="proposal_tune",
            reply_zh="已按你的要求更新导演提案与工程配置。",
            aspect_ratio=aspect,
            virtual_module_enabled=virtual_flag,
            creative_mode=creative_mode,
            story_concept=(text if checkpoint == AgentCheckpoint.PROPOSAL and not (aspect or virtual_flag) else None),
        )

    # 4. 其他自由对话：经免费白名单模型温和回复或离线提示
    if not offline:
        load_dotenv(override=False)
        for target in resolve_director_targets():
            safe_model = validate_model_access(target.provider, target.model, modality="text")
            try:
                reply = _post_chat_completion(
                    target,
                    system_prompt="你是翻唱 MV 导演助手。请用 1~2 句简洁中文回复创作者并提示可直接确认进入下一步或指定第几镜修改。",
                    user_prompt=f"当前阶段：{checkpoint.value}，用户消息：{text}",
                    max_tokens=200,
                    temperature=0.5,
                    expect_json=False,
                    timeout=15,
                )
                if ledger is not None:
                    ledger.record(
                        AgentEvent(
                            run_id=run_id,
                            step_id="chat_reply",
                            checkpoint=checkpoint.value,
                            status="succeeded",
                            backend=f"{target.provider}/{safe_model}",
                            model=safe_model,
                            estimated_tokens=_estimate_tokens(text + reply),
                            estimated_cost_usd=0.0,
                            message="对话助手回复完成",
                        )
                    )
                if reply:
                    return LocalizedEditPlan(intent_type="general_reply", reply_zh=reply)
            except FreeModelPolicyError:
                raise
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
                continue

    return LocalizedEditPlan(
        intent_type="general_reply",
        reply_zh="收到！你可以点击「确认进入下一步」推进流程，或直接说“把第2镜改成夕阳海边并重绘”、“副歌统一居中特写推进”等指令进行局部改片。",
    )
