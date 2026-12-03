# Plan：故事分镜视觉资产生产与锁定管理（story-visual-generation）

## 架构选型与理由
- **多后端统一调度 + 双环境算力隔离**：在 `engines/story.py` 中统一编排纯纸面空白开场直出、本机 RTX GPU Diffusers Worker（通过独立子进程调用 Conda `singsing-ml`，权重缓存至 `.ml/hf-cache`）、本地 ComfyUI HTTP 工作流及 `llm_policy` 白名单免费云端生图；在 `engines/i2v.py` 中独立实现按需动态短片生产（优先白名单 `cogvideox-flash`，失败 100% 安全回退至静态原画）。
- **硬锁保护机制**：无论是全量批量生图还是按镜重抽、按镜生成动态短片，均前置检查 `shot.locked`，一旦为真在批处理中跳过、在定向强抽中抛出 `ShotLockedError`（`ERR_SHOT_LOCKED`）。

## 模块划分（4 个子模块）
| 模块名 | 一句话职责 | 对外接口签名 | 依赖模块/外部组件 |
| :--- | :--- | :--- | :--- |
| `engines.story` | 统一生图调度（空白纸面直出/ComfyUI/Diffusers/云端）、参考图控制与锁镜硬保护 | `class ShotLockedError`; `class ComfyUIClient`; `generate_story_images(project_dir, *, backend, shot_id, force, ref_image, ...) -> StoryGenResult` | `llm_policy`, `render.assets`, `schemas`, `subprocess` |
| `engines.story_diffusers_worker` | 在 `singsing-ml` 内加载本地扩散管线与角色参考特征控制并导出高清静态原画 | `main() -> int`（独立 Worker 入口） | `.ml/hf-cache`, Conda `singsing-ml` |
| `engines.i2v` | 按需勾选生成动态短片，校验 `llm_policy` 视频白名单并在异常时自动静默回退静态原画 | `generate_i2v_clips(project_dir, *, shot_id, force, video_model) -> I2VGenResult` | `llm_policy`, `schemas`, `urllib.request` |
| `render.assets`（复用底图） | 为 `stage_center` 纯空白开场分镜直接生成温润无字水彩纸面底图 | `generate_blank_watercolor_backdrop(width, height, out_path, seed, ...) -> Path` | Pillow, NumPy |

## 关键数据流
- `Project.shots` + `ref_image` → 遍历目标未锁定分镜：若无歌词且 `stage_center` 则调用 `generate_blank_watercolor_backdrop` 直接出图；否则按所选后端经 `llm_policy`（云端）或 `singsing-ml` 子进程（本地）生成原画并记录随机种子 → 对已勾选动态模式的非空白未锁定镜头调用 `generate_i2v_clips` → 若超时/限流/离线则保留静态原画路径并写入回退状态 → 写回 `project.json`。

## 复用清单
- 复用 `llm_policy.py` 执行图像与视频双重模态免费白名单准入验证（`C-7`）。
- 复用 `render/assets.py` 中的空白水彩底图生成器，避免对空白开场镜浪费 GPU 算力。

## 风险与回退方案
| 风险点 | 触发条件 | 降级 / 回退方案 |
| :--- | :--- | :--- |
| 本地 GPU 生图显存溢出或权重拉取中断 | 多任务并发或 HuggingFace 直连超时 | 通过 Studio/CLI 单并发锁禁止共驻，Worker 自动回退镜像站并控制显存峰值 ≤ 7.2 GB |
| 误覆盖创作者手动精调满意的分镜 | 批量触发重绘或脚本重复执行 | 默认断点跳过已有资产，强制重绘也绝不改写 `locked=True` 镜头资产 |
| 云端免费图生视频限流或离线导致出片失败 | 并发受限或断网创作 | `generate_i2v_clips` 自动捕获异常并回退保留静态原画，记录告警而不中断后续 Render |

## 里程碑与收敛状态
- **M1（已完成主体管线与锁镜/回退单测）**：`engines/story.py`、`story_diffusers_worker.py`、`i2v.py` 已就位，ComfyUI 注入、锁镜与 I2V 失败回退单测已通过。
- **M2（收敛补测待完成）**：补充空白开场直出 `<= 2s` 基准断言及 `@pytest.mark.gpu` 标记的本地 Diffusers + 参考图控制 8 GB VRAM/P95 计时验收脚本。
