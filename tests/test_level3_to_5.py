"""Level 3 AI 导演、ComfyUI Workflow 注入与 Level 5 剪映多轨草稿导出单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from singsing.director import direct_project_storyboard
from singsing.director.storyboard import _extract_json_object
from singsing.engines.story import ComfyUIClient, DEFAULT_WORKFLOW_PATH
from singsing.export import export_jianying_draft
from singsing.llm_policy import (
    FreeModelPolicyError,
    resolve_director_targets,
    validate_model_access,
)
from singsing.schemas import FramePosition, LyricLine, Project, Shot, SingerConfig


def _make_sample_project(tmp_path: Path) -> Path:
    proj_dir = tmp_path / "proj"
    (proj_dir / "assets" / "media").mkdir(parents=True)
    (proj_dir / "assets" / "shots").mkdir(parents=True)
    (proj_dir / "assets" / "media" / "audio.wav").write_bytes(b"RIFF0000WAVE")
    (proj_dir / "assets" / "media" / "singer.mp4").write_bytes(b"ftypmp42")
    (proj_dir / "assets" / "shots" / "shot_01.png").write_bytes(b"\x89PNG")
    (proj_dir / "assets" / "shots" / "shot_02.png").write_bytes(b"\x89PNG")

    proj = Project(
        title="我记得",
        artist="测试",
        aspect_ratio="9:16",
        fps=30,
        duration=12.0,
        audio_path="assets/media/audio.wav",
        singer=SingerConfig(source_video="assets/media/singer.mp4"),
        lyrics=[
            LyricLine(index=0, start=0.5, end=5.5, text="我带着比身体重的行李 游入尼罗河底"),
            LyricLine(index=1, start=6.0, end=11.2, text="可你怎记得我"),
        ],
        shots=[
            Shot(
                id="shot_01",
                start=0.0,
                end=6.0,
                lyric_text="我带着比身体重的行李 游入尼罗河底",
                frame_position=FramePosition.BOTTOM_LEFT,
                image_path="assets/shots/shot_01.png",
            ),
            Shot(
                id="shot_02",
                start=6.0,
                end=12.0,
                lyric_text="可你怎记得我",
                frame_position=FramePosition.CENTER_FOCUS,
                image_path="assets/shots/shot_02.png",
                locked=True,
                prompt_en="LOCKED_CUSTOM_PROMPT",
            ),
        ],
    )
    proj.save(proj_dir / "project.json")
    return proj_dir


def test_offline_director_counterbalances_polaroid_and_respects_lock(tmp_path: Path) -> None:
    proj_dir = _make_sample_project(tmp_path)
    res = direct_project_storyboard(proj_dir, offline=True)
    assert res.updated_shots == 1
    assert res.skipped_locked == 1

    updated = Project.load(proj_dir / "project.json")
    # shot_01 在左下放相框，因此导演 Prompt 必须把主体放右下
    assert "lower-right" in updated.shots[0].prompt_en
    assert "watercolor" in updated.shots[0].prompt_en.lower()
    # locked=True 的 shot_02 必须保持原样
    assert updated.shots[1].prompt_en == "LOCKED_CUSTOM_PROMPT"


def test_comfyui_workflow_injection() -> None:
    assert DEFAULT_WORKFLOW_PATH.exists()
    template = json.loads(DEFAULT_WORKFLOW_PATH.read_text(encoding="utf-8"))
    client = ComfyUIClient()
    wf = client.prepare_workflow(
        template,
        prompt_en="test positive prompt",
        negative_prompt="test negative prompt",
        width=768,
        height=1344,
        seed=998877,
    )
    assert wf["6"]["inputs"]["text"] == "test positive prompt"
    assert wf["7"]["inputs"]["text"] == "test negative prompt"
    assert wf["5"]["inputs"]["width"] == 768
    assert wf["5"]["inputs"]["height"] == 1344
    assert wf["3"]["inputs"]["seed"] == 998877


def test_export_jianying_draft_generates_four_tracks(tmp_path: Path) -> None:
    proj_dir = _make_sample_project(tmp_path)
    res = export_jianying_draft(proj_dir, composite_frame=False)
    assert res.draft_content_path.exists()
    assert res.draft_meta_path.exists()
    assert res.video_segments == 2
    assert res.lyric_segments == 2
    assert res.has_singer_track is True

    content = json.loads(res.draft_content_path.read_text(encoding="utf-8"))
    assert content["duration"] == 12_000_000
    assert content["canvas_config"]["width"] == 1080
    assert content["canvas_config"]["height"] == 1920
    # 4 tracks: story video, singer overlay, master audio, lyric text
    track_types = [t["type"] for t in content["tracks"]]
    assert track_types == ["video", "video", "audio", "text"]
    assert content["tracks"][3]["segments"][0]["target_timerange"] == {"start": 500_000, "duration": 5_000_000}


def test_export_jianying_tracks_stage_center_and_multi_slot_positions(tmp_path: Path) -> None:
    proj_dir = _make_sample_project(tmp_path)
    proj = Project.load(proj_dir / "project.json")
    proj.duration = 18.0
    proj.shots = [
        Shot(
            id="shot_01",
            start=0.0,
            end=5.0,
            lyric_text="",
            frame_position=FramePosition.STAGE_CENTER,
            image_path="assets/shots/shot_01.png",
        ),
        Shot(
            id="shot_02",
            start=5.0,
            end=11.0,
            lyric_text="我带着比身体重的行李",
            frame_position=FramePosition.BOTTOM_LEFT,
            image_path="assets/shots/shot_02.png",
        ),
        Shot(
            id="shot_03",
            start=11.0,
            end=14.0,
            lyric_text="",
            frame_position=FramePosition.HIDDEN,
            image_path="assets/shots/shot_01.png",
        ),
        Shot(
            id="shot_04",
            start=14.0,
            end=18.0,
            lyric_text="可你怎记得我",
            frame_position=FramePosition.CENTER_FOCUS,
            image_path="assets/shots/shot_02.png",
        ),
    ]
    proj.save(proj_dir / "project.json")

    res = export_jianying_draft(proj_dir, composite_frame=False)
    content = json.loads(res.draft_content_path.read_text(encoding="utf-8"))
    singer_segs = content["tracks"][1]["segments"]
    # HIDDEN 段被正确跳过，保留 stage_center + bottom_left + center_focus 共 3 段
    assert len(singer_segs) == 3
    assert singer_segs[0]["clip"]["rotation"] == 0.0
    assert singer_segs[0]["clip"]["scale"]["x"] > singer_segs[1]["clip"]["scale"]["x"]
    assert singer_segs[2]["clip"]["scale"]["x"] > singer_segs[1]["clip"]["scale"]["x"]


def test_strict_free_model_policy_allows_and_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SINGSING_STRICT_FREE_MODELS", "true")

    # 智谱永久免费白名单：大小写规范化通过
    assert validate_model_access("zhipu", "GLM-4.7-Flash", modality="text") == "glm-4.7-flash"
    assert validate_model_access("zhipu", "GLM-4-Flash-250414", modality="text") == "glm-4-flash-250414"
    assert validate_model_access("zhipu", "GLM-Z1-Flash", modality="text") == "glm-z1-flash"
    assert validate_model_access("zhipu", "CogView-3-Flash", modality="image") == "cogview-3-flash"

    # 智谱收费版/Plus/FlashX 必须被严格拦截
    for paid in ("glm-4.7-flashx", "glm-5.3-flash", "glm-5.4", "glm-4.7"):
        with pytest.raises(FreeModelPolicyError):
            validate_model_access("zhipu", paid, modality="text")
    for paid_img in ("cogview-4", "glm-image"):
        with pytest.raises(FreeModelPolicyError):
            validate_model_access("zhipu", paid_img, modality="image")

    # 阿里云百炼 QWfree：仅放行当前免费期内低风险白名单，拦截已下架免费额度/高价旗舰/百炼生图
    assert validate_model_access("dashscope", "qwen3.8-flash", modality="text") == "qwen3.8-flash"
    assert validate_model_access("dashscope", "deepseek-r1-distill-llama-70b", modality="text") == "deepseek-r1-distill-llama-70b"
    for blocked_qwen in ("qwen-flash", "qwen-plus", "qwen3.5-flash", "qwen3.7-flash", "qwen4-max", "qwen3.8-max"):
        with pytest.raises(FreeModelPolicyError):
            validate_model_access("dashscope", blocked_qwen, modality="text")
    with pytest.raises(FreeModelPolicyError):
        validate_model_access("dashscope", "qwen-image-3.0", modality="image")
    with pytest.raises(FreeModelPolicyError):
        validate_model_access("openai", "gpt-image-1", modality="image")


def test_director_routing_and_think_tag_json_extraction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SINGSING_STRICT_FREE_MODELS", "true")
    monkeypatch.setenv("ZHIPU_API_KEY", "test.zhipu")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-ws-test")
    monkeypatch.setenv("SINGSING_LLM_PROVIDER", "zhipu")
    monkeypatch.setenv("SINGSING_LLM_MODEL", "glm-4.7-flash")

    targets = resolve_director_targets()
    assert [(t.provider, t.model) for t in targets] == [
        ("zhipu", "glm-4.7-flash"),
        ("zhipu", "glm-4-flash-250414"),
        ("zhipu", "glm-z1-flash"),
    ]

    # 若试图向 direct_project_storyboard 传入收费模型，必须在发起任何请求前报错拦截
    proj_dir = _make_sample_project(tmp_path)
    with pytest.raises(FreeModelPolicyError):
        direct_project_storyboard(proj_dir, model="glm-5.4")

    # GLM-Z1-Flash <think>...</think> 剥离测试
    raw = '<think>先分析第一镜和最后一镜...</think>\n```json\n{"story_concept":"水彩诗意","shots":[{"id":"shot_01"}]}\n```'
    parsed = _extract_json_object(raw)
    assert parsed["story_concept"] == "水彩诗意"
    assert parsed["shots"][0]["id"] == "shot_01"

