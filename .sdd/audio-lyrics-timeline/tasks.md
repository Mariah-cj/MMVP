# Tasks：无损音频管理、纯文本歌词对齐与乐句切镜（audio-lyrics-timeline）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `audio/align.py` 纯文本清洗与 LRC/SRT/VTT 解析导入，保障原文逐字一致率 = 100% | AC-1, AC-2 | - | 4h | `uv run --extra dev pytest tests/test_level2_audio.py tests/test_v2_upgrades.py -k "lyrics"`（已通过） |
| T2 | `[已收敛]` 实现 `align_units_dp` 拼音动态规划强制对齐与 `align_lyrics_local` 离线封装 | AC-1, AC-4 | T1 | 5h | `uv run --extra dev pytest tests/test_level2_audio.py -k "dp_forced_alignment"`（已通过） |
| T3 | `[已收敛]` 实现 `audio/splitter.py` 连续分镜切分（全长无重叠、前奏 `stage_center`、间奏 `hidden`） | AC-3, AC-5 | T1 | 4h | `uv run --extra dev pytest tests/test_level2_audio.py -k "shot_splitter or opening_intro"`（已通过） |
| T4 | `[待补齐]` 在 `tests/test_level2_audio.py` 补充乱序/超长尾帧/非法重叠三类噪音时间轴边界回归测试 | AC-2, AC-3 | T1 | 2h | `uv run --extra dev pytest tests/test_level2_audio.py` |
| T5 | `[待补齐]` 构建 1 条带人工基准时间戳的中文短曲回归样例校验 `MAE <= 0.35s` 与 3 分钟音频总耗时 `<= 30s` | AC-4 | T2 | 3h | `uv run --extra dev pytest tests/test_level2_audio.py` |

## 拓扑顺序与可并行组
- 核心代码：`T1 → T2` 与 `T1 → T3` 已完成实现与基础验收。
- 收敛补测并行组：`T4` 与 `T5` 可独立补充回归用例，互不阻塞。
