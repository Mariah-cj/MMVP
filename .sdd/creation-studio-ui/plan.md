# Plan：Web 创作工作台（creation-studio-ui）

## 1. 总体架构
工作台（`studio/`）升级为「左对话画布 + 右实时产物 + 默认折叠专业精修抽屉」双视图壳层，单向复用 `singsing.agent.AgentOrchestrator` 与现有下层核心引擎：
- **主入口极简化**：首屏展示 AI 导演对话流与四节点进度条，创作者只需上传素材、输入想法、在 4 个检查点点击确认或对话改片。
- **专业精修折叠兼容**：既有四阶段表单、分镜 CRUD、全片编排与角色设计弹窗完整保留在可展开的 `#proStudioDrawer` 抽屉及模态框内，与 Agent 共用一份 `project.json` 实现双向同步。

## 2. 模块与接口设计
| 模块 | 职责划分 | 核心接口签名（概要） |
| :--- | :--- | :--- |
| `studio/server.py` | 暴露 Agent 会话/对话/确认/撤销/重置接口、保持全部精修表单/素材/CRUD 接口与单 GPU 互斥锁 | `GET /api/agent/state`、`POST /api/agent/chat`、`POST /api/agent/confirm`、`POST /api/agent/undo`、`POST /api/agent/reset` |
| `studio/static/index.html` | 左对话流+拍板卡片、右实时四画幅画布、顶栏四节点进度条、默认折叠专业精修抽屉与弹窗 | `sendAgentChat()`、`confirmAgentStep()`、`toggleProDrawer()`、`loadAgentAndProject()` |
| `agent/orchestrator.py` | 执行素材感知、提案生成、Intent-to-Patch 局部改片、四节点状态推进与单步撤销回退 | `AgentOrchestrator.handle_chat()`、`confirm_checkpoint()`、`undo_checkpoint()`、`get_state()` |

## 3. 核心数据流
1. **对话与拍板主流程**：上传音视频/歌词 → 左栏发送一句话想法 → `POST /api/agent/chat` 生成提案卡（`checkpoint=proposal`）→ 用户点击「确认进入下一步」→ `POST /api/agent/confirm` 推进 `storyboard → visuals → final`（视觉与合成环节走 `_launch_gpu_task` 互斥任务队列并由前端轮询刷新）。
2. **局部改片与精修联动流**：用户在对话中提出单镜改文案或段落改运镜 → `handle_chat` 更新 `project.json` / `OrchestrationConfig` 并仅重抽受影响未锁镜 → 右侧画布与精修抽屉立即同步最新数据。

## 4. 风险与缓解措施
- **已有 UI/API 回归测试兼容性**：保留全部既有 DOM 关键元素 ID（在折叠精修抽屉内）与全部后端 `/api/pipeline/*`、`/api/shots*`、`/api/avatars*`、`/api/actions/*` 接口契约不变，确保既有 37 项单测零破坏。
- **异步确认任务状态同步**：`POST /api/agent/confirm` 在执行 `visuals`/`final` 等重任务时纳入 `gpu_lock` 并同步刷新 `task_state` 与 `pipeline_state`，防止并发冲突。
- **按钮状态与版本回退**：`syncBusyButtons` 仅标记并恢复自身忙态禁用的 `[data-async-btn]`，终态恢复不触碰门禁与分镜锁定态；`undo_checkpoint()` 基于 `.agent_snapshots/` 将 `final`/`visuals` 精确回退一拍并恢复待确认，重任务与动态短片补生成统一走既有 `gpu_lock` 队列。
