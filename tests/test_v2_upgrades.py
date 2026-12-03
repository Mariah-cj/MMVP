"""Singsing 六模块升级与 SDD 验收标准回归测试。"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from singsing.audio.align import parse_lyrics_input
from singsing.config import get_canvas_preset
from singsing.director import direct_project_storyboard
from singsing.engines import (
    AvatarDrivePreset,
    LivePortraitOptions,
    ShotLockedError,
    generate_i2v_clips,
    generate_story_images,
    get_default_avatar_path,
)
from singsing.export import export_jianying_draft
from singsing.llm_policy import FreeModelPolicyError, validate_model_access
from singsing.render.assets import generate_polaroid_layer_assets
from singsing.render.compositor import compute_stage_transition_geometry
from singsing.render.subtitles import build_ass_subtitles
from singsing.schemas import FramePosition, LyricLine, Project, Shot, SingerConfig, StyleConfig, VisualMode
from singsing.studio import create_app


def _make_real_media_project(tmp_path: Path, duration: float = 2.0) -> Path:
    proj_dir = tmp_path / "real_proj"
    (proj_dir / "assets" / "media").mkdir(parents=True)
    (proj_dir / "assets" / "shots").mkdir(parents=True)

    singer_mp4 = proj_dir / "assets" / "media" / "singer.mp4"
    audio_wav = proj_dir / "assets" / "media" / "audio.wav"

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=#E6C8A0:s=512x512:r=30:d={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(singer_mp4),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r=44100:cl=stereo:d={duration}",
            str(audio_wav),
        ],
        check=True,
    )

    from PIL import Image

    for idx in (1, 2, 3):
        Image.new("RGB", (768, 1344), (245, 240, 221)).save(proj_dir / "assets" / "shots" / f"shot_0{idx}.png")

    proj = Project(
        title="我记得",
        artist="测试",
        aspect_ratio="9:16",
        fps=30,
        duration=duration,
        audio_path="assets/media/audio.wav",
        singer=SingerConfig(source_video="assets/media/singer.mp4"),
        lyrics=[LyricLine(index=0, start=0.2, end=1.8, text="我带着比身体重的行李")],
        shots=[
            Shot(
                id="shot_01",
                start=0.0,
                end=0.8,
                lyric_text="",
                frame_position=FramePosition.STAGE_CENTER,
                image_path="assets/shots/shot_01.png",
            ),
            Shot(
                id="shot_02",
                start=0.8,
                end=1.4,
                lyric_text="我带着比身体重的行李",
                frame_position=FramePosition.BOTTOM_LEFT,
                image_path="assets/shots/shot_02.png",
                locked=True,
            ),
            Shot(
                id="shot_03",
                start=1.4,
                end=duration,
                lyric_text="游入尼罗河底",
                frame_position=FramePosition.BOTTOM_RIGHT,
                image_path="assets/shots/shot_03.png",
                visual_mode=VisualMode.I2V_CLIP,
            ),
        ],
    )
    proj.save(proj_dir / "project.json")
    return proj_dir


def test_parse_srt_and_vtt_lyrics_import(tmp_path: Path) -> None:
    srt = tmp_path / "song.srt"
    srt.write_text(
        "1\n00:00:01,200 --> 00:00:04,500\n<i>我带着</i>比身体重的行李\n\n"
        "2\n00:00:04,300 --> 00:00:08,100\n游入尼罗河底\n",
        encoding="utf-8",
    )
    lines_srt, timed_srt = parse_lyrics_input(lyrics_path=srt, total_duration=10.0)
    assert lines_srt == ["我带着比身体重的行李", "游入尼罗河底"]
    assert timed_srt is not None
    assert len(timed_srt) == 2
    assert timed_srt[0].end <= timed_srt[1].start

    vtt = tmp_path / "song.vtt"
    vtt.write_text(
        "WEBVTT\n\n00:01.000 --> 00:05.000\n时空是个圆圈\n\n00:05.500 --> 00:12.000\n在星河另一端\n",
        encoding="utf-8",
    )
    lines_vtt, timed_vtt = parse_lyrics_input(lyrics_path=vtt, total_duration=9.0)
    assert lines_vtt == ["时空是个圆圈", "在星河另一端"]
    assert timed_vtt is not None
    assert timed_vtt[-1].end == 9.0


def test_liveportrait_motion_controls_and_default_avatar() -> None:
    avatar = get_default_avatar_path()
    assert avatar.exists()
    assert avatar.name == "ggbond_classic_early.png"

    o_low = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD).apply_motion_controls(
        lip_amplitude=0.5, head_motion_amplitude=0.0
    )
    o_mid = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD).apply_motion_controls(
        lip_amplitude=1.0, head_motion_amplitude=1.0
    )
    o_high = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD).apply_motion_controls(
        lip_amplitude=1.5, head_motion_amplitude=1.8
    )
    assert o_low.lip_boost < o_mid.lip_boost < o_high.lip_boost
    assert o_low.inner_pose_scale == 0.0
    assert o_low.rig_roll_scale == 0.0
    assert o_low.enable_coupled_rig is False
    assert o_high.ear_bounce_scale > o_mid.ear_bounce_scale


def test_llm_policy_three_modalities_video_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SINGSING_STRICT_FREE_MODELS", "true")
    assert validate_model_access("zhipu", "CogVideoX-Flash", modality="video") == "cogvideox-flash"
    for blocked in ("cogvideox-3", "cogvideox-2", "cogvideox"):
        with pytest.raises(FreeModelPolicyError):
            validate_model_access("zhipu", blocked, modality="video")
    with pytest.raises(FreeModelPolicyError):
        validate_model_access("dashscope", "wan2.1-i2v-turbo", modality="video")


def test_director_character_card_injection_and_blank_skip(tmp_path: Path) -> None:
    proj_dir = _make_real_media_project(tmp_path)

    res = direct_project_storyboard(
        proj_dir,
        concept="关于母亲的童年回忆",
        character_card="穿碎花裙的温柔母亲",
        offline=True,
    )
    assert res.updated_shots == 2  # shot_02 locked -> skipped
    assert res.skipped_locked == 1

    updated = Project.load(proj_dir / "project.json")
    # 空白开场 stage_center 不注入人物服装以免画出杂物
    assert "pale floral sundress" not in updated.shots[0].prompt_en
    # 解锁的非空白镜头必须自动由中文角色卡派生英文锚点并注入
    assert "pale floral sundress" in updated.shots[2].prompt_en


def test_story_hard_lock_protection_and_i2v_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj_dir = _make_real_media_project(tmp_path)
    locked_file = proj_dir / "assets" / "shots" / "shot_02.png"
    hash_before = hashlib.sha256(locked_file.read_bytes()).hexdigest()

    # 1. 定向重抽已锁定镜头 -> ShotLockedError (ERR_SHOT_LOCKED)
    with pytest.raises(ShotLockedError):
        generate_story_images(proj_dir, backend="local", shot_ids=["shot_02"], force=True)
    assert hashlib.sha256(locked_file.read_bytes()).hexdigest() == hash_before

    # 2. 按需动态短片仅处理 i2v_clip 且无 Key / 网络失败时平滑回退静态不报错
    monkeypatch.setenv("ZHIPU_API_KEY", "")
    res_i2v = generate_i2v_clips(proj_dir)
    assert "shot_03" in res_i2v.fallback_static
    assert "shot_01" in res_i2v.skipped
    assert "shot_02" in res_i2v.skipped

    # 模拟云端异常：有 Key 但提交失败，同样安全回退静态图并保留 image_path
    monkeypatch.setenv("ZHIPU_API_KEY", "dummy_key")
    import singsing.engines.i2v as i2v_mod

    monkeypatch.setattr(i2v_mod, "_submit_and_poll_zhipu_video", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("mock timeout")))
    res_err = generate_i2v_clips(proj_dir, force=True)
    assert "shot_03" in res_err.fallback_static
    reloaded = Project.load(proj_dir / "project.json")
    assert reloaded.shots[2].video_path is None
    assert reloaded.shots[2].image_path == "assets/shots/shot_03.png"

    with pytest.raises(FreeModelPolicyError):
        generate_i2v_clips(proj_dir, video_model="cogvideox-3")


def test_stage_transition_geometry_and_subtitle_contrast(tmp_path: Path) -> None:
    preset = get_canvas_preset("9:16")
    layer_spec = generate_polaroid_layer_assets(preset, "♪ 我记得", tmp_path / "cache", blank_placeholder=False)
    style = StyleConfig()
    s0 = compute_stage_transition_geometry(0.0, 4.25, preset, FramePosition.BOTTOM_LEFT, layer_spec, style)
    s_mid = compute_stage_transition_geometry(0.5, 4.62, preset, FramePosition.BOTTOM_LEFT, layer_spec, style)
    s1 = compute_stage_transition_geometry(1.0, 5.0, preset, FramePosition.BOTTOM_LEFT, layer_spec, style)
    assert s0.side_px > s_mid.side_px > s1.side_px
    assert s0.feather_px > s_mid.feather_px > s1.feather_px == 0.0
    assert s0.card_alpha == 0.0 and 0.0 < s_mid.card_alpha < 1.0 and s1.card_alpha == 1.0

    ass_path = build_ass_subtitles([LyricLine(index=0, start=1.0, end=4.0, text="测试歌词")], preset, style, tmp_path / "t.ass")
    ass_text = ass_path.read_text(encoding="utf-8-sig")
    assert r"\fad(480,230)" in ass_text
    assert ",1,2.2,2.2,2," in ass_text


def test_export_jianying_composite_alpha_mov(tmp_path: Path) -> None:
    proj_dir = _make_real_media_project(tmp_path, duration=1.5)
    res = export_jianying_draft(proj_dir)
    assert res.composite_singer_path is not None
    assert res.composite_singer_path.exists()

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=pix_fmt",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(res.composite_singer_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "rgba" in probe.stdout.strip().lower()

    content = json.loads(res.draft_content_path.read_text(encoding="utf-8"))
    singer_segs = content["tracks"][1]["segments"]
    # shot_01 为 stage_center(rot=0), shot_02 & shot_03 引用合并透明复合轨(rot=0，已烘焙倾斜)
    assert len(singer_segs) == 3
    assert singer_segs[1]["clip"]["rotation"] == 0.0


def test_studio_web_api_lock_concurrency_and_no_secret_leak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZHIPU_API_KEY", "SECRET_ZHIPU_TOKEN_DO_NOT_LEAK")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "SECRET_DASH_TOKEN_DO_NOT_LEAK")
    proj_dir = _make_real_media_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # 1. GET /api/project 绝不泄露密钥原文
    r_get = client.get("/api/project")
    assert r_get.status_code == 200
    assert "SECRET_ZHIPU_TOKEN_DO_NOT_LEAK" not in r_get.text
    assert "SECRET_DASH_TOKEN_DO_NOT_LEAK" not in r_get.text
    assert r_get.json()["policy"]["strict_free_models"] is True

    # 2. PATCH 全局参数与分镜实时写入 project.json
    r_patch = client.patch(
        "/api/project",
        json={"character_card_zh": "小红帽小女孩", "lip_amplitude": 1.35, "head_motion_amplitude": 0.65},
    )
    assert r_patch.status_code == 200
    loaded = Project.load(proj_dir / "project.json")
    assert loaded.character_card_zh == "小红帽小女孩"
    assert loaded.singer.lip_amplitude == 1.35
    assert loaded.singer.head_motion_amplitude == 0.65

    # 3. 已锁定分镜重抽 返回 409 ERR_SHOT_LOCKED
    r_reroll = client.post("/api/shots/shot_02/reroll", json={"backend": "local"})
    assert r_reroll.status_code == 409
    assert r_reroll.json()["error_code"] == "ERR_SHOT_LOCKED"

    # 4. GPU 互斥锁持有时并发重任务返回 409 ERR_TASK_ALREADY_RUNNING
    app.state.gpu_lock.acquire()
    try:
        r_busy = client.post("/api/actions/render")
        assert r_busy.status_code == 409
        assert r_busy.json()["error_code"] == "ERR_TASK_ALREADY_RUNNING"
    finally:
        app.state.gpu_lock.release()

    # 5. 路径穿越访问拦截
    r_sec = client.get("/media/../../pyproject.toml")
    assert r_sec.status_code in (403, 404)
