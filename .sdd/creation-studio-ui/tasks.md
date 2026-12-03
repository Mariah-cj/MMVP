# Tasks：Web 创作工作台（creation-studio-ui）

| 编号 | 任务描述 | 对应 AC | 前置依赖 | 预估耗时 | 状态与验证方式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T1 | `[已收敛]` 实现 `studio/server.py` 回环绑定门禁、敏感信息脱敏、异步任务状态表与上传防路径穿越底座 | AC-7 | - | 5h | `uv run --no-sync pytest tests/test_architecture_constraints.py tests/test_studio_v3_upgrade.py` |
| T2 | `[已收敛]` 扩展 `config.py` 四画幅预设（`9:16`/`16:9`/`3:4`/`4:3`）、`schemas.py` `PipelineState`/`Project.create_blank()` 及 `engines/story.py`/`cli.py` 默认空白启动 | AC-1, AC-3, AC-4 | T1 | 2h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T3 | `[已收敛]` 升级 `studio/server.py` 空白工作区与 `/api/workspace/demo-mode`、`/api/materials/*` 素材接入、单向四阶段门禁、分镜完整 CRUD 与角色设计 CRUD | AC-1, AC-2, AC-4, AC-5, AC-6, AC-7 | T2 | 4h | `uv run --no-sync pytest tests/test_studio_v3_upgrade.py`（已通过） |
| T4 | `[已收敛]` 重构 `studio/static/index.html`：纯净顶栏「翻唱视频工作台」+ 样例开关、三板块按钮精简与锁态引导、四画幅预览、防截断卡片流与内建「角色设计」CRUD 弹窗 | AC-1, AC-2, AC-3, AC-4, AC-5, AC-6 | T3 | 4h | DOM 与行为单测 + 启动工作台实机验证（已通过） |
| T5 | `[已收敛]` 补齐第二批工作台全部单测（空白首屏、样例开关、素材上传、四画幅、门禁拦截、分镜与角色 CRUD）并全量跑通 | AC-1, AC-2, AC-3, AC-4, AC-5, AC-6, AC-7 | T4 | 2h | `uv run --no-sync pytest -m "not gpu" --cov=singsing --cov-report=term-missing`（37 passed） |

## 拓扑顺序与可并行组
- 本批次升级严格按 `T2（四画幅与阶段模型）→ T3（后端接口与门禁）→ T4（前端三板块重构与弹窗）→ T5（全量回归测试与重启实机验证）` 顺序推进。
