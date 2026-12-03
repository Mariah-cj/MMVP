# Tasks：AI 故事导演编剧与严格零误扣费守卫（ai-director-and-quota-guard）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `llm_policy.py` 文本/图像/视频三模态白名单隔离与严格免费准入拦截 | AC-1 | - | 4h | `uv run --extra dev pytest tests/test_level3_to_5.py tests/test_v2_upgrades.py tests/test_architecture_constraints.py -k "policy or c7"`（已通过） |
| T2 | `[已收敛]` 实现 `director/storyboard.py` 多模型降级链、`<think>` 清洗、离线导演兜底、角色外观卡注入与对侧避框规则 | AC-2, AC-3, AC-4 | T1 | 6h | `uv run --extra dev pytest tests/test_level3_to_5.py tests/test_v2_upgrades.py -k "director"`（已通过） |
| T3 | `[已收敛]` 全仓秘钥脱敏保护与 AST 合规扫描防止 `llm_policy` 绕过或日志泄密 | AC-5 | T1, T2 | 2h | `uv run --extra dev pytest tests/test_architecture_constraints.py tests/test_v2_upgrades.py -k "secret or c6"`（已通过） |
| T4 | `[待补齐]` 按宪法 v1.1.0 `C-7` 补充用户显式确认付费切换时的授权留痕及调用模型名/估算消耗日志字段（不默认放开免费守卫） | AC-1, AC-5 | T1 | 3h | 先经 `/speckit-specify` 增补契约后再落代码与单测 |
| T5 | `[已收敛]` 移除 `Project.character_card_en` 依赖改为中文自动派生英文锚点，新增 `expand_creative_prompt`（150~300 字）与 `translate_zh_to_prompt_en`，并在导演/重抽时应用与保留编排覆写 | AC-3, AC-6 | T2 | 2h | `uv run --no-sync pytest tests/test_v2_upgrades.py tests/test_studio_v3_upgrade.py`（已通过） |

## 拓扑顺序与可并行组
- 现有主体：`T1 → T2 → T3` 已全部实现并通过离线全量校验。
- 增量演进：`T4` 为 v1.1.0 宪法新增显式付费授权记账需求，需按先 Spec 后代码顺序另行开展。
