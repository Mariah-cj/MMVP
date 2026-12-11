# Tasks：Web 创作工作台（creation-studio-ui）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `studio/server.py` 回环绑定门禁、敏感信息脱敏、异步任务状态表、素材流水线、四画幅与分镜/角色 CRUD 底座 | AC-3, AC-4, AC-5 | - | 8h | `uv run --no-sync pytest tests/test_architecture_constraints.py tests/test_studio_v3_upgrade.py`（已通过） |
| T2 | `[已收敛]` 在 `studio/server.py` 接入 `/api/agent/state`、`/api/agent/chat`、`/api/agent/confirm`、`/api/agent/reset` 并接入 `gpu_lock` 与样例/清空联动 | AC-1, AC-2, AC-4, AC-5 | T1 | 2h | `uv run --no-sync pytest tests/test_agent_orchestration.py tests/test_studio_v3_upgrade.py`（已通过） |
| T3 | `[已收敛]` 改版 `studio/static/index.html` 为「左对话流 + 右实时产物画布 + 默认折叠专业精修抽屉」，保留既有表单 ID 与四节点拍板交互 | AC-1, AC-2, AC-3, AC-4 | T2 | 4h | DOM 与 E2E 接口测试 + 本地工作台实机验证（已通过） |
| T4 | `[已收敛]` 全量跑通旧版回归与 Agent 新单测，重启本地工作台实机验收 | AC-1, AC-2, AC-3, AC-4, AC-5 | T3 | 2h | `uv run --no-sync pytest -m "not gpu" --cov=singsing --cov-report=term-missing`（41 passed） |
| T5 | `[已收敛]` 补充任务实时百分比与子阶段字段、全局异步按钮防重入禁用与进度回显、视觉画廊动态短片静音自动播放及双非遮挡布局一键切换 | AC-6 | T4 | 2h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py tests/test_agent_orchestration.py`（已通过） |
| T6 | `[已收敛]` 升级独立「虚拟人物工坊」标签页、成片区人物相框位置/缩放/偏移面板、全站按钮点击态与 Toast 反馈及剪映草稿另存为下载流 | AC-7 | T5 | 3h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T7 | `[待补齐]` 修复终态按钮恢复（仅恢复自身忙态禁用按钮，门禁/锁定态不受影响），并在对话区与视觉画廊接入单步撤销、动态短片补生成/重生成入口 | AC-8, AC-9 | T6 | 2h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py tests/test_agent_orchestration.py` |

## 拓扑顺序与可并行组
- 依赖顺序：`T2（Studio Agent 路由接入）→ T3（对话画布与折叠抽屉前端）→ T4（全量测试与实机启动）→ T7（终态恢复、单步撤销与动态短片补生成实机修复）`。
