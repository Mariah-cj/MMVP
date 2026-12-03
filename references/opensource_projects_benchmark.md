# Singsing 开源生态调研报告：成熟项目复用与 4060 (8GB) 架构选型建议

> **调研背景**：在推进 Level 2+ 开发前，针对 Singsing（`RTX 4060 8GB VRAM` + 实测 `32GB 系统内存` + 日系治愈手绘翻唱 MV）的全链路技术模块进行开源生态摸底，避免重复造轮子，并提前规避 8GB 显存与动漫驱动的已知工程坑。

---

## 一、本机算力边界核定（调研前提）

| 硬件项 | 本机实测规格 | 对开源模型选型的直接影响 |
| :--- | :--- | :--- |
| **GPU** | `RTX 4060 Laptop GPU`（`8188 MiB` VRAM） | 可流畅跑 SDXL/Illustrious、Z-Image GGUF、LivePortrait、DepthFlow、480p 量化 I2V；禁止直接加载未量化 FP16 大型视频模型 |
| **系统内存** | `34.0 GB`（约 `32 GiB` RAM） | **满足 `FramePack` 与 `GGUF` 模型 CPU Offload 的 32GB 门槛**，可在低速卸载模式下跑通高阶视频生成而不崩溃 |

---

## 二、五大核心模块开源项目全景盘点

### 1. 整套 AI MV 流水线与分镜工作台（架构参考）

这类项目和 Singsing 的定位最接近，适合直接借鉴它们的**状态管理、可恢复分镜工作流、以及 ComfyUI API 调度范式**：

| 项目 | 技术栈与定位 | 最值得 Singsing 借鉴的设计 |
| :--- | :--- | :--- |
| **`Edakuban/VocaVid`** | Python `FastAPI` + `SQLite` + `faster-whisper` + `ComfyUI` 本地 MV 编排工具 | **“分镜卡片优先 + 断点续跑 + 单镜重抽锁定”**：支持单独重跑某句歌词对应的分镜、锁定已满意片段防止批量覆盖，以及自动裁出竖屏版本。 |
| **`tsondo/musicvision`** | 音频 + 歌词 + 角色参考图 → LLM 拆镜 → 本地渲染 → 导出 DaVinci XML/EDL 粗剪 | **帧连续性衔接（Sub-clip Chaining）**与“AI 自动粗剪 + 导出专业剪辑软件工程”的混合工作流思想。 |
| **`joaofernandes/comfystudio`** | 面向 ComfyUI 的桌面端多轨 AI 视频工作站 | 专门为 MV 设计的歌词轨/角色参考/代理缓存机制，以及将 ComfyUI Graph 桥接到多轨时间线编辑器的交互参考。 |
| **`HKUDS/ViMax`** | 多智能体（导演/编剧/制片人）长视频生成框架 | 多镜头角色一致性调度与结构化分镜 Schema 设计思路。 |

> **给 Singsing 的结论**：我们现有的 `project.json` 单一事实来源方向完全正确；进入 Level 5 做界面时，可直接复刻 `VocaVid` 的**“单镜锁定 + 局部重抽 + 断点恢复”**状态机。

---

### 2. Level 2：人声分离与中文唱歌歌词强制对齐（核心复用库）

唱歌和普通说话完全不同：**伴奏会严重干扰语音识别，长拖音/颤音极易让普通 ASR 时间戳漂移**。开源社区已形成标准三件套：

