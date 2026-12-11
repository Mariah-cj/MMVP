"""剪映专业版（Jianying Pro）多轨草稿导出器（Level 5）。

将 project.json 中的 4 条独立核心轨道映射为标准剪映草稿目录（draft_content.json + draft_meta_info.json）：
- Video Track 1：故事分镜原画/视频轨（精确微秒级时间轴）
- Video Track 2：同步 1:1 虚拟歌手叠层轨（附带画中画缩放与落点坐标）
- Audio Track  ：原始无损修音主音轨 WAV
- Text Track   ：零错别字逐句同步歌词字幕轨（暖象牙白、宋体）

将生成的草稿目录复制到剪映专业版 `JianyingPro Drafts` 目录下即可直接打开做最后 5% 手工精修。
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from singsing.config import get_canvas_preset
from singsing.render.compositor import render_singer_card_composite_mov, resolve_active_singer_video
from singsing.schemas import FramePosition, Project

US = 1_000_000  # 剪映时间单位：微秒


def _uid() -> str:
    return str(uuid.uuid4()).upper()


def _to_us(seconds: float) -> int:
    return max(0, int(round(seconds * US)))


@dataclass(frozen=True)
class JianyingExportResult:
    """剪映草稿导出结果。"""

    draft_dir: Path
    draft_content_path: Path
    draft_meta_path: Path
    video_segments: int
    lyric_segments: int
    has_singer_track: bool
    composite_singer_path: Path | None = None


def export_jianying_draft(
    project_dir: Path | str,
    out_draft_dir: Path | str | None = None,
    *,
    draft_name: str | None = None,
    composite_frame: bool = True,
) -> JianyingExportResult:
    """根据 project.json 导出剪映专业版多轨草稿目录（默认将拍立得框+黑胶与歌手合并为透明 .mov 复合轨）。"""
    proj_dir = Path(project_dir).resolve()
    project = Project.load(proj_dir / "project.json")
    project.apply_orchestration_to_shots()
    preset = get_canvas_preset(project.aspect_ratio, layout_mode=project.style.layout_mode)

    folder_name = draft_name or f"Singsing_{project.title}"
    draft_dir = Path(out_draft_dir).resolve() if out_draft_dir else (proj_dir / "output" / "jianying_draft")
    draft_dir.mkdir(parents=True, exist_ok=True)

    now_us = int(time.time() * US)
    total_us = _to_us(project.duration)

    materials_videos: list[dict] = []
    materials_audios: list[dict] = []
    materials_texts: list[dict] = []

    story_segments: list[dict] = []
    singer_segments: list[dict] = []
    audio_segments: list[dict] = []
    text_segments: list[dict] = []

    # 1. Story Video Track（故事分镜轨）
    for shot in project.shots:
        rel_media = shot.video_path or shot.image_path
        if not rel_media:
            continue
        media_abs = (proj_dir / rel_media).resolve()
        is_video = bool(shot.video_path and media_abs.exists())
        mat_id = _uid()
        dur_us = _to_us(shot.end - shot.start)
        start_us = _to_us(shot.start)

        materials_videos.append(
            {
                "id": mat_id,
                "type": "video" if is_video else "photo",
                "path": str(media_abs),
                "material_name": media_abs.name,
                "width": preset.width,
                "height": preset.height,
                "duration": dur_us if is_video else 10_800_000_000,
                "category_name": "local",
            }
        )
        story_segments.append(
            {
                "id": _uid(),
                "material_id": mat_id,
                "source_timerange": {"start": 0, "duration": dur_us},
                "target_timerange": {"start": start_us, "duration": dur_us},
                "speed": 1.0,
                "volume": 0.0,
                "clip": {
                    "alpha": 1.0,
                    "scale": {"x": 1.0, "y": 1.0},
                    "transform": {"x": 0.0, "y": 0.0},
                    "rotation": 0.0,
                },
            }
        )

    # 2. Singer Overlay Track（支持合并拍立得框+旋转黑胶的透明 .mov 复合轨整体拖拽，按双模式开关解析视频源）
    composite_mov_path: Path | None = None
    singer_abs = resolve_active_singer_video(proj_dir, project, strict=False)

    # 合并连续相同非隐藏槽位的分镜区间
    grouped: list[tuple[FramePosition, float, float]] = []
    for shot in project.shots:
        if shot.frame_position == FramePosition.HIDDEN:
            continue
        if grouped and grouped[-1][0] == shot.frame_position and abs(grouped[-1][2] - shot.start) < 0.05:
            pos0, st0, _ = grouped[-1]
            grouped[-1] = (pos0, st0, shot.end)
        else:
            grouped.append((shot.frame_position, shot.start, shot.end))
    if not grouped:
        grouped = [(FramePosition.BOTTOM_LEFT, 0.0, project.duration)]

    has_polaroid_slots = any(pos != FramePosition.STAGE_CENTER for pos, _, _ in grouped)
    comp_res = None
    if composite_frame and has_polaroid_slots and project.style.show_polaroid:
        comp_out = draft_dir / "assets" / "singer_card_composite.mov"
        comp_res = render_singer_card_composite_mov(proj_dir, project, comp_out)

    comp_mat_id: str | None = None
    comp_layer_spec = None
    if comp_res is not None:
        composite_mov_path, comp_layer_spec = comp_res
        comp_mat_id = _uid()
        materials_videos.append(
            {
                "id": comp_mat_id,
                "type": "video",
                "path": str(composite_mov_path),
                "material_name": composite_mov_path.name,
                "width": comp_layer_spec.layer_w,
                "height": comp_layer_spec.layer_h,
                "duration": total_us,
                "category_name": "local",
            }
        )

    raw_mat_id: str | None = None
    if singer_abs is not None and (comp_mat_id is None or any(pos == FramePosition.STAGE_CENTER for pos, _, _ in grouped)):
        raw_mat_id = _uid()
        materials_videos.append(
            {
                "id": raw_mat_id,
                "type": "video",
                "path": str(singer_abs),
                "material_name": singer_abs.name,
                "width": 512,
                "height": 512,
                "duration": total_us,
                "category_name": "local",
            }
        )

    if comp_mat_id is not None or raw_mat_id is not None:
        base_clip_start_us = _to_us(project.singer.clip_start)
        p = preset.polaroid

        for pos, s0, s1 in grouped:
            seg_start_us = _to_us(s0)
            seg_dur_us = max(1, _to_us(s1 - s0))
            if pos == FramePosition.STAGE_CENTER:
                if raw_mat_id is None:
                    continue
                st_x, st_y, st_side = preset.stage_center_box
                scale_x = round(st_side / preset.width, 4)
                cx, cy = st_x + st_side / 2.0, st_y + st_side / 2.0
                rot = 0.0
                seg_mat_id = raw_mat_id
                src_start_us = base_clip_start_us + seg_start_us
            elif comp_mat_id is not None and comp_layer_spec is not None:
                slot = preset.get_frame_slot(pos.value) or preset.frame_slots["bottom_left"]
                ox = slot.card_x - comp_layer_spec.card_x0 * slot.scale
                oy = slot.card_y - comp_layer_spec.card_y0 * slot.scale
                scale_x = round((comp_layer_spec.layer_w * slot.scale) / preset.width, 4)
                cx = ox + (comp_layer_spec.layer_w * slot.scale) / 2.0
                cy = oy + (comp_layer_spec.layer_h * slot.scale) / 2.0
                rot = 0.0  # 拍立得微倾角已烘焙入透明复合 .mov，避免二次旋转
                seg_mat_id = comp_mat_id
                src_start_us = seg_start_us
            else:
                if raw_mat_id is None:
                    continue
                slot = preset.get_frame_slot(pos.value) or preset.frame_slots["bottom_left"]
                scale_x = round((p.inner_w * slot.scale) / preset.width, 4)
                dx_in = (p.pad_x + p.inner_w / 2.0) * slot.scale
                dy_in = (p.pad_top + p.inner_h / 2.0) * slot.scale
                cx = slot.card_x + dx_in
                cy = slot.card_y + dy_in
                rot = project.style.polaroid_tilt_deg
                seg_mat_id = raw_mat_id
                src_start_us = base_clip_start_us + seg_start_us

            norm_x = round((cx / preset.width) * 2.0 - 1.0, 4)
            norm_y = round(1.0 - (cy / preset.height) * 2.0, 4)
            singer_segments.append(
                {
                    "id": _uid(),
                    "material_id": seg_mat_id,
                    "source_timerange": {"start": src_start_us, "duration": seg_dur_us},
                    "target_timerange": {"start": seg_start_us, "duration": seg_dur_us},
                    "speed": 1.0,
                    "volume": 0.0,  # 静音画中画轨，避免与无损主音轨叠音
                    "clip": {
                        "alpha": 1.0,
                        "scale": {"x": scale_x, "y": scale_x},
                        "transform": {"x": norm_x, "y": norm_y},
                        "rotation": rot,
                    },
                }
            )

    # 3. Master Audio Track（无损主音轨）
    audio_abs = (proj_dir / project.audio_path).resolve()
    if audio_abs.exists():
        aud_id = _uid()
        materials_audios.append(
            {
                "id": aud_id,
                "type": "extract_music",
                "path": str(audio_abs),
                "name": audio_abs.name,
                "duration": total_us,
            }
        )
        audio_segments.append(
            {
                "id": _uid(),
                "material_id": aud_id,
                "source_timerange": {"start": 0, "duration": total_us},
                "target_timerange": {"start": 0, "duration": total_us},
                "speed": 1.0,
                "volume": 1.0,
            }
        )

    # 4. Synced Lyric Text Track（呼吸感同步歌词轨）
    lyric_y_norm = round(1.0 - ((preset.height - preset.lyric_margin_v) / preset.height) * 2.0, 4)
    for ln in project.lyrics:
        txt_id = _uid()
        start_us = _to_us(ln.start)
        dur_us = _to_us(ln.end - ln.start)
        rich_content = json.dumps(
            {
                "text": ln.text,
                "styles": [
                    {
                        "fill": {"content": {"solid": {"color": [1.0, 0.965, 0.91]}}},
                        "font": {"path": "", "id": ""},
                        "size": 7.5,
                        "range": [0, len(ln.text)],
                    }
                ],
            },
            ensure_ascii=False,
        )
        materials_texts.append(
            {
                "id": txt_id,
                "type": "subtitle",
                "content": rich_content,
                "font_category_name": project.style.font_name,
                "text_color": "#FFF6E8",
                "alignment": 1,
            }
        )
        text_segments.append(
            {
                "id": _uid(),
                "material_id": txt_id,
                "target_timerange": {"start": start_us, "duration": dur_us},
                "clip": {
                    "alpha": 1.0,
                    "scale": {"x": 1.0, "y": 1.0},
                    "transform": {"x": 0.0, "y": lyric_y_norm},
                    "rotation": 0.0,
                },
            }
        )

    tracks: list[dict] = [{"id": _uid(), "type": "video", "attribute": 0, "segments": story_segments}]
    if singer_segments:
        tracks.append({"id": _uid(), "type": "video", "attribute": 0, "segments": singer_segments})
    if audio_segments:
        tracks.append({"id": _uid(), "type": "audio", "attribute": 0, "segments": audio_segments})
    if text_segments:
        tracks.append({"id": _uid(), "type": "text", "attribute": 0, "segments": text_segments})

    draft_id = _uid()
    draft_content = {
        "id": draft_id,
        "version": 360000,
        "new_version": "110.0.0",
        "fps": float(project.fps),
        "duration": total_us,
        "canvas_config": {
            "width": preset.width,
            "height": preset.height,
            "ratio": project.aspect_ratio,
        },
        "materials": {
            "videos": materials_videos,
            "audios": materials_audios,
            "texts": materials_texts,
        },
        "tracks": tracks,
        "extra_info": {
            "generator": "Singsing",
            "title": project.title,
            "artist": project.artist,
            "story_concept": project.story_concept,
        },
    }

    draft_meta = {
        "draft_id": draft_id,
        "draft_name": folder_name,
        "draft_fold_path": str(draft_dir),
        "draft_root_path": str(draft_dir.parent),
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_duration": total_us,
        "draft_materials": [],
    }

    content_path = draft_dir / "draft_content.json"
    meta_path = draft_dir / "draft_meta_info.json"
    content_path.write_text(json.dumps(draft_content, ensure_ascii=False, indent=2), encoding="utf-8")
    meta_path.write_text(json.dumps(draft_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return JianyingExportResult(
        draft_dir=draft_dir,
        draft_content_path=content_path,
        draft_meta_path=meta_path,
        video_segments=len(story_segments),
        lyric_segments=len(text_segments),
        has_singer_track=bool(singer_segments),
        composite_singer_path=composite_mov_path,
    )
