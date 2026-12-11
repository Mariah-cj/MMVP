# Tasks：故事分镜视觉资产生产与锁定管理（story-visual-generation）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `engines/story.py` 空白开场直出分流、ComfyUI 注入、断点续跑与 `ShotLockedError` 锁定硬保护 | AC-1, AC-3 | - | 5h | `uv run --extra dev pytest tests/test_level3_to_5.py tests/test_v2_upgrades.py -k "comfyui or hard_lock"`（已通过） |
| T2 | `[已收敛]` 实现 `engines/story_diffusers_worker.py` 在 `singsing-ml` 内按主角参考图生成 1024 级原画（`.ml/hf-cache`） | AC-2 | T1 | 5h | Worker 已集成，待补充 `@pytest.mark.gpu` P95/显存峰值真机验证 |
| T3 | `[已收敛]` 实现 `engines/i2v.py` 按镜动态筛选、三模态视频白名单拦截与失败自动回退静态原画逻辑 | AC-4, AC-5 | T1 | 4h | `uv run --extra dev pytest tests/test_v2_upgrades.py -k "video_guard or i2v_fallback"`（已通过） |
| T4 | `[待补齐]` 在 `tests/test_level3_to_5.py` 或 `test_v2_upgrades.py` 新增空白 `stage_center` 纸面直出耗时 `<= 2s` 与尺寸精确校验用例 | AC-1 | T1 | 1h | `uv run --extra dev pytest -m "not gpu"` |
| T5 | `[待补齐]` 新增 `@pytest.mark.gpu` 本地生图基准测试验证参考图控制 P95 `<= 28s` 与峰值显存 `<= 7.2 GB` | AC-2 | T2 | 2h | `uv run --extra dev pytest -m gpu`（需 RTX 4060 与 `singsing-ml`） |
| T6 | `[已收敛]` 增强 `engines/i2v.py` 动态提示词自动合成逻辑（结合运镜与画面主体动词），并在 `director/storyboard.py` 同步生成镜头级运动提示词 | AC-6 | T3 | 1.5h | `uv run --no-sync pytest tests/test_v2_upgrades.py tests/test_agent_orchestration.py`（已通过） |

## 拓扑顺序与可并行组
- 核心代码：`T1 → T2`、`T1 → T3` 均已完成实现与 CPU 离线回归验证。
- 收敛补测并行组：`T4` 与 `T5` 可按纯 CPU / 本地 GPU 分开运行验证。