| 项目 | 核心能力 | 适用场景与定位 |
| :--- | :--- | :--- |
| **`nomadkaraoke/python-audio-separator`** | Python 封装版 UVR5（支持 MDX-Net / VR / Roformer / Demucs） | **直接集成**：从用户修好音的自拍视频中**临时剥离干净人声 `vocals.wav`** 喂给对齐器（成片仍 100% 保留用户原始高品质音轨，绝不劣化音质）。 |
| **`jianfch/stable-ts`** | 基于 Whisper 的稳定时间戳与强制对齐库 | **Level 2 首选主力**：支持传入用户提供的**准确中文歌词文本**做 `align()` 强制对齐（零错别字），配合 Demucs 与 Silero VAD 即可输出句级/词级精准时间轴。 |
| **`m-bain/whisperX`** | `faster-whisper` + VAD + `wav2vec2` 音素对齐 | 适合无现成歌词时的快速听写与词级时间定位。 |
| **`qiuqiao/SOFA`** *(及 `colstone/SOFA_AI`)* | **专门针对歌唱人声（Singing Voice）的强制对齐器** | **进阶精度备选**：比传统语音对齐工具（MFA）更懂长拖音与旋律断句，如果后续遇到《我记得》尾音拖长导致 `stable-ts` 词级偏移，可用 SOFA 做精校准。 |
| **`WEIFENG2333/VideoCaptioner`** | 卡卡字幕助手（开源中文桌面加字幕工具） | 可参考其长短句自动断句策略与中文 ASS/SRT 排版实践。 |

---

### 3. 支柱 4 & Level 4：实拍自拍 → 虚拟手绘人物同步视频（两条技术路线实测评估）

针对你提到的**“根据自拍视频替换/生成相框内的同步虚拟人物视频”**，目前开源界在 8GB 显存上有两条截然不同的成熟路径：

| 路线 | 代表开源项目 | 8GB (4060) 实操表现 | 关键优缺点与避坑点 |
| :--- | :--- | :--- | :--- |
| **路线 A：固定日系手绘头像 + 肖像驱动** *(MVP 首选)* | **`kijai/ComfyUI-LivePortraitKJ`**<br>**`warmshao/FasterLivePortrait`** *(ONNX/TensorRT 加速，显存更低、速度更快)* | **2~4GB 显存，极快（秒级~分钟级）**，与我们锁定的 `512×512 (1:1)` `prep-singer` 输出天生绝配 | **✅ 100% 不变脸、口型紧跟原自拍、帧间零闪烁**。<br>**⚠️ 调研发现的动漫脸必踩坑与解法**：<br>1. **别用 InsightFace 默认裁切**：动漫大眼小下巴会导致面部撕裂，应切换 `MediaPipe Cropper / BlazeFace`；<br>2. **压低驱动倍率**：把眨眼/张嘴 Retargeting 倍率调低至 `0.5~0.8`，防止动漫眼睛被拉变形；<br>3. **禁用写实人脸修复**：绝不能接 `GFPGAN/CodeFormer`，否则会把日系水彩脸“修成三次元油腻人脸”。 |
| **路线 B：视频转绘 / 角色替换（V2V Character Swap）** | **`kijai/ComfyUI-WanVideoWrapper`** + **Wan-Animate / VACE**<br>*(`ComfyUI-WanAnimatePreprocess`, `DWPose`, `SAM2`, `city96/ComfyUI-GGUF`)* | **可用 GGUF `Q4_K_M` / FP8 + `--lowvram` + 480p 分块在 8GB 跑通**，但单段耗时较长 | **✅ 支持连带手势、转头、打光一起整人替换**（比如弹吉他/大幅挥手镜头）；<br>**❌ 生成慢、易受原视频大幅晃动影响**，适合作为特殊镜头或高阶选项，不适合日常高频全片跑。 |

> **工程建议**：把我们 Level 1 刚建好的 `prep-singer`（`512×512` `1:1` 防抖裁剪）作为统一前置入口，**先优先接路线 A（`FasterLivePortrait` 或 `ComfyUI-LivePortraitKJ`）**跑通最快最稳日更闭环；同时在接口层预留路线 B（Wan-Animate / 外部视频模型）的直接回填支持。

---

### 4. Level 3 & Level 5：日系水彩出图、真 2.5D 景深视差与 8GB 轻量图生视频

