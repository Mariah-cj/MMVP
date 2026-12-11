"""Agent 自主导演编排全链路、断点续跑、物理量 Critic 与局部改片回归测试。"""

from __future__ import annotations

import hashlib
import urllib.error
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from singsing.agent import (
    AgentCheckpoint,
    AgentOrchestrator,
    EventLedger,
    evaluate_final_render,
    evaluate_visuals,
)
from singsing.cli import app as cli_app
from singsing.schemas import CameraMotion, FramePosition, LyricLine, Project, Shot, ShotTransitionType
from singsing.studio import create_app


def _write_silence_wav(path: Path, duration: float = 8.0, sr: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(duration * sr)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00\x00\x00" * n_frames)


def _make_agent_project(tmp_path: Path, *, with_shots: bool = False) -> Path:
    proj_dir = tmp_path / "agent_proj"
    (proj_dir / "assets" / "audio").mkdir(parents=True, exist_ok=True)
    wav_p = proj_dir / "assets" / "audio" / "master.wav"
    _write_silence_wav(wav_p, duration=8.0)

    shots = []
    if with_shots:
        shots_dir = proj_dir / "assets" / "shots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        for idx, (st, ed, lyr, locked) in enumerate(
            [
                (0.0, 2.5, "", False),
                (2.5, 5.0, "我带着行李", True),
                (5.0, 8.0, "在星河边重逢", False),
            ],
            start=1,
        ):
            img_p = shots_dir / f"shot_0{idx}.png"
            Image.new("RGB", (256, 448), (235 - idx * 10, 220, 200)).save(img_p)
            shots.append(
                Shot(
                    id=f"shot_0{idx}",
                    start=st,
                    end=ed,
                    lyric_text=lyr,
                    scene_description_zh=f"初始第{idx}镜画面",
                    prompt_en="initial scene",
                    frame_position=FramePosition.STAGE_CENTER if idx == 1 else FramePosition.BOTTOM_LEFT,
                    camera_motion=CameraMotion.ZOOM_IN,
                    image_path=f"assets/shots/shot_0{idx}.png",
                    locked=locked,
                )
            )

    proj = Project(
        title="回忆测试曲",
        story_concept="温暖治愈童年回忆",
        lyrics_raw_text="清晨微风吹过山坡\n温暖灯光在窗边亮起",
        duration=8.0,
        audio_path="assets/audio/master.wav",
        virtual_module_enabled=False,
        shots=shots,
    )
    proj.save(proj_dir / "project.json")
    return proj_dir


def test_agent_autonomous_offline_bad_key_resilience_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_dir = _make_agent_project(tmp_path)

    # 模拟断网 + 错误密钥 + 无本地 GPU 后端
    monkeypatch.setenv("ZHIPU_API_KEY", "INVALID_KEY_MUST_NOT_LEAK")
    monkeypatch.setenv("SINGSING_COMFYUI_URL", "http://127.0.0.1:19999")
    monkeypatch.setattr("singsing.engines.story._resolve_local_gpu_python", lambda: None)

    def _boom_urlopen(*args: object, **kwargs: object) -> object:
        raise urllib.error.URLError("network disabled in test")

    monkeypatch.setattr("urllib.request.urlopen", _boom_urlopen)

    orch = AgentOrchestrator(proj_dir)
    summary = orch.run_autonomous(
        user_intent="做一版温柔治愈故事风格",
        resume=False,
        offline=False,
        export_jianying=True,
    )
    assert summary.success is True
    assert summary.output_video == "output/preview.mp4"
    assert (proj_dir / "output" / "preview.mp4").exists()
    assert (proj_dir / "output" / "jianying_draft" / "draft_content.json").exists()
    assert len(summary.degraded_steps) >= 2

    ledger_path = proj_dir / "agent_events.jsonl"
    assert ledger_path.exists()
    ledger_raw = ledger_path.read_text(encoding="utf-8")
    assert "INVALID_KEY_MUST_NOT_LEAK" not in ledger_raw
    assert str(tmp_path) not in ledger_raw

    # 断点续跑应跳过全部已完成步骤
    summary_resume = orch.run_autonomous(resume=True, offline=True, export_jianying=True)
    assert set(summary_resume.skipped_steps) >= {
        "analyze",
        "prepare_media",
        "align_and_split",
        "direct_storyboard",
        "generate_visuals",
        "render_final",
        "export_jianying",
    }
    assert summary_resume.executed_steps == []


