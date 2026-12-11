# Plan：四层治愈系 MV 合成渲染与外部剪辑草稿导出（mv-compositor-and-export）

## 架构选型与理由
- **双主体离线合成管线**：在 `render/` 中清晰划分静态资产预制（`assets.py`：纸纹、拍立得相框与旋转黑胶透明部件、顶部曲名胶囊、光尘视频、`stage_center` 羽化遮罩）、离线静态字体字幕生成（`subtitles.py`：高对比描边 + 非对称呼吸淡出 ASS 曲线）以及总控渲染（`compositor.py`：实现 `stage_center` 到拍立得内框连续缩放位移入框几何曲线、无光环融合与成片编码）。
- **透明复合单轨导出（`export/jianying.py`）**：导出剪映 4 轨草稿时调用 `render_singer_card_composite_mov` 将拍立得相框、旋转黑胶与同步歌手表演预先合并为带 Alpha 通道的 `.mov`（`rgba`）单条复合轨，并仅向指定导出目录执行非破坏性写入。

## 模块划分（4 个子模块）
| 模块名 | 一句话职责 | 对外接口签名 | 依赖模块/外部组件 |
| :--- | :--- | :--- | :--- |
| `render.assets` | 预制水彩纸纹、拍立得透明组件、顶部胶囊、光尘与无光环羽化遮罩 | `ensure_shared_textures(...)`; `generate_polaroid_layer_assets(...)`; `generate_stage_center_mask(...)` | Pillow, NumPy, `config.CanvasPreset` |
| `render.subtitles` | 生成离线静态字体 ASS 字幕，保证深色背景下高对比度与呼吸淡出 | `build_ass_subtitles(lyrics, preset, style, out_path) -> Path` | `schemas.LyricLine`, 本机静态字体（`C-2` 零联网） |
| `render.compositor` | 合成双主体视频流、计算入框连续转场几何及导出透明复合歌手轨 `.mov` | `compute_stage_transition_geometry(...) -> StageTransitionFrameState`; `render_singer_card_composite_mov(...) -> Path`; `render_project(...) -> Path` | `render.assets`, `render.subtitles`, FFmpeg 列表参数 |
| `export.jianying` | 非破坏性生成剪映四轨独立草稿及透明复合歌手 Track 2 清单 | `export_jianying_draft(project_dir, out_draft_dir, *, composite_frame, ...) -> JianyingExportResult` | `render.compositor`, `schemas.Project` |

## 关键数据流
- `Project`（画布/音频/歌词/分镜/歌手视频） → `ensure_shared_textures` 生成全局离线纹理与字幕 `.ass` → `compositor.render_project` 编排背景分镜溶解推拉、开场 `stage_center` 羽化融合及 `compute_stage_transition_geometry` 连续缩放位移入框曲线 → FFmpeg 无损合流原声输出 MP4；并行分支 `export_jianying_draft` 生成透明 `.mov` 复合素材与 4 轨草稿 JSON。

## 复用清单
- 复用 `config.py` 画布/拍立得安全区预设（`9:16` / `16:9`），确保所有图层坐标与剪映导出坐标 100% 同源。
- 严格遵循 `C-5` 与 `C-2`：所有 FFmpeg 调用采用参数列表、字幕与贴图 100% 离线渲染。

## 风险与回退方案
| 风险点 | 触发条件 | 降级 / 回退方案 |
| :--- | :--- | :--- |
| 成片或草稿与无损母带时长发生漂移 | 帧率整数化舍入或视频流微长于音频 | 合流阶段强制对齐音频流时长并做后置元数据校验，超 0.05s 抛出 `ERR_AV_SYNC_DRIFT` |
| `stage_center` 外环灰白光环或暗背景字幕不可读 | 纸面底图与暗角/高羽化叠乘、暗水面对比低 | 调整无光环遮罩曲线并强制 ASS 双层描边与淡出前 80% 高对比阈值 |
| 系统缺少首选商业静态字体 | 跨 Windows/Linux 环境差异 | 在 `subtitles.py` 内按序回退本机预装中文字体，全缺时明确报 `ERR_FONT_UNAVAILABLE` |

## 里程碑与收敛状态
- **M1（已完成核心合成与剪映复合导出）**：转场几何、字幕对比度校验、四轨剪映导出及透明 Alpha `.mov` 合并测试已在 `test_level3_to_5.py` 与 `test_v2_upgrades.py` 通过。
- **M2（收敛补测待完成）**：补充成片与无损母带时长差 `<= 0.05s` 元数据检验、`stage_center` 外环亮度差 `<= 6` 像素采样测试，以及 30 秒 1080×1920@30fps `<= 45s` 端到端渲染基准测试。
- **M3（交付封装补齐）**：剪映草稿 ZIP 打包时在既有草稿目录条目之外追加同级成片视频条目，成片缺失时保持原有草稿打包结果不变，满足 AC-10。