| 环节 | 推荐开源项目 / 模型 | 为什么对 Singsing 价值极大 |
| :--- | :--- | :--- |
| **日系治愈水彩出图 (T2I)** | **Illustrious-XL / SDXL** + 水彩 LoRA<br>**`Z-Image-Turbo` / `Z-Anime Distill-8-Step` (GGUF)** + **`city96/ComfyUI-GGUF`**（配 Qwen3-4B 编码器） | SDXL/Illustrious 二次元水彩 LoRA 生态最成熟；2025-2026 新一代 **Z-Image 量化版**支持仅 4~8 步出图、极强自然语言理解，在 8GB 显存上几秒出一张高水彩质感原画。若需多镜角色一致可加 **`smthemex/ComfyUI_StoryDiffusion`**。 |
| **🔥 重大发现：真 2.5D 立体运镜替代平面推拉** | **`BrokenSource/DepthFlow`** *(Python 库 `pip install depthflow`)*<br>**`akatz-ai/ComfyUI-Depthflow-Nodes`** *(结合 `Depth Anything V2`)* | **强烈建议在 Level 3 直接引入！** 目前我们用的是 FFmpeg `zoompan`（纯平面缩放）。`DepthFlow` 用深度图 + GLSL 光线步进把**单张静态水彩原画直接变成带前后景分层视差、景深虚化（DOF）的 2.5D 立体动画**，8GB 显卡几乎秒级渲染、零抽卡崩坏，比平面 Ken Burns 高级一个维度！ |
| **高潮镜头轻量图生视频 (I2V)** | **`Lightricks/ComfyUI-LTXVideo`**<br>**`lllyasviel/FramePack`** *(+ `kijai/ComfyUI-FramePackWrapper`)*<br>**`city96/Wan2.1-I2V-14B-480P-gguf`** (`Q4_K_M`) | 专用于 Level 5 给副歌 2~3 个高潮镜头做真实水波/发丝/风吹动态：`LTX-Video` 轻快；`FramePack` 最低 6GB 显存可运行，配合本机 32GB 内存可稳定跑通（仅耗时较慢，约数分钟至二十余分钟/段）。 |

---

### 5. Level 5：剪映草稿直接导出（零逆向成本）

* **`GuanYixuan/pyJianYingDraft`**
  * **核心能力**：极高星标的纯 Python 剪映草稿生成库，已完整封装剪映 `draft_content.json` 多轨道（视频轨、音频轨、文本字幕轨、蒙版、滤镜、转场）读写。
  * **对 Singsing 的价值**：Level 5 的“最后一公里剪映草稿导出器”**完全不需要自己从头逆向剪映格式**，直接 `uv add pyJianYingDraft` 即可把我们的 `project.json` 映射为剪映专业版可直接打开精修的工程！

---

## 三、调研反哺 Singsing 后续开发路线（优化版行动建议）

结合这次调研，建议接下来的开发按**“最小代价换最高成片质感”**顺序推进：

1. **Level 2（下一步即可开干）**：引入 **`python-audio-separator`**（临时人声剥离）+ **`stable-ts`**（基于准确歌词强制对齐，必要时预留 **`SOFA`** 校准接口），把你的真实修音自拍视频 + 歌词变成零错字、按乐句切分的完整 `project.json`。
2. **并入“高回报插队升级”：`BrokenSource/DepthFlow` 2.5D 视差引擎**：在 Level 3 接入 ComfyUI 水彩生图的同时，让静态故事分镜从 FFmpeg 平面缩放升级为 **Depth Anything + DepthFlow 真 2.5D 景深视差运镜**，静态绘本直接具备动画电影纵深感。
3. **Level 3 & 4（ComfyUI 统一工作台落地）**：在 `D:\ML\ComfyUI` 部署便携版 + `ComfyUI-GGUF` + `ComfyUI-LivePortraitKJ`（或独立轻量 `FasterLivePortrait`），用我们的 `512×512` `prep-singer` 输出驱动你定稿的淡彩水彩虚拟形象（严守 **MediaPipe 裁切 + `0.5~0.8` 表情缩放 + 禁用写实人脸修复** 的动漫防变形黄金参数）。
4. **Level 5（收官）**：用 **`GuanYixuan/pyJianYingDraft`** 实现一键导出剪映草稿 + Gradio 单镜重抽界面 + 按需给副歌高潮挂载 `LTX-Video` / `FramePack` 动态魔法。
