# Plan：AI 故事导演编剧与严格零误扣费守卫（ai-director-and-quota-guard）

## 架构选型与理由
- **统一三模态准入网关 + 多级离线兜底**：将文本、图像、视频三类云端模型的服务商识别、免费白名单校验与多候选回退链集中在底层无上层依赖模块 `llm_policy.py`；上层 `director/storyboard.py`、`engines/story.py`、`engines/i2v.py` 及 `studio/server.py` 必须经由该网关校验后才允许发出外部请求。
- **双轨导演设计**：有可用云端白名单模型时调用结构化 JSON 导演（自动清洗 `<think>` 思考包裹、注入全局角色卡、执行对侧避框构图与禁止词过滤）；所有云端通道受限或用户指定离线时，平滑回退至内置日系治愈水彩规则导演，保证任何情况下都不阻断 MV 生产。

## 模块划分（3 个子模块）
| 模块名 | 一句话职责 | 对外接口签名 | 依赖模块/外部组件 |
| :--- | :--- | :--- | :--- |
| `llm_policy` | 三模态免费白名单准入拦截、服务商检测与高可用候选目标解析 | `is_strict_free_mode() -> bool`; `validate_model_access(provider, model, *, modality) -> str`; `resolve_director_targets(...) -> list[LLMRouteTarget]` | 环境变量（`.env` / OS env），零业务层依赖 |
| `director.storyboard` | 结合歌词时间轴、角色外观卡与避框规则生成分镜剧本，支持锁定保护与离线规则兜底 | `direct_project_storyboard(project_dir, *, concept, character_card, offline, ...) -> DirectResult` | `llm_policy`, `schemas`, `urllib.request` |
| `cli` / `studio`（调用侧集成） | 对接用户显式付费切换授权开关与无密钥脱敏展示 | `free_models_cmd()`, `direct_cmd(...)`（CLI）及工作台状态端点 | `llm_policy`, `director.storyboard` |

## 关键数据流
- `Project.shots` + `character_card` → `resolve_director_targets` 生成白名单路由链 → 逐一经 `validate_model_access` 放行 → 调用云端接口（若限流/超时/JSON 损坏则顺延下一目标，全败转离线规则导演） → 跳过 `locked=True` 分镜与空白开场镜，为其余分镜注入英文角色外观锚点与对侧避框指令 → 清洗脱敏摘要后写回 `Project`。

## 复用清单
- 统一复用 `llm_policy.py`（宪法 `C-7`），供 `director`、`engines/story`、`engines/i2v` 与 `studio` 四处共享。
- 复用 `test_architecture_constraints.py::test_c7_cloud_clients_routed_via_llm_policy_and_strict_free_default` 防止任何新模块绕过守卫。

## 风险与回退方案
| 风险点 | 触发条件 | 降级 / 回退方案 |
| :--- | :--- | :--- |
| 误调收费模型或下架免费额度的旧模型 | 用户传入付费模型名或百炼图像/视频模型 | 默认 `SINGSING_STRICT_FREE_MODELS=true` 在网络调用前直接抛出 `FreeModelPolicyError`；仅 CLI/Studio 显式确认付费切换时才放行并记录模型与估算消耗 |
| 模型输出包含 `<think>` 标签或结构残缺 | 推理模型返回非纯 JSON 字符串 | `storyboard.py` 正则剥离思考块并校 Schema；解析仍失败则无缝切换下一目标或离线规则导演 |
| 错误堆栈或响应泄露 API Key | 第三方 HTTP 异常回显授权头 | 所有捕获异常均经脱敏处理且 `C-6` 单测扫描日志与接口返回绝不含原文 Key |

## 里程碑与收敛状态
- **M1（已完成核心实现与三模态验收）**：`llm_policy.py`、`director/storyboard.py` 及对应白名单/角色卡/避框/脱敏单测已全面通过。
- **M2（v1.1.0 宪法 `C-7` 增量待补齐）**：补齐 CLI/Studio 用户显式确认付费切换交互参数，以及非免费调用模型名与估算消耗审计记录落盘测试。
