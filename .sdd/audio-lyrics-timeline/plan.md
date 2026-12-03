# Plan：无损音频管理、纯文本歌词对齐与乐句切镜（audio-lyrics-timeline）

## 架构选型与理由
- **纯文本离线强制对齐 + 多格式直入双轨**：使用 `faster-whisper` 获取带时间戳的语音感知锚点后，以创作者原始歌词为唯一文本真实源，通过拼音加权动态规划（`align_units_dp`）做强制时间映射，根治纯 ASR 同音错别字问题；同时原生解析 LRC / SRT / WebVTT 时间轴文件免去对齐耗时。
- **被排除方案**：放弃纯端到端 ASR 转写输出文字（中文谐音错字率高），放弃固定开场独白硬编码秒数（限制不同歌曲结构自由编排）。

## 模块划分（3 个子模块）
| 模块名 | 一句话职责 | 对外接口签名 | 依赖模块/外部组件 |
| :--- | :--- | :--- | :--- |
| `audio.extract` | 提取无损母带 WAV 与 16 kHz 单声道对齐辅助轨，精确探测时长 | `probe_media_duration(media_path) -> float`; `extract_master_audio(input_media, out_wav) -> Path`; `prepare_vocal_track_for_alignment(audio_path, out_16k_wav) -> Path` | FFmpeg / FFprobe |
| `audio.align` | 解析纯文本与 LRC/SRT/VTT，执行拼音 DP 强制对齐并校验区间合法性 | `parse_lyrics_input(raw_text, ...) -> tuple[str, list[LyricLine]]`; `align_units_dp(lines, asr_words, audio_duration) -> list[LyricLine]`; `align_lyrics_local(audio_path, lines) -> AlignmentResult` | `pypinyin`, `faster-whisper`, `schemas.LyricLine` |
| `audio.splitter` | 按乐句与呼吸停顿切分连续分镜并生成合理默认槽位（开场 `stage_center` / 间奏 `hidden`） | `split_lyrics_into_shots(lyrics, total_duration, ...) -> list[Shot]` | `schemas.Shot`, `schemas.FramePosition` |

## 关键数据流
- `raw_lyrics` + `master_audio` → `parse_lyrics_input` 判定纯文本或 LRC/SRT/VTT（清洗标签/乱序修正/边界钳位 `[0, audio_duration]`） → （纯文本分支）`prepare_vocal_track_for_alignment` + `align_lyrics_local` 输出零错字逐句/逐字时间轴 → `split_lyrics_into_shots` 输出首尾无缝覆盖 `[0, total_duration]` 的分镜骨架与默认槽位 → 写入 `Project.lyrics` 与 `Project.shots`。

## 复用清单
- 复用 `schemas.py` 中的 `LyricLine`、`WordTiming`、`Shot`、`FramePosition` 数据契约（`C-1`、`C-3`）。
- 遵循 `C-8`：本地 Whisper 模型仅在对齐阶段按需加载并即时释放，不与生图/liveportrait 共驻显存。

## 风险与回退方案
| 风险点 | 触发条件 | 降级 / 回退方案 |
| :--- | :--- | :--- |
| 本地 Whisper 权重不可用或无伴奏干扰严重 | 离线无模型或伴奏声压盖过人声 | 回退至均分/语音活动能量估计并标记人工复核区间；人声严重不匹配时按约定返回低置信提示 |
| 导入乱序/负时间戳或超长尾帧字幕 | 第三方 LRC/SRT 制作不规范 | 在 `parse_lyrics_input` 中按时间排序、丢弃/折叠空时间段并将尾帧钳位至 `audio_duration` |
| 长纯前奏或间奏切镜生硬 | 前奏时长因曲目差异较大 | `split_lyrics_into_shots` 动态检测 `>= 2.4s` 前奏给 `stage_center`、`>= 3.0s` 间奏给 `hidden`，不硬编码秒数 |

## 里程碑与收敛状态
- **M1（已完成核心实现与主单测）**：`audio/extract.py`、`audio/align.py`、`audio/splitter.py` 已实现，核心单测位于 `tests/test_level2_audio.py` 与 `tests/test_v2_upgrades.py`。
- **M2（收敛补测待完成）**：补充带有明显乱序、负时间/超尾帧噪音的三类格式导入测试，以及标准中文人声对齐误差（`MAE <= 0.35s`）自动基准用例。
