# Plan：歌手素材预处理与虚拟形象驱动（singer-prep-and-avatar）

## 架构选型与理由
- **双进程隔离架构**：轻量媒体探测、人脸框定位与 1:1 稳像裁切运行在主 `uv` 环境中（OpenCV + MediaPipe + FFmpeg）；重型 FasterLivePortrait 人像驱动通过独立子进程调用 Conda `singsing-ml` 环境执行（脚本 `liveportrait_worker.py`，权重缓存于 `.ml/FasterLivePortrait`），避免依赖冲突且保障 8 GB 显存安全。
- **被排除方案**：放弃在主 `.venv` 中直接安装 PyTorch/CUDA 依赖（会污染既有环境或触发版本冲突），也放弃无稳像直接居中裁切（导致头部轻微呼吸晃动时画面抖动）。

## 模块划分（4 个子模块）
| 模块名 | 一句话职责 | 对外接口签名 | 依赖模块/外部组件 |
| :--- | :--- | :--- | :--- |
| `prep.singer` | 探测演唱视频、定位人脸主区并裁切 1:1 防抖参考视频 | `probe_video(video_path) -> VideoProbe`; `prepare_singer_clip(input_video, out_dir) -> PrepSingerResult` | `audio.extract`, `schemas`, OpenCV, MediaPipe, FFmpeg |
| `audio.extract`（共用） | 从源演唱视频无损分离母带音频并校验时长 | `probe_media_duration(media_path) -> float`; `extract_master_audio(input_media, out_wav) -> Path` | FFmpeg / FFprobe（禁止 `shell=True`） |
| `engines.liveportrait` | 调度 `singsing-ml` Worker、管理默认早期猪猪侠头像及口型/头动参数 | `get_default_avatar_path() -> Path`; `drive_avatar(avatar_image, driving_video, out_video, ...) -> DriveAvatarResult` | `schemas.SingerConfig`, `subprocess` 列表参数 |
| `engines.liveportrait_worker` | 在 `singsing-ml` 内执行 FasterLivePortrait 推理并校验帧数严格对齐 | `main() -> int`（CLI Worker 入口） | `.ml/FasterLivePortrait`, Conda `singsing-ml` |

## 关键数据流
- `input_video` → `probe_video` 检验流与人脸 → `prepare_singer_clip` 输出 1:1 防抖参考视频、构图预览图与无损母带 WAV → 写入 `Project.singer`（`schemas.py`） → `drive_avatar` 拼接参数列表拉起 `liveportrait_worker`（传入 `avatar_image`、`mouth_scale`、`head_motion_scale`） → 生成 `singer_driven.mp4` 并校验总帧数偏差 = 0 帧 → 回写工程清单。

## 复用清单
- 复用 `audio/extract.py` 的无损音轨抽取与 `ffprobe` 时长探测（`C-1`、`C-5`）。
- 复用内置定稿资产（`get_default_avatar_path()` 返回默认早期经典猪猪侠正面定稿图）。
- 遵循 `C-3` 单向分层：`prep/` 与 `engines/` 仅写入结果或抛出中文结构化异常，不反向导入 `cli` 或 `studio`。

## 风险与回退方案
| 风险点 | 触发条件 | 降级 / 回退方案 |
| :--- | :--- | :--- |
| 驱动视频总帧数与源视频不一致 | 编解码首尾帧丢帧或变帧率 | 在 `liveportrait_worker` 后置检测帧数并基于 FFmpeg 重封装对齐，仍失败则抛出 `ERR_FRAME_COUNT_MISMATCH` |
| 8 GB 显存峰值超限（OOM） | 与生图进程并发或分辨率过高 | 遵循 `C-8` 单模型互斥并启用 FP16 / 分块推理，超限抛出中文 `ERR_GPU_VRAM_EXCEEDED` 修复提示 |
| 源视频无人脸或文件损坏 | 画面黑屏、侧脸遮挡或无音轨 | 在 `prepare_singer_clip` 前置阶段 ≤ 5 秒内中止并明确提示 `ERR_MEDIA_UNREADABLE` 或 `ERR_NO_FACE_DETECTED` |

## 里程碑与收敛状态
- **M1（已完成核心管线）**：`prep/singer.py`、`engines/liveportrait.py` 与 `engines/liveportrait_worker.py` 已实现并纳入版本管理。
- **M2（收敛补测待完成）**：需补齐无损音频偏差离线单测、`ERR_MEDIA_UNREADABLE`/`ERR_NO_FACE_DETECTED` 异常分支单测，以及 `@pytest.mark.gpu` 标记的端到端显存/帧对齐测试。
