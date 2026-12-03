<!--
Sync Impact Report:
Version change: 1.0.0 -> 1.1.0 (MINOR: refined governance, security, paid-model opt-in, test split, and three-layer SDD enforcement)
Canonical source: .sdd/constitution.md
Modified clauses: C-3 (added AST test gate), C-6 (added Studio 127.0.0.1 loopback, upload validation, non-destructive Jianying export), C-7 (added explicit user opt-in paid override + usage/cost logging), C-10 (split daily offline CPU tests + architecture suite vs optional GPU marker), C-11 (unified .sdd/ as canonical directory and required backfill of plan.md/tasks.md), C-12 (encoded 3-layer enforcement + controlled exception rule)
Templates / enforcement synced: AGENTS.md, .agents/hooks.json, tests/test_architecture_constraints.py
-->
# 项目宪法：Singsing（治愈系手绘虚拟歌手 MV 创作系统）

> **权威同步说明**：本文件由 `.sdd/constitution.md` 同步至 GitHub Spec Kit 标准路径，供 `.agents/skills/speckit-*` 与全局 `sdd-workflow` 共同遵守；变更宪法条款时需同步更新两处并经人工确认。
> 总规则条数不超过 12 条；每条必须具备机器检查或 1 分钟人工判定标准。

## 技术栈与不可替换依赖
- **C-1**：核心业务工程必须使用 Python 3.10+（由 `uv` 管理主虚拟环境）、Pydantic v2 工程清单契约（`project.json`）与 FFmpeg 音视频处理引擎；重度 GPU 推理任务（虚拟人像驱动与本地生图）必须隔离运行于独立 Conda 虚拟环境 `singsing-ml`（模型代码与权重缓存归口至项目内 `.ml/` 忽略目录），严禁混装或修改用户既有 `aicode` 等 Conda 环境（判定：检查 `pyproject.toml`、`scripts/setup_ml_env.ps1`、独立 Worker 进程入口与既有 Conda 环境只读核验）。
- **C-2**：禁止引入未经批准的重型数据库/消息中间件或带付费遥测的闭源 SDK，且字幕与叠层渲染禁止依赖运行时联网拉取字体或素材（判定：核查 `pyproject.toml` 依赖清单与离线断网渲染测试）。

## 代码与分层规范
- **C-3**：源码必须按 `prep` / `audio` / `director` / `engines` / `render` / `export` / `studio` / `cli` 单向分层组织，阶段间及桌面 Web 工作台与底层引擎间仅通过 `project.json`（`schemas.py`）与正式服务函数交换状态，禁止 `prep / audio / director / engines / render / export` 等下层模块反向导入 `cli` 或 `studio`（判定：`tests/test_architecture_constraints.py` AST 静态导入图扫描）。
- **C-4**：所有可预期的输入校验、模型限流、依赖缺失或媒体异常必须抛出携带明确错误语义的结构化异常，并向用户输出包含阶段名与可执行修复提示的中文信息，禁止静默吞错或将未捕获裸堆栈作为正常交互输出（判定：单元测试异常分支覆盖与 CLI/Web 故障回归测试）。

## 安全与成本边界
- **C-5**：所有外部子进程调用（含音视频处理、推理 Worker）必须使用参数列表形式传参，严禁拼接未转义的 Shell 命令字符串或启用 `shell=True`（判定：`tests/test_architecture_constraints.py` AST 扫描 `shell=True` 命中数 = 0）。
- **C-6**：所有第三方 API Key、Token 与用户私密路径仅允许通过本地未追踪的 `.env` 或系统环境变量注入，严禁硬编码于源码/仓库或明文写入日志、错误回显、Web 接口响应与 `project.json`；Web Studio 默认且仅绑定 `127.0.0.1` 本机回环地址，限制上传文件后缀与体积并执行路径防穿越校验，剪映草稿导出仅对目标草稿目录执行非破坏性写入（判定：`tests/test_architecture_constraints.py` Secret/回环扫描与 Web 安全单测）。
- **C-7**：所有第三方云端大模型（覆盖文本、图像与视频三类模态）请求必须经由统一策略守卫入口 `llm_policy` 鉴权放行，默认开启严格免费白名单模式（`SINGSING_STRICT_FREE_MODELS=true`）；仅当用户在命令行或 Studio 界面显式授权确认付费切换时才允许放行非免费模型，且必须记录该次调用的模型名与估算消耗；禁止任何模块绕过 `llm_policy` 直接实例化或请求云端大模型客户端（判定：全仓调用入口 AST 审计与三模态策略单测）。

## 性能与质量硬指标
- **C-8**：在 8 GB 显存单卡消费级 GPU（以 RTX 4060 Laptop 8 GB 为基准）下，任意单阶段任务峰值显存占用 ≤ 7.2 GB 且通过全局单模型互斥锁禁止同时常驻两套重型推理模型；单张 1024×1024 本地分镜生图 P95 ≤ 25 秒，30 秒 1080×1920@30fps 成片合成总耗时 ≤ 45 秒（判定：基准计时脚本与显存峰值日志）。
- **C-9**：成片端到端音画同步与素材保真必须满足硬指标：成片时长与无损母带音频时长偏差 ≤ 0.05 秒，虚拟形象驱动视频与源视频总帧数误差 = 0 帧，音频原始采样率与声道数 100% 保持无二次劣化重采（判定：媒体元数据自动校验脚本）。

## 测试与 SDD 治理门槛
- **C-10**：核心业务模块（策略守卫、音频与歌词切镜对齐、工程数据契约、草稿导出、构图规划、Web 审阅台接口）单元测试覆盖率 ≥ 80%，日常提交前 CPU 离线测试集（含 `tests/test_architecture_constraints.py`）通过率必须为 100%，重度 GPU 推理测试以独立可选标签隔离执行（判定：`uv run --extra dev pytest` 与离线测试集报告）。
- **C-11**：统一以 `.sdd/<feature>/` 为现有各模块需求规格（`spec.md`）、架构方案（`plan.md`）与任务清单（`tasks.md`）唯一权威目录（`.specify/memory/constitution.md` 与本文件保持同步）；现有 `src/` 存量模块须按统一结构补齐 `plan.md` 与 `tasks.md`，且 `spec.md` 中每条 `AC-*` 必须至少对应 1 条自动化验收测试或确定性校验脚本（判定：`check_sdd_artifacts.py` 校验与 AC 映射核验）。
- **C-12**：实行 `AGENTS.md` + `pytest` 合规测试 + `.agents/hooks.json` 编辑门禁三层联防：任何新增外部命令、`schemas.py` 字段、对外契约变更、放宽 `AC-*` 阈值或正式功能演进，必须先修改 `spec.md`、`plan.md` 与 `tasks.md` 并经人工确认后方可执行；仅允许 `< 100` 行一次性临时脚本或纯视觉参数微调（不改动 `schemas`/CLI/Web API）快速试错，确定保留为正式能力前必须补齐 Spec 固化（判定：Git diff、Hook 拦截记录与 `.sdd/` 文档对照审查）。

## Governance
**Version**: 1.1.0 | **Canonical Source**: `.sdd/constitution.md` | **Synced**: 2026-12-02
