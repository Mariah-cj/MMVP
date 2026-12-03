# Plan：Web 创作工作台（creation-studio-ui）

## 1. 总体架构
工作台（`studio/`）采用「空白首屏隔离工作区 + 单向四阶段门禁状态机 + 轻量单页前端」架构，严格遵循单向分层导入下层核心引擎（`schemas`、`config`、`prep`、`audio`、`director`、`engines`、`render`、`export`）：
- **工作区与样例隔离**：以活跃工作区（`.studio_workspace`）承载用户日常零起点创作；传入示例工程目录作为只读 `demo_source_dir`，通过全局「填充默认样例」开关安全载入或清空。
- **单向流水线状态机**：`PipelineState` 持久化于 `project.json`，将阶段一（构思与素材）、阶段二（虚拟歌手配置，纯实拍模式跳过）、阶段三（分镜审阅与编排）与阶段四（成片合成与草稿导出）严格串行锁定。
- **内建角色资产中心**：角色目录与 `characters.json` 元数据联合维护，向前端「角色设计」管理弹窗提供完整增删改查接口。

## 2. 模块与接口设计
| 模块 | 职责划分 | 核心接口签名（概要） |
| :--- | :--- | :--- |
| `schemas.py` & `config.py` | 四画幅预设（`9:16`/`16:9`/`3:4`/`4:3`）、空白工程工厂、四阶段状态机与编排模型 | `CANVAS_PRESETS`、`PipelineState`、`Project.create_blank()`、`Project.reorder_shots()` |
| `studio/server.py` | 空白/样例切换、音视频与歌词素材接入、阶段门禁校验、分镜/角色 CRUD、异步合成导出与防穿越安全守卫 | `create_app(..., start_blank=...)`、`/api/workspace/demo-mode`、`/api/materials/*`、`/api/pipeline/*`、`/api/shots*`、`/api/avatars*` |
| `studio/static/index.html` | 「翻唱视频工作台」顶栏与阶段指示、全局样例开关、三区两栏与四画幅试看、防截断分镜 CRUD 卡片流、内建「角色设计」与「全片编排」弹窗 | `toggleDemoMode()`、`saveStage1()`、`saveStage2()`、`saveStage3()`、`openCharacterModal()`、`renderShotsStream()` |
| `director/` & `engines/story.py` | 基于故事构思与歌词的从无到有分镜脚本生成、150~300 字中文扩写、四画幅生图尺寸映射与编排保留 | `expand_creative_prompt()`、`direct_project_storyboard()`、`generate_story_images()` |

## 3. 核心数据流
1. **空白首屏与样例开关流**：启动访问 → 默认载入空 `Project.create_blank()`（全部 4 阶段锁闭提示）→ 开启「填充默认样例」→ `POST /api/workspace/demo-mode {enabled:true}` 复制样例至活跃区并刷新；关闭则清空重置。
2. **从无到有单向流水线流**：步骤一上传视频/音频（自动抽取 `audio_master.wav` 与 1:1 `singer_1x1.mp4`）、输入歌词与构思 → `POST /api/pipeline/stage1/save` 自动切镜并调用 AI 导演生成初始分镜脚本，解锁步骤二 → 步骤二保存解锁步骤三 → 步骤三增删改/编排分镜并点击确认保存，解锁「一键合成预览」 → 渲染输出 `preview.mp4` 并自动处理 I2V 短片后解锁「导出剪辑草稿」。
3. **角色设计管理流**：点击顶栏「角色设计」弹出管理弹窗 → 新建/编辑/删除角色提交至 `/api/avatars*` → 刷新工程下拉供选择或自动生成初始手绘风头像。

## 4. 风险与缓解措施
- **存量测试兼容性**：仅在 `CLI studio` 默认入口传入 `start_blank=True`；直接构造 `create_app(proj_dir)`（默认 `start_blank=False`）自动根据既有工程数据推断阶段完成状态，保证存量测试零破坏。
- **纯文本歌词无硬件强制对齐兜底**：若用户仅粘贴歌词文本而未连接重型对齐环境，提供安全均匀时间轴切分兜底，确保阶段一保存始终顺畅完成。
- **预览切换比例与过时草稿风险**：切换画幅比例时后端自动重置 `stage4_rendered=False` 并锁定导出草稿，引导创作者重新合成后再导出一致比例草稿。
