"""Studio 第一批全局交互与双模式升级端到端回归测试（CPU 离线全通过）。"""

from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from singsing.director import direct_project_storyboard
from singsing.export import export_jianying_draft
from singsing.render.compositor import resolve_active_singer_video
from singsing.schemas import (
    CameraMotion,
    FramePosition,
    LyricLine,
    Project,
    Shot,
    ShotTransitionType,
    SingerConfig,
    VisualMode,
)
from singsing.studio import create_app


def _write_silence_wav(path: Path, duration: float = 9.0, sr: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(duration * sr)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00\x00\x00" * n_frames)


def _create_dummy_mp4(path: Path, color: str = "blue", dur: float = 9.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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
            f"color=c={color}:s=256x256:r=24:d={dur}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )


def _make_studio_project(tmp_path: Path) -> Path:
    proj_dir = tmp_path / "studio_v3_proj"
    (proj_dir / "assets" / "audio").mkdir(parents=True, exist_ok=True)
    (proj_dir / "assets" / "media").mkdir(parents=True, exist_ok=True)
    (proj_dir / "assets" / "shots").mkdir(parents=True, exist_ok=True)

    wav_p = proj_dir / "assets" / "audio" / "master.wav"
    _write_silence_wav(wav_p, duration=9.0)

    src_mp4 = proj_dir / "assets" / "media" / "singer_src_1x1.mp4"
    drv_mp4 = proj_dir / "assets" / "media" / "avatar_driven_1x1.mp4"
    _create_dummy_mp4(src_mp4, color="green", dur=9.0)
    _create_dummy_mp4(drv_mp4, color="orange", dur=9.0)

    proj = Project(
        title="我记得",
        artist="测试创作者",
        story_concept="回忆童年与母亲",
        character_card_zh="穿碎花裙的温柔年轻母亲",
        aspect_ratio="9:16",
        duration=9.0,
        audio_path="assets/audio/master.wav",
        singer=SingerConfig(
            source_video="assets/media/singer_src_1x1.mp4",
            driven_video="assets/media/avatar_driven_1x1.mp4",
        ),
        lyrics=[
            LyricLine(index=0, start=0.0, end=2.5, text="（前奏留白）"),
            LyricLine(index=1, start=2.5, end=5.5, text="我带着比我更大的行李"),
            LyricLine(index=2, start=5.5, end=9.0, text="对尼罗河闪着光"),
        ],
        shots=[
            Shot(
                id="shot_01",
                start=0.0,
                end=2.5,
                lyric_text="",
                scene_description_zh="开场空白记忆画纸",
                prompt_en="blank warm ivory watercolor paper",
                frame_position=FramePosition.STAGE_CENTER,
                camera_motion=CameraMotion.STATIC,
            ),
            Shot(
                id="shot_02",
                start=2.5,
                end=5.5,
                lyric_text="我带着比我更大的行李",
                scene_description_zh="清晨河边孤舟",
                prompt_en="tiny boat on river",
                frame_position=FramePosition.BOTTOM_LEFT,
                camera_motion=CameraMotion.ZOOM_IN,
            ),
            Shot(
                id="shot_03",
                start=5.5,
                end=9.0,
                lyric_text="对尼罗河闪着光",
                scene_description_zh="金色黄昏远山",
                prompt_en="golden sunset hills",
                frame_position=FramePosition.BOTTOM_RIGHT,
                camera_motion=CameraMotion.PAN_RIGHT,
                visual_mode=VisualMode.I2V_CLIP,
            ),
        ],
    )
    proj.save(proj_dir / "project.json")
    return proj_dir


def test_studio_v3_layout_and_no_english_inputs(tmp_path: Path) -> None:
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    html = client.get("/").text
    # AC-1: 标准顶栏、三区两栏 & 四画幅预览
    assert "翻唱视频工作台" in html
    assert "填充默认样例" in html
    assert "故事 / 氛围与素材输入" in html
    assert "保存构思与素材" in html
    assert "清空内容" in html
    assert "保存滑块与转场设置" in html
    assert "一键合成预览" in html
    assert "导出剪辑草稿" in html
    assert "characterDesignerModal" in html
    assert "flex-shrink: 0" in html
    assert "workspace" in html
    assert "sectionGlobals" in html
    assert "sectionVirtualSinger" in html
    assert "sectionPreview" in html
    assert "shotsStream" in html
    assert "aspect-ratio: 9 / 16" in html
    assert "ratio-3-4" in html
    assert "ratio-4-3" in html
    assert "角色设计" in html
    assert "启用虚拟人物模块" in html
    assert "提示词扩写" in html
    assert "全片分镜编排" in html

    # AC-2: 禁止英文提示词框、开发期徽标及冗余按钮
    assert "严格免费守卫" not in html
    assert "虚拟人物模式" not in html
    assert "猪猪侠 · 经典早期画风（内置默认）" not in html
    assert "按滑块重新驱动" not in html
    assert "生成勾选动态短片" not in html
    assert "charCardEn" not in html
    assert "英文提示词" not in html
    assert "主角外观参考图" not in html
    assert 'id="refFile"' not in html
    assert 'id="refStrength"' not in html
    assert 'id="pos_' not in html
    assert 'id="mot_' not in html

    # API 响应不包含 character_card_en 与前端 shot.prompt_en
    payload = client.get("/api/project").json()
    assert "character_card_en" not in payload["project"]
    assert all("prompt_en" not in s for s in payload["project"]["shots"])
    assert str(proj_dir) not in json.dumps(payload, ensure_ascii=False)


def test_studio_v3_expand_prompt_and_quota_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # 离线模式扩写必须稳定返回 150~300 字中文
    r1 = client.post(
        "/api/actions/expand-prompt",
        json={"field": "story", "text": "女孩在火车窗口想起母亲", "offline": True},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert 150 <= d1["char_count"] <= 300
    assert len(d1["expanded_text"]) == d1["char_count"]

    r2 = client.post(
        "/api/actions/expand-prompt",
        json={"field": "char", "text": "穿米色风衣的温柔妈妈", "offline": True},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert 150 <= d2["char_count"] <= 300

    # C-7 付费模型严格拦截
    monkeypatch.setenv("SINGSING_STRICT_FREE_MODELS", "true")
    monkeypatch.setenv("ZHIPU_API_KEY", "dummy_zhipu_key_for_test")
    monkeypatch.setenv("SINGSING_LLM_PROVIDER", "zhipu")
    monkeypatch.setenv("SINGSING_LLM_MODEL", "glm-4-plus")
    r_blocked = client.post(
        "/api/actions/expand-prompt",
        json={"field": "story", "text": "测试阻塞", "offline": False},
    )
    assert r_blocked.status_code == 403
    assert r_blocked.json()["error_code"] == "ERR_MODEL_POLICY_BLOCKED"


def test_studio_v3_shot_patch_forbids_orchestration_and_auto_derives_en(tmp_path: Path) -> None:
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # PATCH /api/shots/{id} 严格禁止 frame_position / camera_motion / prompt_en
    for forbidden in (
        {"frame_position": "bottom_right"},
        {"camera_motion": "static"},
        {"prompt_en": "injected prompt"},
        {"transition": "cut"},
    ):
        resp = client.patch("/api/shots/shot_02", json=forbidden)
        assert resp.status_code == 422

    # 仅改中文描述 -> 后端自动派生 prompt_en 并写回 project.json
    ok = client.patch("/api/shots/shot_02", json={"scene_description_zh": "山坡草坪上的蒲公英在黄昏微风中飞舞"})
    assert ok.status_code == 200
    saved = Project.load(proj_dir / "project.json")
    assert saved.shots[1].scene_description_zh == "山坡草坪上的蒲公英在黄昏微风中飞舞"
    assert "dandelion" in saved.shots[1].prompt_en or "hillside" in saved.shots[1].prompt_en


def test_studio_v3_orchestration_persists_across_direct(tmp_path: Path) -> None:
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # 设定全片编排（单镜覆写 + 段落规则）
    r_orch = client.post(
        "/api/orchestration",
        json={
            "strategy": "manual_override",
            "shot_overrides": {
                "shot_01": {
                    "shot_id": "shot_01",
                    "frame_position": "bottom_right",
                    "camera_motion": "pan_left",
                    "transition": "cut",
                }
            },
            "section_rules": [
                {
                    "name": "副歌段落",
                    "shot_ids": ["shot_02", "shot_03"],
                    "frame_position": "center_focus",
                    "camera_motion": "zoom_out",
                    "transition": "crossfade",
                }
            ],
        },
    )
    assert r_orch.status_code == 200
    loaded = Project.load(proj_dir / "project.json")
    assert loaded.shots[0].frame_position == FramePosition.BOTTOM_RIGHT
    assert loaded.shots[0].camera_motion == CameraMotion.PAN_LEFT
    assert loaded.shots[0].transition == ShotTransitionType.CUT
    assert loaded.shots[1].frame_position == FramePosition.CENTER_FOCUS
    assert loaded.shots[2].camera_motion == CameraMotion.ZOOM_OUT

    # 重新执行离线 AI 导演后，手动编排覆写必须 100% 保留
    direct_project_storyboard(proj_dir, concept="新的测试故事", offline=True)
    after_direct = Project.load(proj_dir / "project.json")
    assert after_direct.shots[0].frame_position == FramePosition.BOTTOM_RIGHT
    assert after_direct.shots[0].camera_motion == CameraMotion.PAN_LEFT
    assert after_direct.shots[0].transition == ShotTransitionType.CUT
    assert after_direct.shots[1].frame_position == FramePosition.CENTER_FOCUS
    assert after_direct.shots[2].camera_motion == CameraMotion.ZOOM_OUT


def test_studio_v3_reorder_shots_recalculates_timestamps(tmp_path: Path) -> None:
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # 原时长分别为：shot_01=2.5s, shot_02=3.0s, shot_03=3.5s
    r_re = client.post("/api/shots/reorder", json={"shot_ids": ["shot_03", "shot_01", "shot_02"]})
    assert r_re.status_code == 200
    reordered = Project.load(proj_dir / "project.json").shots
    assert [s.id for s in reordered] == ["shot_03", "shot_01", "shot_02"]
    assert (reordered[0].start, reordered[0].end) == (0.0, 3.5)
    assert (reordered[1].start, reordered[1].end) == (3.5, 6.0)
    assert (reordered[2].start, reordered[2].end) == (6.0, 9.0)

    r_bad = client.post("/api/shots/reorder", json={"shot_ids": ["shot_03", "shot_01"]})
    assert r_bad.status_code == 400


def test_studio_v3_dual_mode_live_action_and_avatars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    avatars_dir = tmp_path / "custom_avatars"
    avatars_dir.mkdir(parents=True, exist_ok=True)
    (avatars_dir / "pig_custom.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    monkeypatch.setenv("SINGSING_AVATARS_DIR", str(avatars_dir))
    monkeypatch.setenv("SINGSING_CHARACTER_DESIGNER_URL", "http://127.0.0.1:8766")

    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # 1. 扫描角色资产目录与路径穿越防卫
    r_av = client.get("/api/avatars")
    assert r_av.status_code == 200
    av_ids = [a["id"] for a in r_av.json()["avatars"]]
    assert "pig_custom.png" in av_ids
    assert client.get("/api/avatars/file/pig_custom.png").status_code == 200
    assert client.get("/api/avatars/file/..%5C..%5Cpyproject.toml").status_code in (403, 404)

    # 2. 关闭虚拟人物模块 -> 纯实拍模式
    r_off = client.patch("/api/project", json={"virtual_module_enabled": False})
    assert r_off.status_code == 200
    assert r_off.json()["project"]["virtual_module_enabled"] is False

    # 驱动虚拟人物必须被拒绝
    r_drive = client.post("/api/actions/drive-avatar")
    assert r_drive.status_code == 400
    assert r_drive.json()["error_code"] == "ERR_VIRTUAL_MODULE_DISABLED"

    # 解析歌手视频：关闭时选用 source_video，开启时优先 driven_video
    proj_off = Project.load(proj_dir / "project.json")
    assert resolve_active_singer_video(proj_dir, proj_off).name == "singer_src_1x1.mp4"

    # 剪映草稿 Track 2 在纯实拍模式（composite_frame=False 验证引用路径）使用 source_video
    draft_res = export_jianying_draft(proj_dir, composite_frame=False)
    dc = json.loads((draft_res.draft_dir / "draft_content.json").read_text(encoding="utf-8"))
    video_names = [m["material_name"] for m in dc["materials"]["videos"]]
    assert "singer_src_1x1.mp4" in video_names
    assert "avatar_driven_1x1.mp4" not in video_names

    # 开启后切回 driven_video
    client.patch("/api/project", json={"virtual_module_enabled": True})
    proj_on = Project.load(proj_dir / "project.json")
    assert resolve_active_singer_video(proj_dir, proj_on).name == "avatar_driven_1x1.mp4"


def test_studio_v3_upload_extension_and_size_guards(tmp_path: Path) -> None:
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    r_bad_ext = client.post(
        "/api/reference-image",
        files={"file": ("evil.txt", b"hello", "text/plain")},
    )
    assert r_bad_ext.status_code == 400

    r_too_big = client.post(
        "/api/reference-image",
        files={"file": ("big.png", b"\x00" * (10 * 1024 * 1024 + 10), "image/png")},
    )
    assert r_too_big.status_code == 413

    r_ok = client.post(
        "/api/reference-image",
        files={"file": ("ok.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "image/png")},
    )
    assert r_ok.status_code == 200


def test_studio_v4_blank_start_demo_toggle_and_source_isolation(tmp_path: Path) -> None:
    import hashlib

    demo_dir = _make_studio_project(tmp_path)
    src_hash_before = hashlib.sha256((demo_dir / "project.json").read_bytes()).hexdigest()

    app = create_app(demo_dir, run_sync_for_tests=True, start_blank=True)
    client = TestClient(app)

    # 1. 启动默认为全空工作台，所有阶段均未保存
    p0 = client.get("/api/project").json()
    assert p0["demo_mode"] is False
    assert p0["project"]["title"] == ""
    assert p0["project"]["story_concept"] == ""
    assert p0["project"]["shots"] == []
    assert p0["pipeline_gates"]["stage1_saved"] is False
    assert p0["pipeline_gates"]["stage2_unlocked"] is False
    assert p0["pipeline_gates"]["stage4_export_unlocked"] is False

    # 2. 打开全局默认样例开关 -> 一键载入样例且隔离原目录不被改动
    r_on = client.post("/api/workspace/demo-mode", json={"enabled": True})
    assert r_on.status_code == 200
    d_on = r_on.json()
    assert d_on["demo_mode"] is True
    assert d_on["project"]["title"] == "我记得"
    assert len(d_on["project"]["shots"]) == 3
    assert d_on["pipeline_gates"]["stage1_saved"] is True
    assert d_on["pipeline_gates"]["stage3_saved"] is True

    # 3. 关闭样例开关 -> 还原全空且源示例目录字节无任何修改
    r_off = client.post("/api/workspace/demo-mode", json={"enabled": False})
    assert r_off.status_code == 200
    assert r_off.json()["demo_mode"] is False
    assert r_off.json()["project"]["shots"] == []
    assert hashlib.sha256((demo_dir / "project.json").read_bytes()).hexdigest() == src_hash_before


def test_studio_v4_materials_upload_and_stage_gates_from_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image as PILImage

    monkeypatch.setenv("ZHIPU_API_KEY", "")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")

    def _fast_story_images(p_dir: Path | str, **kwargs: object) -> object:
        p = Project.load(Path(p_dir) / "project.json")
        shots_dir = Path(p_dir) / "assets" / "shots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        for s in p.shots:
            out_png = shots_dir / f"{s.id}.png"
            PILImage.new("RGB", (256, 448), (242, 232, 214)).save(out_png)
            s.image_path = out_png.relative_to(Path(p_dir)).as_posix()
        p.save(Path(p_dir) / "project.json")
        return type("Res", (), {"generated": [s.id for s in p.shots], "skipped": [], "backend": "stub"})()

    monkeypatch.setattr("singsing.studio.server.generate_story_images", _fast_story_images)

    demo_dir = _make_studio_project(tmp_path)
    app = create_app(demo_dir, run_sync_for_tests=True, start_blank=True)
    client = TestClient(app)

    # 空白状态越级请求阶段 2 / 3 / 4 全部被门禁拦截
    assert client.post("/api/pipeline/stage2/save", json={}).status_code == 400
    assert client.post("/api/pipeline/stage3/save").status_code == 400
    assert client.post("/api/actions/render").json()["detail"]["error_code"] == "ERR_STAGE_GATE_LOCKED"
    assert client.post("/api/actions/export-jianying").json()["detail"]["error_code"] == "ERR_STAGE_GATE_LOCKED"

    # 阶段 1 缺少素材与构思 -> 400 ERR_STAGE1_INPUT_INCOMPLETE
    r_inc = client.post("/api/pipeline/stage1/save", json={"title": "空测试", "story_concept": "只有构思", "offline": True})
    assert r_inc.status_code == 400
    assert r_inc.json()["detail"]["error_code"] == "ERR_STAGE1_INPUT_INCOMPLETE"

    # 上传音频素材 + 导入歌词 -> 保存步骤一并自动生成分镜
    wav_tmp = tmp_path / "input_song.wav"
    _write_silence_wav(wav_tmp, duration=6.0)
    r_media = client.post(
        "/api/materials/media",
        files={"file": ("input_song.wav", wav_tmp.read_bytes(), "audio/wav")},
    )
    assert r_media.status_code == 200
    assert r_media.json()["project"]["duration"] >= 5.9

    r_lyr = client.post(
        "/api/materials/lyrics",
        json={"text": "[00:00.50]清晨微风吹过山坡\n[00:03.20]温暖回忆慢慢浮现"},
    )
    assert r_lyr.status_code == 200
    assert len(r_lyr.json()["project"]["lyrics"]) == 2

    r_s1 = client.post(
        "/api/pipeline/stage1/save",
        json={
            "title": "山坡风",
            "story_concept": "温暖晨光下的回忆故事",
            "character_card_zh": "背书包的小女孩",
            "offline": True,
        },
    )
    assert r_s1.status_code == 200
    d_s1 = r_s1.json()
    assert d_s1["pipeline_gates"]["stage1_saved"] is True
    assert d_s1["pipeline_gates"]["stage2_unlocked"] is True
    assert len(d_s1["project"]["shots"]) >= 1

    # 未完成步骤二前，步骤三不可解锁；完成后解锁步骤三
    assert client.post("/api/pipeline/stage3/save").status_code == 400
    assert client.post("/api/pipeline/stage2/save", json={"lip_amplitude": 1.2}).status_code == 200
    assert client.post("/api/pipeline/stage3/save").status_code == 200

    # 尚未一键合成预览前，导出剪辑草稿仍受门禁拦截
    r_exp_blocked = client.post("/api/actions/export-jianying")
    assert r_exp_blocked.status_code == 400
    assert r_exp_blocked.json()["detail"]["error_code"] == "ERR_STAGE_GATE_LOCKED"

    # 一键合成预览（无外部渲染依赖下自动生成空白水彩底图并合成）-> 解锁导出剪辑草稿
    r_ren = client.post("/api/actions/render")
    assert r_ren.status_code == 200
    assert client.get("/api/project").json()["pipeline_gates"]["stage4_export_unlocked"] is True

    r_exp_ok = client.post("/api/actions/export-jianying")
    assert r_exp_ok.status_code == 200

    # 清空步骤一 -> 级联锁定后续全部步骤
    r_clr = client.post("/api/pipeline/stage1/clear")
    assert r_clr.status_code == 200
    assert r_clr.json()["pipeline_gates"]["stage1_saved"] is False
    assert r_clr.json()["pipeline_gates"]["stage4_export_unlocked"] is False


def test_studio_v4_four_aspect_ratios_presets_and_polaroid_square(tmp_path: Path) -> None:
    from singsing.config import CANVAS_PRESETS

    for ratio in ("9:16", "16:9", "3:4", "4:3"):
        preset = CANVAS_PRESETS[ratio]
        assert preset.polaroid.inner_w == preset.polaroid.inner_h
        for slot_name, slot in preset.frame_slots.items():
            assert slot.card_x >= 0 and slot.card_y >= 0
            assert slot.card_x + preset.polaroid.card_w * slot.scale <= preset.width
            assert slot.card_y + preset.polaroid.card_h * slot.scale <= preset.height

    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)
    for ratio in ("16:9", "3:4", "4:3", "9:16"):
        r = client.patch("/api/project", json={"aspect_ratio": ratio})
        assert r.status_code == 200
        assert r.json()["project"]["aspect_ratio"] == ratio


def test_studio_v4_shots_and_character_designer_crud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    avatars_dir = tmp_path / "designer_avatars"
    monkeypatch.setenv("SINGSING_AVATARS_DIR", str(avatars_dir))

    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    # 1. 分镜完整 CRUD：新增 -> 编辑(歌词/时间/中文描述) -> 删除(含锁定保护)
    r_add = client.post(
        "/api/shots",
        json={"lyric_text": "新增结尾歌词", "scene_description_zh": "星河下安静小屋", "duration": 3.5},
    )
    assert r_add.status_code == 201
    shots = r_add.json()["project"]["shots"]
    assert len(shots) == 4
    new_id = shots[-1]["id"]

    r_upd = client.patch(
        f"/api/shots/{new_id}",
        json={"lyric_text": "改后的结尾歌词", "start": 9.0, "end": 12.0, "scene_description_zh": "温暖灯火窗边"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["project"]["shots"][-1]["lyric_text"] == "改后的结尾歌词"

    # 锁定后禁止删除 -> 解锁后成功删除
    client.patch(f"/api/shots/{new_id}", json={"locked": True})
    assert client.delete(f"/api/shots/{new_id}").status_code == 409
    client.patch(f"/api/shots/{new_id}", json={"locked": False})
    r_del = client.delete(f"/api/shots/{new_id}")
    assert r_del.status_code == 200
    assert len(r_del.json()["project"]["shots"]) == 3

    # 2. 内建角色设计完整 CRUD：新建(无图自动生成占位头像) -> 编辑 -> 删除 -> 内置角色保护
    r_c_av = client.post(
        "/api/avatars",
        data={"name": "水彩少女", "description_zh": "浅棕短发，米色风衣"},
    )
    assert r_c_av.status_code == 201
    created_id = r_c_av.json()["avatar"]["id"]
    assert client.get(f"/api/avatars/file/{created_id}").status_code == 200

    r_u_av = client.patch(
        f"/api/avatars/{created_id}",
        data={"name": "水彩旅人少女", "description_zh": "浅棕短发与红色围巾"},
    )
    assert r_u_av.status_code == 200
    matched = [a for a in r_u_av.json()["avatars"] if a["id"] == created_id][0]
    assert matched["name"] == "水彩旅人少女"

    # 选用后删除自定义角色，工程选中项自动置空
    client.patch("/api/project", json={"selected_avatar_path": created_id})
    r_d_av = client.delete(f"/api/avatars/{created_id}")
    assert r_d_av.status_code == 200
    assert all(a["id"] != created_id for a in r_d_av.json()["avatars"])
    assert client.get("/api/project").json()["project"]["selected_avatar_path"] is None

    # 内置样例角色不可删除，路径穿越拦截
    assert client.delete("/api/avatars/builtin:ggbond_classic_early").status_code == 400
    assert client.delete("/api/avatars/..%5Cpyproject.toml").status_code in (403, 404)


def test_non_occluding_layouts_i2v_motion_and_busy_progress_ui(tmp_path: Path) -> None:
    """验证防遮挡双构图几何（AC-8）、动态短片动作提示词（AC-6）及工作台进度与按钮锁定（AC-6）。"""
    from singsing.config import get_canvas_preset
    from singsing.engines.i2v import synthesize_i2v_prompt
    from singsing.render.compositor import _build_video_shot_filter
    from singsing.schemas import CameraMotion, Shot, VisualMode

    # 1. 验证四种比例下 corner_pip 占宽 <= 32% 且与中央 40%×40% 核心区零重叠；split_stage 0% 遮挡上方故事画布
    for ratio in ("9:16", "16:9", "3:4", "4:3"):
        cp = get_canvas_preset(ratio, layout_mode="corner_pip")
        assert cp.polaroid.inner_w == cp.polaroid.inner_h
        assert cp.polaroid.card_w / cp.width <= 0.32
        cx0, cx1 = cp.width * 0.30, cp.width * 0.70
        cy0, cy1 = cp.height * 0.30, cp.height * 0.70
        for slot in cp.frame_slots.values():
            sx0, sy0 = slot.card_x, slot.card_y
            sx1 = sx0 + cp.polaroid.card_w * slot.scale
            sy1 = sy0 + cp.polaroid.card_h * slot.scale
            assert sx0 >= 0 and sy0 >= 0 and sx1 <= cp.width and sy1 <= cp.height
            overlaps_center = (sx0 < cx1 and sx1 > cx0) and (sy0 < cy1 and sy1 > cy0)
            assert not overlaps_center, f"{ratio} corner_pip 槽位不应遮挡中央故事主区"

        sp = get_canvas_preset(ratio, layout_mode="split_stage")
        assert sp.story_canvas_height is not None
        assert sp.story_canvas_height < sp.height
        for slot in sp.frame_slots.values():
            assert slot.card_y >= sp.story_canvas_height, f"{ratio} split_stage 相框必须严格位于下方舞台区"

    # 2. 验证 I2V 运动提示词结合运镜与场景动态动词，且合成器滤镜平滑拉伸短于分镜的视频
    sh = Shot(
        id="shot_02",
        start=0.0,
        end=6.0,
        lyric_text="她是如此年轻 扎着过肩马尾",
        scene_description_zh="暖金逆光中扎着过肩马尾的年轻女子回眸微笑",
        prompt_en="graceful young woman with ponytail in warm meadow, watercolor",
        camera_motion=CameraMotion.ZOOM_IN,
        visual_mode=VisualMode.I2V_CLIP,
    )
    motion_prompt = synthesize_i2v_prompt(sh)
    assert "dolly-in" in motion_prompt.lower()
    assert "hair" in motion_prompt.lower() or "swaying" in motion_prompt.lower()

    flt = _build_video_shot_filter(0, "shot_0", 6.5, get_canvas_preset("9:16", layout_mode="split_stage"), 30, src_duration=5.0)
    assert "tpad=stop_mode=clone" in flt
    assert "setpts=" in flt and "*(PTS-STARTPTS)" in flt
    assert "scale=1080:1248" in flt

    # 3. 验证工作台任务进度接口字段、构图模式切换与前端按钮锁/进度条标记
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    r_layout = client.patch("/api/project", json={"layout_mode": "split_stage"})
    assert r_layout.status_code == 200
    assert r_layout.json()["project"]["style"]["layout_mode"] == "split_stage"

    r_task = client.get("/api/tasks/current")
    assert r_task.status_code == 200
    t_data = r_task.json()
    assert "progress" in t_data and "step_detail" in t_data and "action_key" in t_data

    html = client.get("/").text
    assert 'id="layoutModeSelect"' in html
    assert 'id="globalTaskBanner"' in html
    assert "syncBusyButtons(" in html
    assert "data-async-btn" in html
    assert "controls autoplay muted loop playsinline" in html


def test_avatar_studio_frame_tuning_and_jianying_zip_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证独立虚拟人物工坊四项幅度调节（AC-7）、相框四角位置/缩放/偏移（AC-9）与剪映草稿压缩包下载（AC-7）。"""
    import io
    import zipfile
    from singsing.config import get_canvas_preset
    from singsing.engines.liveportrait import AvatarDrivePreset, DriveAvatarResult, LivePortraitOptions
    from singsing.render.compositor import _group_visible_frame_segments
    from singsing.schemas import FramePosition, Shot

    monkeypatch.delenv("ZHIPU_API_KEY", raising=False)
    monkeypatch.setattr("singsing.studio.server.generate_i2v_clips", lambda *_a, **_kw: None)

    # 1. 验证表情与眨眼四项滑块单调生效与命中率属性
    o_low = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD).apply_motion_controls(
        expression_amplitude=0.6, eye_blink_amplitude=0.5
    )
    o_hi = LivePortraitOptions.from_preset(AvatarDrivePreset.CARTOON_HOOD).apply_motion_controls(
        expression_amplitude=1.6, eye_blink_amplitude=1.5
    )
    assert o_hi.expression_scale > o_low.expression_scale
    assert o_hi.eye_retarget_scale > o_low.eye_retarget_scale
    drv_res = DriveAvatarResult(Path("a.mp4"), None, frame_count=100, missed_frames=4, fps=30.0, elapsed_sec=2.0)
    assert drv_res.hit_rate == 0.96

    # 2. 验证四角槽位（含 top_left / top_right）与位置覆盖逻辑
    for ratio in ("9:16", "16:9", "3:4", "4:3"):
        cp = get_canvas_preset(ratio, layout_mode="corner_pip")
        assert "top_left" in cp.frame_slots and "top_right" in cp.frame_slots
    shots = [
        Shot(id="shot_01", start=0.0, end=3.0, frame_position=FramePosition.BOTTOM_LEFT),
        Shot(id="shot_02", start=3.0, end=6.0, frame_position=FramePosition.BOTTOM_RIGHT),
    ]
    assert _group_visible_frame_segments(shots, "hidden") == []
    forced = _group_visible_frame_segments(shots, "top_right")
    assert len(forced) == 1 and forced[0][0] == FramePosition.TOP_RIGHT

    # 3. 验证工作台接口：虚拟人物参数 + 相框位置/缩放/偏移 + 剪映导出 ZIP 下载
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    r_patch = client.patch(
        "/api/project",
        json={
            "expression_amplitude": 1.45,
            "eye_blink_amplitude": 1.2,
            "frame_position_override": "top_left",
            "frame_scale": 0.85,
            "frame_offset_x": 24,
            "frame_offset_y": -16,
            "show_vinyl": False,
        },
    )
    assert r_patch.status_code == 200
    p_data = r_patch.json()["project"]
    assert p_data["singer"]["expression_amplitude"] == 1.45
    assert p_data["singer"]["eye_blink_amplitude"] == 1.2
    assert p_data["style"]["frame_position_override"] == "top_left"
    assert p_data["style"]["frame_scale"] == 0.85
    assert p_data["style"]["frame_offset_x"] == 24
    assert p_data["style"]["frame_offset_y"] == -16
    assert p_data["style"]["show_vinyl"] is False

    # 先合成预览解锁导出，再导出剪映草稿并下载 ZIP
    assert client.post("/api/actions/render").status_code == 200
    r_exp = client.post("/api/actions/export-jianying")
    assert r_exp.status_code == 200
    r_dl = client.get("/api/actions/export-jianying/download")
    assert r_dl.status_code == 200
    assert "application/zip" in r_dl.headers.get("content-type", "")
    assert "attachment;" in r_dl.headers.get("content-disposition", "")
    with zipfile.ZipFile(io.BytesIO(r_dl.content)) as zf:
        names = zf.namelist()
        draft_entries = [n for n in names if n.endswith("draft_content.json")]
        assert len(draft_entries) == 1
        draft_folder = draft_entries[0].rsplit("/", 1)[0]
        preview_entries = [n for n in names if n.endswith("preview.mp4")]
        assert preview_entries == [f"{draft_folder}/preview.mp4"]
        assert zf.read(preview_entries[0]) == (proj_dir / "output" / "preview.mp4").read_bytes()

    html = client.get("/").text
    assert 'id="tab-avatar"' in html
    assert 'id="btnDriveAvatarStudio"' in html
    assert 'id="framePosSelect"' in html
    assert 'id="frameScaleInput"' in html
    assert 'id="toastHost"' in html
    assert "exportJianyingWithSaveDialog" in html
    assert "showSaveFilePicker" in html


def test_studio_undo_and_i2v_entrypoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-8/AC-9: 终态按钮恢复标记、单步撤销接口与动态短片补生成入口契约。"""
    monkeypatch.setattr("singsing.studio.server.generate_i2v_clips", lambda *_a, **_kw: {
        "generated": ["shot_01"], "skipped": [], "fallback_static": [], "backend": "stub",
    })
    proj_dir = _make_studio_project(tmp_path)
    app = create_app(proj_dir, run_sync_for_tests=True)
    client = TestClient(app)

    html = client.get("/").text
    assert "btn.dataset.busyDisabled" in html
    assert "delete btn.dataset.busyDisabled" in html
    assert 'id="btnUndoChat"' in html
    assert 'id="btnUndoFinal"' in html
    assert 'id="btnGenI2vGallery"' in html
    assert "undoAgentStep" in html and "generateI2vClips" in html
    assert "/api/agent/undo" in html

    r_undo = client.post("/api/agent/undo")
    assert r_undo.status_code == 400
    assert r_undo.json()["error_code"] == "ERR_AGENT_UNDO_UNAVAILABLE"

    # 勾选动态短片后经既有 gen-i2v 接口补生成 / 强制重新生成
    shot_ids = [s["id"] for s in client.get("/api/agent/state").json()["project"]["shots"]]
    for shot_id in shot_ids:
        assert client.patch(f"/api/shots/{shot_id}", json={"visual_mode": "i2v_clip"}).status_code == 200
    r_i2v = client.post("/api/actions/gen-i2v", json={"shot_ids": shot_ids, "force": False})
    assert r_i2v.status_code == 200
    r_regen = client.post("/api/actions/gen-i2v", json={"shot_ids": shot_ids, "force": True})
    assert r_regen.status_code == 200



