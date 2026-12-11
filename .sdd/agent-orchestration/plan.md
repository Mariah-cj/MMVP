# Plan：翻唱 MV 自主导演 Agent 编排引擎（agent-orchestration）

## 1. 总体架构
采用「外交互拍板 + 内可靠自愈」双回路原生架构，在现有 6 层确定性音视频工具箱上方叠加 `singsing/agent/` 调度大脑：
- **外回路（Human-in-the-Loop）**：围绕 `AgentCheckpoint`（`idle → proposal → storyboard → visuals → final`）运行，在 4 个关键产出节点暂停等待创作者确认或自然语言局部改片（Intent-to-Patch），并与工作台「专业精修抽屉」共享 `project.json`。
- **内回路（Autonomous Loop）**：由 `analyzer → planner → executor → critic` 构成闭环；每步通过 `EventLedger` 追加写入 `agent_events.jsonl`，受物理量 `critic` 校验（最多重试 2 次 + 既定降级链兜底），支持 `resume=True` 跳过已完成步骤。

## 2. 模块与接口设计
| 模块 | 职责划分 | 核心接口签名（概要） |
| :--- | :--- | :--- |
| `agent/events.py` & `agent/session.py` | JSONL 事件与 C-7 消耗账本、`project.json` 快照、四节点会话状态持久化 | `EventLedger.record()`、`completed_steps()`、`cost_summary()`、`AgentSession`、`DirectorProposal` |
| `agent/analyzer.py` & `agent/planner.py` | 素材能量与歌词倾向感知、经 `llm_policy` 生成导演提案与一期局部改片补丁解析 | `analyze_project_materials()`、`generate_director_proposal()`、`parse_localized_edit_intent()` |
| `agent/critic.py` | 可复算物理量验收（对齐率、分镜完整、画面可读、音画同步 `<= 0.05s`）与多模态扩展插槽 | `VisionCriticHook`、`evaluate_lyrics_alignment()`、`evaluate_storyboard()`、`evaluate_visuals()`、`evaluate_final_render()` |
| `agent/orchestrator.py` | 自主调度器：`run_autonomous`（CLI 全链路与断点续跑）、四节点对话拍板闭环与单步撤销 | `AgentOrchestrator.run_autonomous()`、`handle_chat()`、`confirm_checkpoint()`、`undo_checkpoint()`、`reset_session()` |

## 3. 核心数据流
1. **CLI 全自动与断点续跑流**：`singsing agent run <dir>` → `AgentOrchestrator.run_autonomous` 依次调度 `analyze → prepare/align → split/direct → visuals → render → export`，每步前查 `EventLedger.completed_steps()` 跳过已完成项，每步后由 `critic` 判 PASS/RETRY（最多 2 次）/DEGRADE 并写 JSONL 账本。
2. **Web 对话流与局部改片流**：创作者提交素材与意图 → `handle_chat` 生成 `DirectorProposal` 并进入 `proposal` 节点 → 点击确认 `confirm_checkpoint` 推进至 `storyboard` → 对话下发单镜画面修改或段落运镜规则 → `parse_localized_edit_intent` 生成增量补丁写入 `project.json`/`OrchestrationConfig` 并仅重抽目标未锁分镜 → 继续确认完成 `visuals` 与 `final` 合成导出。
3. **单步撤销流**：`undo_checkpoint` 校验当前 `final`/`visuals` 节点 → 从 `.agent_snapshots/` 取最近一次拍板前快照恢复 `project.json` → 回退 `AgentCheckpoint` 一拍并置 `pending_confirmation=True` → 追加 `undo` 事件到 `agent_events.jsonl`，前端回到对应拍板卡片；不覆盖全新会话重置语义。

## 4. 风险与缓解措施
- **离线/错 Key 阻塞或超时风险**：云端提案与意图解析默认设置超时阈值并捕获异常与错误密钥，立即降级至本地确定性规划规则与内置水彩底图，确保全链路永不卡死。
- **8 GB 显存并发溢出风险**：Web 侧所有涉及生图、重抽、合成的 Agent 推进动作统一复用 `studio/server.py` 的单并发 `gpu_lock` 串行执行。
- **双写覆盖手工改动风险**：Agent 会话状态与项目主体分离存储（`agent_session.json` vs `project.json`），且所有编排与分镜更新强制经过 `shot.locked` 与 `OrchestrationConfig` 校验。
