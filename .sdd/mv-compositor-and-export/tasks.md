# Tasks：四层治愈系 MV 合成渲染与外部剪辑草稿导出（mv-compositor-and-export）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `render/assets.py` 双主体质感资产、无光环 `stage_center` 遮罩及 `render/subtitles.py` 离线高对比 ASS 字幕 | AC-3, AC-4 | - | 5h | `uv run --extra dev pytest tests/test_v2_upgrades.py -k "subtitle_contrast"`（已通过） |
| T2 | `[已收敛]` 实现 `render/compositor.py` 入框连续转场几何曲线（`compute_stage_transition_geometry`）与主渲染管线 | AC-1, AC-2 | T1 | 6h | `uv run --extra dev pytest tests/test_v2_upgrades.py -k "stage_transition_geometry"`（已通过） |
| T3 | `[已收敛]` 实现 `render_singer_card_composite_mov` 与 `export/jianying.py` 四轨透明复合草稿非破坏性导出 | AC-5 | T1, T2 | 5h | `uv run --extra dev pytest tests/test_level3_to_5.py tests/test_v2_upgrades.py -k "jianying"`（已通过） |
| T4 | `[待补齐]` 在 `tests/test_v2_upgrades.py` 新增微缩工程端到端合成校验，断言 `AC-1` 时长差 `<= 0.05s` 及 `AC-3` 纸面外环亮度差 `<= 6` | AC-1, AC-3 | T2 | 2h | `uv run --extra dev pytest -m "not gpu"` |
| T5 | `[待补齐]` 新增 30 秒 1080×1920@30fps 标准基准合成脚本/标记验证 `AC-2` 总耗时 `<= 45s` | AC-2 | T2 | 2h | `uv run --extra dev pytest` 或基准计时脚本 |
| T6 | `[已收敛]` 实现 `resolve_active_singer_video` 支持虚拟模式与纯实拍模式双路径切换，并在合成与剪映导出阶段应用全片分镜编排的槽位、运镜与转场覆写 | AC-1, AC-6 | T2, T3 | 2h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T7 | `[已收敛]` 扩展 `CANVAS_PRESETS` 与故事引擎尺寸映射以支持 `3:4`（1080×1440）与 `4:3`（1440×1080）画幅并校验 `1:1` 相框内窗 | AC-7 | T1 | 1h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T8 | `[已收敛]` 实现双非遮挡画面构图预设（`corner_pip` 角落精致画中画占宽 `<=32%` 与 `split_stage` 65%/35% 上下分屏零遮挡）及动态短片平滑变速铺满适配 | AC-8 | T6, T7 | 3h | `uv run --no-sync pytest tests/test_v2_upgrades.py tests/test_studio_v3_upgrade.py`（已通过） |
| T9 | `[已收敛]` 扩展 `top_left`/`top_right` 槽位、全局人物相框位置/缩放/偏移与黑胶显隐控制，并支持剪映草稿 ZIP 打包输出 | AC-9 | T8 | 2h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T10 | `[待补齐]` 剪映草稿 ZIP 追加同级成片视频并补充压缩包清单/字节一致性测试 | AC-10 | T9 | 1h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py` |

## 拓扑顺序与可并行组
- 核心代码：`T1 → T2 → T3` 均已完成实现与关键几何/字幕/草稿导出测试。
- 收敛补测并行组：`T4` 与 `T5` 互不阻塞，可独立补全。
- 交付封装：`T10` 依赖 `T9` 的草稿 ZIP 打包链路，可与其后续实机验收合并进行。