def test_agent_critic_alignment_retries_and_vision_hook(tmp_path: Path) -> None:
    proj_dir = _make_agent_project(tmp_path, with_shots=True)

    calls: list[int] = []

    def _low_ratio_align(lines: list[str], audio_path: str, *, attempt: int, separate_vocals: bool) -> tuple[list[LyricLine], float]:
        calls.append(attempt)
        return [LyricLine(index=0, start=0.0, end=4.0, text=lines[0])], 0.62

    # 清除原有 shots 触发 align_and_split 重试逻辑
    p = Project.load(proj_dir / "project.json")
    p.shots = []
    p.lyrics = []
    p.save(proj_dir / "project.json")

    seen_hooks: list[str] = []

    class _StubVisionHook:
        def inspect_shots(self, p_dir: Path, project: Project) -> list[str]:
            seen_hooks.append(f"checked_{len(project.shots)}")
            return []

    orch = AgentOrchestrator(proj_dir, vision_hook=_StubVisionHook())
    summary = orch.run_autonomous(resume=False, offline=True, export_jianying=False, max_retries=2, align_fn=_low_ratio_align)
    assert calls == [0, 1, 2]  # 初始 + 2 次重试后降级
    assert any(d["step"] == "align_and_split" for d in summary.degraded_steps)
    assert seen_hooks and seen_hooks[0].startswith("checked_")

    fin_rep = evaluate_final_render(proj_dir, Project.load(proj_dir / "project.json"), proj_dir / "output" / "preview.mp4")
    assert fin_rep.passed is True
    assert fin_rep.metrics["av_drift_sec"] <= 0.05

    vis_rep = evaluate_visuals(proj_dir, Project.load(proj_dir / "project.json"), vision_hook=_StubVisionHook())
    assert vis_rep.passed is True


def test_agent_localized_edits_respect_lock_and_orchestration(tmp_path: Path) -> None:
    proj_dir = _make_agent_project(tmp_path, with_shots=True)
    h1_before = hashlib.sha256((proj_dir / "assets" / "shots" / "shot_01.png").read_bytes()).hexdigest()
    h2_before = hashlib.sha256((proj_dir / "assets" / "shots" / "shot_02.png").read_bytes()).hexdigest()

    orch = AgentOrchestrator(proj_dir)
    # 置为 storyboard 阶段以测试局部改片
    sess = orch._load_session()
    sess.checkpoint = AgentCheckpoint.STORYBOARD
    orch._save_session(sess)

    # 1. 同时点名已锁定的第2镜与未锁定的第3镜：仅重绘第3镜，第1镜和已锁第2镜不动
    orch.handle_chat("把第2镜和第3镜改成金色夕阳海岸并重绘", offline=True)
    proj_after = Project.load(proj_dir / "project.json")
    assert proj_after.shots[1].scene_description_zh == "初始第2镜画面"  # 锁定保护
    assert proj_after.shots[2].scene_description_zh == "金色夕阳海岸"
    assert hashlib.sha256((proj_dir / "assets" / "shots" / "shot_01.png").read_bytes()).hexdigest() == h1_before
    assert hashlib.sha256((proj_dir / "assets" / "shots" / "shot_02.png").read_bytes()).hexdigest() == h2_before

    # 2. 自然语言修改副歌编排（居中特写 + 推进 + 硬切）
    orch.handle_chat("副歌统一居中特写推进并硬切", offline=True)
    proj_orch = Project.load(proj_dir / "project.json")
    assert proj_orch.orchestration.strategy == "manual_override"
    assert proj_orch.shots[2].frame_position == FramePosition.CENTER_FOCUS
    assert proj_orch.shots[2].camera_motion == CameraMotion.ZOOM_IN
    assert proj_orch.shots[2].transition == ShotTransitionType.CUT


