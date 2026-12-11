# Tasks：翻唱 MV 自主导演 Agent 编排引擎（agent-orchestration）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `agent/events.py`（JSONL 事件与 C-7 成本账本、断点扫描、快照保存）与 `agent/session.py`（四节点状态与提案模型） | AC-2, AC-5, AC-6, AC-7 | - | 2h | `uv run --no-sync pytest tests/test_agent_orchestration.py`（已通过） |
| T2 | `[已收敛]` 实现 `agent/analyzer.py` 与 `agent/planner.py`（素材感知、`llm_policy` 路由提案生成、一期两类自然语言局部改片解析与离线兜底） | AC-1, AC-4, AC-6 | T1 | 3h | `uv run --no-sync pytest tests/test_agent_orchestration.py`（已通过） |
| T3 | `[已收敛]` 实现 `agent/critic.py`（歌词对齐率 `<0.85` 重试上限 `<=2`、分镜/视觉/音画 `<=0.05s` 物理量验收及 `VisionCriticHook` 扩展槽） | AC-3 | T1 | 2h | `uv run --no-sync pytest tests/test_agent_orchestration.py`（已通过） |
| T4 | `[已收敛]` 实现 `agent/orchestrator.py`（`run_autonomous` 全链路/断点续跑/温和降级 + 四节点对话与确认状态机）与 CLI `singsing agent run` | AC-1, AC-2, AC-3, AC-4, AC-5, AC-6 | T2, T3 | 4h | `uv run --no-sync pytest tests/test_agent_orchestration.py tests/test_architecture_constraints.py`（已通过） |
| T5 | `[已收敛]` 更新 `test_architecture_constraints.py` 纳入 `agent` 单向分层检测，编写 `test_agent_orchestration.py` 覆盖断网错 Key/续跑/Critic/局部改片/四节点 | AC-1, AC-2, AC-3, AC-4, AC-5, AC-6, AC-7 | T4 | 2h | `uv run --no-sync pytest -m "not gpu" --cov=singsing --cov-report=term-missing`（41 passed） |
| T6 | `[已收敛]` 提案 Prompt 完整注入歌词全文、分镜去重与 Critic 雷同检测，并在虚拟模式自动基于选定角色立绘（含宽幅/全身智能裁切）执行驱动与进度上报 | AC-8, AC-9 | T5 | 2h | `uv run --no-sync pytest tests/test_agent_orchestration.py tests/test_studio_v3_upgrade.py`（已通过） |
| T7 | `[待补齐]` 实现 `undo_checkpoint()` 单步拍板回退（快照恢复 + 待确认状态 + 事件账本）及 Studio `POST /api/agent/undo` 接入 | AC-10 | T6 | 2h | `uv run --no-sync pytest tests/test_agent_orchestration.py tests/test_studio_v3_upgrade.py` |

## 拓扑顺序与可并行组
- 核心顺序：`T1（账本与会话模型）→ T2（感知与规划）+ T3（物理量 Critic，可并行）→ T4（总控与 CLI）→ T5（全量测试与合规校验）→ T7（单步撤销与 Studio 接入）`。
