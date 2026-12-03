# Singsing 项目开发约束（Spec-Driven Development 常驻规则）

本项目已启用 **SDD（Spec-Driven Development）三层联防约束**（`AGENTS.md` 规范 + `pytest` 静态合规测试 + `.agents/hooks.json` 编辑门禁），所有在本工作区运行的会话与子代理必须遵守以下规则：

1. **先读宪法与契约再动源码**
   - 修改 `src/` 代码前，必须先读取项目宪法（`.sdd/constitution.md` / `.specify/memory/constitution.md` v1.1.0）以及对应模块的契约（`.sdd/<feature>/spec.md`、`plan.md`、`tasks.md`）。
   - `.sdd/<feature>/` 为本项目所有特性 Spec/Plan/Tasks 的唯一权威目录；`.specify/memory/constitution.md` 须与 `.sdd/constitution.md` 保持严格同步。
2. **变更铁律：先改 Spec，再改 Plan/Tasks，最后改代码**
   - 凡涉及新增功能、`schemas.py`（`project.json`）字段变动、CLI/Studio 对外接口变更或 `AC-*` 性能/行为阈值调整，必须先更新 `spec.md`、`plan.md` 与 `tasks.md` 并经用户确认后才能修改 `src/` 代码。
   - 遇到既有 `spec.md` 与实际实现冲突时，停下来提出 Spec 补丁建议或使用 `speckit-converge` 对齐，禁止私自修改契约以迁就代码；存量 6 个模块已在 `.sdd/<feature>/` 补齐 `plan.md` 与 `tasks.md`（未完收敛测试项均登记在各自 `tasks.md`）。
3. **契约质量与分级测试门槛**
   - `spec.md` 只写 WHAT（做什么、做到哪算完、至少 3 条「不做什么」、量化 `AC-*` 验收标准），不得混入框架/表结构/文件路径等 HOW。
   - 验收测试必须从 `AC-*` 反推编写，核心模块保持 `≥ 80%` 覆盖率；每次改动提交前须跑通 CPU 离线全量单测、架构合规测试与覆盖率统计（`uv run --no-sync pytest -m "not gpu" --cov=singsing --cov-report=term-missing`），重度 GPU 用例通过 `-m gpu` 隔离执行。
4. **工程安全、成本与环境隔离红线（宪法 C-1 ~ C-9）**
   - **子进程与密钥（C-5 / C-6）**：严禁使用 `shell=True`；严禁硬编码、提交或向日志/API/`project.json` 回显 Key/Token/私人绝对路径。
   - **Web Studio 与剪映导出（C-6）**：`studio/server.py` 强制仅监听 `127.0.0.1` 回环地址，限制上传后缀/体积与防路径穿越；`export/jianying.py` 仅做非破坏性写入。
   - **大模型路由与付费授权（C-7）**：所有云端三模态调用必须经由 `llm_policy`，默认开启 `SINGSING_STRICT_FREE_MODELS=true`；仅当用户在 CLI 或 Studio 界面显式确认付费切换时才允许调用非免费模型，且必须记录模型名与估算消耗。
   - **GPU 与单向分层（C-1 / C-3 / C-8）**：重度 GPU 推理严格隔离于 Conda `singsing-ml` 与 `.ml/`，禁止修改 `aicode` 等既有环境，8 GB 显存峰值 `≤ 7.2 GB` 且保持全局单模型互斥；严禁下层模块反向导入 `cli` 或 `studio`。
5. **受控降级例外（允许快速验证的边界）**
   - 仅限 `< 100` 行的一次性临时脚本或纯视觉参数微调（且不修改 `schemas.py`、CLI 命令或 Web API 契约）可跳过重流程快速试错；一旦确定保留为正式能力，必须补齐 Spec 固化。
6. **三层联防与可用校验工具**
   - 架构与安全自动化校验：`uv run --extra dev pytest tests/test_architecture_constraints.py`
   - 产物格式校验：`python "$env:USERPROFILE/.agents/skills/sdd-workflow/scripts/check_sdd_artifacts.py" --constitution .sdd/constitution.md`
   - 可随时调用 `.agents/skills/speckit-*`（如 `/speckit-specify`、`/speckit-plan`、`/speckit-tasks`、`/speckit-converge`、`/speckit-implement`）。