def test_studio_agent_four_checkpoints_and_cli_command(tmp_path: Path) -> None:
    proj_dir = _make_agent_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    html = client.get("/").text
    assert "chatMessages" in html
    assert "proStudioDrawer" in html
    assert "confirmAgentStep" in html

    # idle -> proposal
    r_chat = client.post("/api/agent/chat", json={"message": "改成16:9横屏温柔记忆MV", "offline": True})
    assert r_chat.status_code == 200
    assert r_chat.json()["session"]["checkpoint"] == "proposal"
    assert r_chat.json()["project"]["aspect_ratio"] == "16:9"

    # proposal -> storyboard
    r_c1 = client.post("/api/agent/confirm", json={"offline": True})
    assert r_c1.status_code == 200
    assert r_c1.json()["session"]["checkpoint"] == "storyboard"
    assert len(r_c1.json()["project"]["shots"]) >= 2

    # storyboard -> visuals
    r_c2 = client.post("/api/agent/confirm", json={"offline": True})
    assert r_c2.status_code == 200
    st2 = client.get("/api/agent/state").json()
    assert st2["session"]["checkpoint"] == "visuals"

    # visuals -> final
    r_c3 = client.post("/api/agent/confirm", json={"offline": True})
    assert r_c3.status_code == 200
    st3 = client.get("/api/agent/state").json()
    assert st3["session"]["checkpoint"] == "final"
    assert st3["pipeline_gates"]["stage4_export_unlocked"] is True
    assert client.post("/api/actions/export-jianying").status_code == 200

    # AC-10 单步撤销：final -> visuals -> storyboard，精确恢复拍板前工程与待确认态
    before_final = (proj_dir / "project.json").read_bytes()
    r_u1 = client.post("/api/agent/undo")
    assert r_u1.status_code == 200
    assert r_u1.json()["session"]["checkpoint"] == "visuals"
    assert r_u1.json()["session"]["pending_confirmation"] is True
    assert (proj_dir / "project.json").read_bytes() != before_final
    r_u2 = client.post("/api/agent/undo")
    assert r_u2.status_code == 200
    assert r_u2.json()["session"]["checkpoint"] == "storyboard"
    assert r_u2.json()["session"]["pending_confirmation"] is True
    ledger = EventLedger(proj_dir)
    undo_events = [e for e in ledger.read_all() if e.step_id == "undo_checkpoint"]
    assert len(undo_events) == 2 and all(e.status == "succeeded" for e in undo_events)
    sess_before = (proj_dir / "agent_session.json").read_bytes()
    assert client.post("/api/agent/undo").status_code == 400
    assert (proj_dir / "agent_session.json").read_bytes() == sess_before

    # CLI `singsing agent run` 离线直通验证
    runner = CliRunner()
    cli_proj = _make_agent_project(tmp_path / "cli_sub")
    res = runner.invoke(cli_app, ["agent", "run", str(cli_proj), "--offline", "--no-jianying"])
    assert res.exit_code == 0, res.stdout
    assert (cli_proj / "output" / "preview.mp4").exists()


