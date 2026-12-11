# Tasks：歌手素材预处理与虚拟形象驱动（singer-prep-and-avatar）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `prep/singer.py`（`probe_video`、`prepare_singer_clip`）与无损音频分离调用 | AC-1, AC-5 | - | 4h | 已实现；待在 `tests/` 补充纯音频元数据 `<= 0.02s` 偏差断言 |
| T2 | `[已收敛]` 实现 `engines/liveportrait.py` 默认早期猪猪侠头像查找、`LivePortraitOptions` 参数映射与 `singsing-ml` 子进程调度 | AC-3, AC-5 | T1 | 4h | `uv run --extra dev pytest tests/test_level2_audio.py tests/test_v2_upgrades.py -k "liveportrait or default_avatar"`（已通过） |
| T3 | `[已收敛]` 实现 `engines/liveportrait_worker.py` 在 `singsing-ml` 内的推理与零丢帧对齐校验 | AC-2, AC-4 | T2 | 5h | Worker 源码已就位；需补 `@pytest.mark.gpu` 真卡校验脚本 |
| T4 | `[待补齐]` 编写离线单测覆盖 `AC-1` 音频元数据零劣化与 `AC-5` 损坏素材/无人脸 `<= 5s` 中文错误分支（`ERR_MEDIA_UNREADABLE` / `ERR_NO_FACE_DETECTED`） | AC-1, AC-5 | T1 | 2h | `uv run --extra dev pytest -m "not gpu"` |
| T5 | `[待补齐]` 新增 `@pytest.mark.gpu` 验收脚本校验 `AC-2`（总帧数误差 = 0）与 `AC-4`（30s 稳像 `<= 15s`、峰值显存 `<= 7.2 GB`） | AC-2, AC-4 | T3 | 3h | `uv run --extra dev pytest -m gpu`（需 `singsing-ml` 与 RTX 4060） |
| T6 | `[已收敛]` 联动工作台实现 `virtual_module_enabled=false` 时虚拟驱动拦截（`ERR_VIRTUAL_MODULE_DISABLED`）与 `assets/avatars/` 人物资产枚举 | AC-6 | T2 | 1h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T7 | `[已收敛]` 专项调优 `liveportrait_worker.py` 与 `liveportrait.py`：新增紧裁切驱动帧自适应扩边防漏检、表情生动幅度/眨眼幅度四项精细控制及左右同屏同步对比预览输出 | AC-7 | T3, T6 | 2h | `uv run --no-sync pytest tests/test_level2_audio.py tests/test_studio_v3_upgrade.py` + 实机 122/122 帧 100% 检出率核验通过 |

## 拓扑顺序与可并行组
- 核心代码：`T1 → T2 → T3`（均已完成主体开发）
- 收敛补测并行组：`T4`（CPU 离线单测）与 `T5`（GPU 基准验收测试）互不阻塞，可并行推进。