def test_agent_ac8_proposal_grounds_on_lyrics_and_critic_detects_duplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-8: 导演提案上下文 100% 包含完整歌词正文；分镜去重与 Critic 拦截雷同描述。"""
    import json

    from singsing.agent.analyzer import analyze_project_materials
    from singsing.agent.critic import evaluate_storyboard
    from singsing.agent.planner import generate_director_proposal
    from singsing.director.storyboard import direct_project_storyboard
    from singsing.llm_policy import LLMRouteTarget
    from singsing.schemas import LyricLine, Project, Shot

    proj_dir = _make_agent_project(tmp_path / "lyrics_bind")
    proj = Project.load(proj_dir / "project.json")
    proj.lyrics = [
        LyricLine(index=0, start=0.0, end=2.0, text="在路上我遇到了一位故去多年的人"),
        LyricLine(index=1, start=2.0, end=4.0, text="她是如此年轻 扎着过肩马尾"),
        LyricLine(index=2, start=4.0, end=6.0, text="在星空另一端 思念从未停止"),
    ]
    proj.save(proj_dir / "project.json")

    captured_prompts: list[str] = []

    def _fake_post(_target, *, system_prompt: str, user_prompt: str, **_kwargs) -> str:
        captured_prompts.append(user_prompt)
        return json.dumps(
            {
                "title": "星空另一端的重逢",
                "creative_mode": "story_narrative",
                "visual_style_zh": "治愈水彩手绘",
                "aspect_ratio": "9:16",
                "virtual_module_enabled": True,
                "summary_zh": "路上遇见扎着过肩马尾的故人，在星空另一端延续思念。",
                "mood_arc": ["路上偶遇故人", "过肩马尾微笑", "星空思念永恒"],
                "recommended_shot_count": 3,
                "rationale_zh": "紧扣全部歌词",
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(
        "singsing.agent.planner.resolve_director_targets",
        lambda: [LLMRouteTarget(provider="zhipu", model="glm-4.7-flash", api_key="test-key", base_url="https://mock")],
    )
    monkeypatch.setattr("singsing.agent.planner._post_chat_completion", _fake_post)

    analysis = analyze_project_materials(proj_dir, proj, "根据歌词生成动画")
    proposal, _ = generate_director_proposal(analysis, proj, "根据歌词生成动画", offline=False)
    assert captured_prompts, "应向云端模型提交提案提示词"
    for line in proj.lyrics:
        assert line.text in captured_prompts[0]
    assert "过肩马尾" in proposal.summary_zh

    # 验证 Critic 精准检出完全雷同的分镜描述
    proj.shots = [
        Shot(id="shot_01", start=0.0, end=2.0, lyric_text=proj.lyrics[0].text, scene_description_zh="完全相同的画面描述"),
        Shot(id="shot_02", start=2.0, end=4.0, lyric_text=proj.lyrics[1].text, scene_description_zh="完全相同的画面描述"),
        Shot(id="shot_03", start=4.0, end=6.0, lyric_text=proj.lyrics[2].text, scene_description_zh="星空下的守候"),
    ]
    rep = evaluate_storyboard(proj)
    assert rep.passed is False
    assert "shot_02" in rep.metrics["duplicate_shot_ids"]

    # 验证导演层防雷同拦截：即使模型返回重复文案也会自动差异化
    proj.save(proj_dir / "project.json")
    monkeypatch.setattr(
        "singsing.director.storyboard.resolve_director_targets",
        lambda **_kw: [LLMRouteTarget(provider="zhipu", model="glm-4-flash-250414", api_key="test-key", base_url="https://mock")],
    )
    monkeypatch.setattr(
        "singsing.director.storyboard._call_director_target",
        lambda _p, _t: {
            "story_concept": "重逢回忆",
            "shots": [
                {"id": "shot_01", "scene_description_zh": "小猪在星空下仰望", "prompt_en": "starry sky"},
                {"id": "shot_02", "scene_description_zh": "小猪在星空下仰望", "prompt_en": "starry sky"},
                {"id": "shot_03", "scene_description_zh": "小猪在星空下仰望", "prompt_en": "starry sky"},
            ],
        },
    )
    direct_project_storyboard(proj_dir, offline=False)
    proj_after = Project.load(proj_dir / "project.json")
    assert evaluate_storyboard(proj_after).passed is True


def test_agent_ac9_virtual_avatar_auto_drive_and_portrait_crop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-9: 宽幅全身角色自动裁切为 1:1 头像；开启虚拟模式推进成片时自动驱动选定角色。"""
    from PIL import Image, ImageDraw
    from singsing.engines.liveportrait import DriveAvatarResult, prepare_avatar_portrait_square
    from singsing.schemas import Project

    # 1. 构造 16:9 宽幅全身卡通角色图（纯白底 + 居中竖长角色），断言自动裁切为 1:1 头像
    wide_avatar = tmp_path / "wide_char.png"
    im = Image.new("RGB", (1280, 720), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.ellipse((540, 80, 740, 620), fill=(220, 70, 60))
    im.save(wide_avatar)

    cropped_p = prepare_avatar_portrait_square(wide_avatar, tmp_path / "cropped.png", target_size=512)
    assert cropped_p != wide_avatar
    with Image.open(cropped_p) as cim:
        assert cim.size == (512, 512)

    # 2. 验证 AgentOrchestrator.ensure_virtual_avatar_driven 按 selected_avatar_path 自动调用 drive_avatar
    proj_dir = _make_agent_project(tmp_path / "avatar_drv")
    proj = Project.load(proj_dir / "project.json")
    src_vid = proj_dir / "assets" / "media" / "singer_1x1.mp4"
    src_vid.parent.mkdir(parents=True, exist_ok=True)
    src_vid.write_bytes(b"fake-video")
    proj.singer.source_video = "assets/media/singer_1x1.mp4"
    proj.virtual_module_enabled = True
    proj.selected_avatar_path = "assets/media/custom_char.png"
    custom_char = proj_dir / "assets" / "media" / "custom_char.png"
    im.save(custom_char)
    proj.save(proj_dir / "project.json")

    called_avatars: list[str] = []

    def _fake_drive_avatar(avatar_image, driving_video, out_video, **_kwargs):
        called_avatars.append(Path(avatar_image).name)
        out_p = Path(out_video)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(b"driven-mp4")
        return DriveAvatarResult(
            video_path=out_p,
            side_by_side_path=None,
            frame_count=90,
            missed_frames=0,
            fps=30.0,
            elapsed_sec=1.2,
        )

    monkeypatch.setattr("singsing.agent.orchestrator.drive_avatar", _fake_drive_avatar)
    orch = AgentOrchestrator(proj_dir)
    ok, warn = orch.ensure_virtual_avatar_driven(proj, run_id="r1", checkpoint="final", offline=False)
    assert ok is True and warn is None
    assert called_avatars == ["custom_char.png"]
    assert Project.load(proj_dir / "project.json").singer.driven_video == "assets/media/avatar_1x1.mp4"

    # 再次调用参数未变时命中指纹缓存，不重复驱动
    ok2, warn2 = orch.ensure_virtual_avatar_driven(
        Project.load(proj_dir / "project.json"), run_id="r2", checkpoint="final", offline=False
    )
    assert ok2 is True and warn2 is None
    assert len(called_avatars) == 1

