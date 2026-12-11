# RTX 4060 8GB 本地「音乐生成 AI 视频」项目调研

> 调研日期：2026-12-11 ｜ 目标机器：NVIDIA GeForce RTX 4060 Laptop GPU（8188 MiB，驱动 617.42，compute_cap 8.9）+ 31.7GB RAM + Windows
> 取证口径：官方 README/论文/文档（P0）、GitHub API 元数据、独立第三方 8GB 真机实测（P1）、社区评测（P2）。核心结论均做 ≥3 来源交叉验证；冲突结论并列呈现。
> 取证通道：exa MCP（web_search_exa / web_fetch_exa）、pwsh Invoke-WebRequest / Invoke-RestMethod、GitHub REST API。DSH 自带 web_search 因 HTTP 402 余额不足全程未采信。

---

## 0. 一句话结论

**没有「端到端全片成片 + 8GB 官方验证 + 最强画质」三者兼得的单一赢家。**

- 严格按「上传一首音乐 → 自动出完整 MV」口径：**OlaProeis/Glitchframe** 是唯一同时满足端到端全片、Windows 原生、歌词/节拍同步、SDXL 生成画面、反应式 shader、NVENC 的扩散方案（MIT / 39 stars）。代价：官方无 8GB 数字、文档面向 12–24GB 卡、全片 1–2+ 小时。
- 按「8GB 实机验证 + 音乐同步精度」口径：**kimmel68/stable-react**（官方 badge VRAM 8GB，Win11 + RTX 3070 Ti 8GB + 32GB RAM 实测），但必须给一张源图/一段视频，长度仅 2–60s，★0 无社区验证。
- **效果上限最高的组合不是单个项目，而是流水线**：音乐侧 **ACE-Step 1.5（2B turbo，官方 6–8GB Tier 3）** → 画面/切镜 **Glitchframe 或 ComfyUI（Yvann-Nodes / comfyui-musicvideo）** → 高潮镜头 **Wan 2.2 TI2V-5B GGUF** 或 **LTX-2.5 GGUF**（自带同步音画）→ ConcatenateVideo mux 原曲。

---

## 1. 问题口径与本机硬边界

「音乐生成 AI 视频项目」有两种读法，本报告按**「由音乐驱动、生成音乐视频（MV）的本地开源项目」**为主口径，并把「音乐生成模型」「8GB 视频生成模型」作为流水线组件一并评估。

本机实测边界（pwsh + nvidia-smi）：

| 项 | 值 | 影响 |
|---|---|---|
| GPU | RTX 4060 Laptop，8188 MiB，compute_cap 8.9 | 可跑 SDXL/Illustrious、Z-Image GGUF、LivePortrait、量化 5B 级 I2V；未量化 FP16 大模型禁直接加载 |
| RAM | 31.71GB（≈32 GiB） | 满足 GGUF CPU offload 的 32GB 门槛，但 LTX-2.5 类会把 RAM 顶到 31.9GB |
| 磁盘 | C: 219.90GB 空 / D: 570.30GB 空 | 36–63GB 级权重不构成瓶颈 |
| 既有环境 | conda envs: base/aicode/nndl/seedvr2/singsing-ml/upscale/vs；`singsing-ml` 约 7.7GB；`.ml/FasterLivePortrait` 已就位 | 与宪法 C-1「重度 GPU 隔离于 singsing-ml」一致 |
| 项目约束 | `.sdd/constitution.md` C-8：8GB 单卡任意单阶段峰值 ≤7.2GB 且全局单模型互斥 | **比「能跑」更严**：下文峰值 7.8–8.0GB 的实测属于越界，需降分辨率/offload |

本机 `D:\Py\singsing\README.md:3` 原文："面向个人电脑（RTX 4060 8G 显存）打造的翻唱短视频创作工具"——**本机既有项目本身就是 4060 8G 目标的 MV 工具**，见 §9。

---

## 2. 结论矩阵（按口径分冠军）

| 口径 | 冠军 | 关键证据 | 主要代价 |
|---|---|---|---|
| 上传一首歌 → 完整 MV | **Glitchframe** | MIT/Windows CLI 指南/Pinokio 一键/WhisperX 词级歌词/SDXL 关键帧/RIFE/GLSL/NVENC/full-length mp4 | 8GB 未验证、1–2+ 小时单线程、歌词匹配"不可靠" |
| 8GB 官方验证 + 同步精度 | **stable-react** | 官方 "VRAM 8 GB"、"Tested on Windows 11, RTX 3070 Ti (8 GB), 32 GB RAM"；onset ±40ms/3ms 分辨率、画面在 onset 后 7–13ms 变化 | 需源图/视频；2–60s；★0 |
| 音乐（歌曲）生成质量 + 8GB 官方档 | **ACE-Step 1.5 2B turbo** | 官方 GPU_COMPATIBILITY Tier 3（6–8GB）= 0.6B LM + `pt` + INT8 + CPU/DiT offload；MIT；15762 stars；Windows 便携包 | 中文咬字需重试/大 batch 挑优；自评榜与 WildSongBench 冲突 |
| 8GB 视频画质（无音频） | **Wan 2.2 TI2V-5B**（Q8_0 / fp16 + fp8 T5 + wan2.2_vae） | 官方 "should fit well on 8GB vram"；3070Ti 8GB/Linux 峰值 7124–7686MiB；4060 8GB/Win 端到端实测；Apache-2.0 | 完全无音频；5s@1280×704 约 10min |
| 8GB 自带同步音画 | **LTX-2.5 GGUF UD-Q2_K_XL** | 2080 SUPER 8GB + 32GB RAM + Win11 12 次运行 0 OOM/0 黑屏；768×512 4s 约 5.5min | 官方要求 32GB VRAM（越界跑法）；36GB 下载；Gemma4 12B 编码器 24.46GB 常驻 RAM |
| 8GB 原生音频条件化 | **MiniMax H3 / FreeVideo** | 3060Ti 8GB 17 任务无 OOM、峰值 6.4–7.9GB；FreeVideo 官方 "as little as 8 GB of VRAM and 16 GB of RAM"；4060 8GB 社区 146 条实测 | ≈51GB 权重；Community License 含地域/商用限制 |

---

## 3. 端到端 MV 项目候选（严格口径）

### 3.1 首选：OlaProeis/Glitchframe
- **元数据**（GitHub API，2026-12-11）：MIT，★39，2026-04-26 建库，2026-05-18 最后 push，Python。
- **全链路**：上传曲目 → 波形/beat/onset/spectrum 分析 + 可选 Demucs 人声分轨 → WhisperX 逐词时间戳 + 粘贴歌词对齐 + 可视化逐词时间轴编辑 + 导出 .srt → SDXL 关键帧静帧（约每 8 秒一张，时间轴可改 timing/逐段 prompt/重生成/替换/裁切）→ 可选 RIFE 光流 morph（首次约 24MB 权重）→ Ken Burns 默认开 → GLSL 反应式 shader → Skia 动态排版/歌词预览条 → 逐镜后期特效（screen shake/色差/scanline tear/block glitch/fade）→ ffmpeg NVENC 全长 mp4 + thumbnail.png + metadata.txt + 10 秒（最响窗口）预览。
- **安装**：Python 3.11+、ffmpeg 在 PATH、NVIDIA GPU+CUDA 推荐；Pinokio 一键（torch.js 装 cu128 / torch 2.7.0）或 `python -m app`（Gradio 127.0.0.1:7860）；有专门 `docs/guides/getting-started-windows.md`。Windows 已知坑：cudnn_ops_infer64_8.dll、[WinError 1314] 符号链接权限（`HF_HUB_DISABLE_SYMLINKS=1`）、WhisperX 会把 CUDA torch 换成 CPU 版需从 cu124 索引重装。
- **官方耗时**："Rendering is effectively single-threaded … Full videos often take on the order of 1–2+ hours"；UI 示例 "Compositing 1843/4923 (37.4%) - 1.23 fps - ETA 41m42s"。
- **8GB 风险（必须明示）**：无任何官方 8GB 数字。`docs/technical/background-stills.md` 写 "so peak VRAM stays bounded on 12–24 GB cards"；`docs/technical/gpu-memory.md` 写用户 24GB 卡会被推到饱和，并给出 demucs ≈1GB / WhisperX ≈3–3.5GB / SDXL FP16 4–5GB。8GB 可行的推断依据仅是阶段间 `release_cuda_memory`/`move_to_cpu` 逐级释放、SDXL 逐张生成（batch=1）、OOM 时提示降低分辨率。**建议先关 RIFE、降生成与输出分辨率、跑 10s preview 验证。**
- **官方局限**：关键帧数量由分析固定；"Vocal / lyrics matching can be unreliable"、不能假定完美 lip-sync；UI 仍在打磨。GitHub issues 仅 1 条，无 VRAM 报告、无独立第三方 4060 复现。

### 3.2 8GB 实机验证：kimmel68/stable-react
- MIT（节点包 comfyui_dmk 为 GPL-3.0），★0，2026-10-29。官方 "VRAM 8 GB"、"Everything runs locally on an 8 GB GPU through ComfyUI and the Comfy SDK"、"Tested on Windows 11, RTX 3070 Ti (8 GB VRAM), 32 GB RAM"。
- **同步机制全批最强**：4/4 拍语法（count1=zoom push + world change，2=blur snap back，3=source pull back，4=transformation impulse）；beats refined to actual onset（±40ms 窗口、3ms 分辨率）；"picture changes 7–13 ms after the onset, never before it"；78% 变换落在拍帧（Flux Hybrid 100%）；boiling 14.9→3.3。
- **画质栈**：SD1.5 DreamShaper 8 + depth ControlNet + Depth-Anything-V2-Small + RAFT 光流 + DMK Reference Attention；可选 FLUX.1 Kontext [dev] fp8 混合（非商用许可）；512/640/768。
- **官方实测（Win11 + 3070Ti 8GB + 32GB RAM）**：10s@512 SD1.5 ≈5min、Flux Hybrid 每拍 ≈15min；15s@768 SD1.5 12–17min、Flux Hybrid 21–32min（≈35s/Flux image）。
- **局限**：必须提供一张图或一段视频作源（不是纯"上传音乐"）；UI 长度 2–60s（默认 10s）；★0 无社区验证；Flux 权重非商用。

### 3.3 其他真·「一首歌→成片」候选（各有硬伤）

| 项目 | 元数据 | 做法 | 硬伤 |
|---|---|---|---|
| damdavid/music-video-maker | MIT ★1，2026-11-29 | MP3+歌词+描述 → Demucs/Whisper/stable-ts 逐词精修 + 波形编辑器 + .lrc；Claude 做 per-section style plan；Remotion 确定性渲染，16:9/9:16/1:1 + 15s 预览 | 画面"generated entirely in code"（程序化平面插画，无扩散质感）；依赖付费 Anthropic API；macOS 导向 |
| ianbnet/song-to-video | ★0，2026-01-18，非商用 Source Available | Whisper → Ollama llama3.1:8b 规划 → Librosa → SDXL/FLUX.1-schnell 参考帧 → LTX-Video → FFmpeg；`song-to-video generate song.mp3 --output video.mp4` | **官方明确 8GB 分层**：LOW|8GB|480p + aggressive offloading + 4-bit quantization，RTX 3060+ / 32GB RAM / 50–100GB 磁盘；但要求 WSL2 或原生 Linux，非商用，★0 无耗时 |
| VisualFrisson/ComfyUI-OneShotMV | MIT ★35，2026-10-20 | 功能最完整的纯本地唇同步 MV：World 生成→Krea 2 肖像+vision check→LTX-2.3 用分离人声做 A2V 唇同步（SyncNet 打分、失败重拍）→鼓点驱动 cutaway/FX→MP4+EDL+FCP XML | 默认 24GB 模型组（≈73GB 下载，≥64GB RAM），full 组 48GB+；**8GB 直接不可用** |
| Niutonian/ComfyUI-Music-Canvas | MIT ★6，2026-11-5 | MP3 → MOSS-Music + Beat This! + Ollama → MiniMax H3 分段渲染（starter 12s/两段 6s/0.25MP/8 steps/续跑） | ≈63GB 模型；README 明写 "Native audio conditioning and beat-aware prompts do not guarantee exact beat synchronization" |
| songfilm-ai/mvdirector | MPL-2.0 ★1，v1.1.0 | 最完整的编排器：analyze→plan→reference/plates/props/previz→stills+videos(QC 重试)→review→upscale→assemble；manifest.json 原子续跑；本地 Ollama 无需 API key | 需自备 `.api.json` + `.bindings.json`；QC 阈值需 `mvd calibrate` 在 20–30 条片段上校准；唇同步检查默认仅 advisory |
| hexeosis-prime/nightshift | Apache-2.0 ★3 | MiniMax Music 3 + FLUX 3 Klein + LTX 2.3 全本地"夜间自动出片" | 官方 "NVIDIA with 24 GB VRAM. Built and tested on an RTX 3090"；≈120GB 模型；两个权重非商用 |
| Locke-Werks/comfyui-musicvideo | MIT ★0，2026-09-14 | 按小节线切镜的 ComfyUI 节点包（Analyse audio / Shot plan / Prompt book / Render shots / Assemble / Audio curve / Beat times）；节拍锁分 lock score（1.0=chance，2–4=真锁）；无 Python 依赖 | 唯一实测是 RTX 4090 24GB：195s 曲目→58 shots/4876 帧@1280×704/约 17min/**峰值 23.1GB**；"Identity is not held across cuts"；LTX only；示例需 `ltxv-2b-0.9.8-distilled.safetensors` + `t5xxl_fp8_e4m3fn_scaled.safetensors` |

### 3.4 ComfyUI 节点层（灵活但非端到端）
- **yvann-ba/ComfyUI_Yvann-Nodes**（GPL-3.0，★717，人气最高）：Audio Analysis（HybridDemucs/OpenUnmix 分轨、Drums Only/Vocals/Full Audio、threshold/multiply → 每帧 audio_weights）、Audio Peaks Detection、Audio IP Adapter Transitions、Audio Prompt Schedule、Audio Remixer；3 个现成工作流 ImagesToVideo/VideoToVideo/TextToVideo；官方 "Works on Mac, Windows, Linux"。**是 8GB 音频反应式工作流最成熟的节点层证据**，但无歌词同步节点、无全片耗时、无 8GB 数字。
- **kevinraymond/ease**（MIT ★6，2026-02 后停更）：实时音频反应 VJ（React+Three.js + FastAPI+PyTorch WebSocket），官方最低 "NVIDIA GPU with 6GB+ VRAM (RTX 3060/4060 or better)"，AudioReactive ~10–15FPS/~6GB、StreamDiffusion ~15–20FPS/~6–7GB、FLUX.2 Klein ~12–17GB（8GB 不可用）；4060 8GB 推荐 `EASE_MODEL=Lykon/dreamshaper-8`/`EASE_WIDTH=512`/`EASE_HEIGHT=512`/`EASE_USE_CONTROLNET=true`/`EASE_LYRICS=false`。**但无全片渲染/导出**，作者自述实验性项目。
- **xaymup/SD-orb**（MIT ★0）：SD1.5+LCM 编译成 TensorRT 单步、GPU 极坐标反馈递归；官方 "RTX 30-series or 40-series (8 GB+ VRAM). NVENC required"，但录音需 PulseAudio/PipeWire（Linux 向），无 beat/onset/歌词检测，属实时 VJ。
- **chillithebillis/Difforum**（MIT ★9，2026-12-08）：Deforum 循环 + Director 时间轴 + Z-Image/Flux/MiniMax H3/LTX-2，29 模板含 audio_reactive；官方 "About three minutes of GPU per clip"（Comfy Cloud）。

### 3.5 程序化可视化（不吃 GPU，耗时证据最扎实，但画面非 AI 生成）
- **gsdutra/visualizer-studio**（★0）：双击 index.html，纯本地 WebGL2 + WebCodecs，1080p/1440p/4K/30–60fps 整轨导出；频段 levels + hits 反应；官方 M3 MacBook @60fps 实测：1080p ≈3× 实时、1440p ≈1.9×、4K ≈0.9×，4 分钟歌 4K60 约 4–5min。
- **TheAwaken1/PulseForge**（MIT ★20）：浏览器编辑器 + Pinokio/Tauri 2 + PixiJS 8，确定性 "frame-perfect" MP4，.lrc 导入 + Whisper 对齐，HDR bloom/Color Grade/Beat Pixelate；无 8GB 数字（不吃 GPU）。

---

## 4. 音乐侧：ACE-Step 1.5 是 8GB 唯一有官方档位的一线模型

**元数据**：ACE-Music/ACE-Step-1.5，MIT，★15762，2025-09-04 建库、2026-11-08 最后 push，Python；v0.1.8（2026-05-18），XL 4B 于 2026-04-02 发布。

**官方 8GB 档**（`docs/zh/GPU_COMPATIBILITY.md` / README L131-140 表）：

| 档 | DiT | LM | 后端 | 最大时长(有/无 LM) | batch | 卸载 | 量化 |
|---|---|---|---|---|---|---|---|
| **6–8GB Tier3** | 2B turbo（禁 XL） | 0.6B | `pt` | 8min / 10min | 2 / 2 | CPU+DiT | INT8 |
| 8–12GB Tier4 | 2B turbo | 0.6B | `vllm` | 8min / 10min | 2 / 4 | CPU+DiT | INT8 |
| ≥24GB | XL 4B | 4B | `vllm` | 10min | 8 | 无 | 无 |

`gpu_config.py` tier3 注释：DiT 4.46GB + context 0.5 ≈5.0GB，余量容 0.6B LM(1.8GB) 且 batch=2，`max_duration_with_lm=480`/`without_lm=600`。README 称本地 <4GB VRAM；INSTALL 写 ≥4GB DiT-only / ≥6GB LLM+DiT / 磁盘 ~10GB core models。HF 主仓 usedStorage ≈10.08GB（turbo 4.79GB + 1.7B LM 3.71GB + Qwen3-Embedding-0.6B 1.19GB + VAE 0.34GB），**8GB 档的 0.6B LM 需另下载**。Windows 官方便携包 https://files.acemusic.ai/acemusic/win/ACE-Step-1.5.7z（内嵌 python_embedded、依赖预装、需 CUDA 12.8，`start_gradio_ui.bat`/`start_api_server.bat`）。

**8GB 第三方实测**（gcube Lab，2026-10-02，RTX 5060 8GB / Ubuntu 24.04 / torch 2.10.0+cu128，官方 Tier3 配置）：10s 纯器乐 7.7s/4.0GB；30s DiT-only 7.0–8.1s/4.0–4.2GB；30s DiT+LM 21.3–22.8s/4.2–4.4GB；**180s 韩语人声完整歌 50.2s/4.6GB**（复跑 47.3s）。作者明示"didn't evaluate audio quality or Korean pronunciation numerically"。另有 4060 Laptop 8GB / Windows / v0.1.3 韩语记录只证实 UI 正常启动、识别为 tier3、INT8 + CPU offload，无耗时/音质数据。官方乐手指南给 30s 歌 5–10s、2min 10–18s、5min 15–25s。

**质量证据与冲突（必须并列）**：
- 论文 arXiv:2602.00744 Table 1（作者自评）：ACE-Step 1.5 CU 8.09 全表最高、PQ 8.35 第二、SongEval Coh. 4.72 并列最高、Style Align 39.1 / Lyric Align 26.3；Suno-v5 为 46.8/34.2 仍占优；Music Arena 盲测主观质量介于 Suno-v4.5 与 Suno-v5 之间。
- **对该表的可信度质疑**（issue #41）：11 列中 9 列"最佳/次佳"加粗下划线不一致（Lyric Align 26.3 实为第五却标次佳、PQ 8.35 < MiniMax-2.0 8.38 却称 highest PQ），作者仅回致谢无实质答复。
- **WildSongBench / YuE2 团队榜**（192 prompts、17 settings，自评但口径披露最全）：YuE2(best-of-8) 6.9632 > Mureka 9 6.9377 > Suno v5 6.8721 > YuE2 6.7316 > … > **ACE-Step 1.5 6.0118** > DiffRhythm 2 5.2428 > YuE 1 4.9165。文档自述 "small gaps are descriptive, not claims of statistical significance"、"not matched-compute experiments"，best-of-8 不等于单次调用。
- 第三方横评（quantslant.com，2026-10-17，RTX 4090 24GB/ComfyUI 0.41/Whisper large-v3 歌词召回）：ACE-Step 1.5 turbo 英文 96.1%(73/76 词)/2:00/8s（权重驻留、8 步）；波兰语三种子平均 95.6% 居首 > YuE2 91.2% > MiniMax Music 3 89.2% > DiffRhythm 2 4.8%；VRAM 峰值 10.7–20.0GB（含 ComfyUI 辅助组件）。作者结论：商用/快速迭代选 ACE-Step 1.5；非商用纯正英文咬字选 YuE2；纯器乐用 Stable Audio 3。
- ⇒ **根因是评测协议/数据集/权重版本差异**；不存在"独立、同算力、同 prompt、盲听统计显著"的权威排名 [INSUFFICIENT DATA]。

**中文人声**：50+ 语言歌词、1000+ 乐器/风格、10s–10min、批量最多 8 首、LRC 自动生成、cover/repaint/分轨/Vocal2BGM/BPM/调式/LoRA 训练/质量评分。中文证据偏主观：第三方称古风/华语最对味（古筝、箫、戏腔），但"中文咬字仍有个别字唱错，快板字多错更多"；issue #391 作者回应 Base 不支持 LM、歌词对齐要用 Turbo/SFT + LM，"2B model supporting 50 languages… already pushing the limit"，建议拼音、大 batch + auto-score 挑 DiT lyric alignment 最高者，自己的用例重试 3 次才全准。

**其他音乐模型在 8GB 的判定**：YuE2 官方要求 24GB BF16，8GB 走 `--low-vram --budget 8` FP8 属 experimental（RTX 5060 Laptop 8GB/Win11 实测端到端 87.1s、峰值 6.74–7.03GB，但官方称"establish operation for the tested cases, not general length limits or audio-quality parity"），且 `m-a-p/YuE2-3B` 权重 CC-BY-NC-4.0 禁商用；DiffRhythm-base 官方最低 8GB 且必须 `--chunked`（3060Ti 8GB 实测 95s 歌约 14s，歌词需带时间戳 LRC、中文支持 [INSUFFICIENT DATA]）；HeartMuLa 无官方显存数字、3B 权重 fp32 ≈15.8GB 不可用；**MiniMax-Music 3 官方明确 "Inference requires two CUDA GPUs"，单卡 4060 不可能**；ACE-Step 1.0 已被 1.5 取代。

---

## 5. 视频侧：8GB 真机实测数字（画质 × 音频能力）

### 5.1 8GB 实测汇总
| 配置 | 机器 | 结果 | 峰值 |
|---|---|---|---|
| Wan2.2 5B Turbo Q6_K 4步 | 2080S 8GB / Win11 / 0.46.0 | 1280×704 ≈5s 4min40s（`--fast` 2min45s），无音频 | ≈7.8GB |
| **Wan2.2 5B Q8_0 14步 --fast** | 同上 | ≈10min20s「Cleaner hands and faces」，无音频 | ≈7.8GB |
| Wan2.2 5B Q4_K_M 20步 | 3070Ti 8GB / Arch / 0.41.0 | 832×480/49帧 67s；720p/121帧 采样 9min14s | 7330MiB |
| Wan2.2 5B fp16 | 同上 | 832×480/49帧 60s；5s 1280×704 墙钟 10min52s | 7686MiB |
| Wan2.2 5B fp8 vs 14B Rapid AIO | **真 RTX 4060 8GB / Win11** | fp8 三次形变/动作薄；换 `Phr00t/WAN2.2-14B-Rapid-AllInOne` 4步 480×480/33帧 111.41s 画质「段違い」 | 4569MiB + 11067MiB offload |
| **LTX-2.5 UD-Q2_K_XL** | 2080S 8GB / Win11 / 0.46.0 | 768×512 4s 带声 4.5–6min；5s 6.5min；10s 9.3min；1280×704 5s 9.5min；1920×1088 4s 19min；去 refine 3.5min；换 prompt 每次 +≈3min；12 次 0 OOM/0 黑屏 | 7.5–8.0GB（88–91°C） |
| MiniMax H3 int8 Hybrid | 3060Ti 8GB / 16GB RAM / Win11 | 6s 带声 960×544 5:17；+H3 cache 3:24；0.25MP 2:44 / 0.5MP 5:17 / 0.98MP 12:26；18s 三 chunk 18:32；17 任务无 OOM | 6.4–7.9GB |
| FreeVideo (MiniMax H3) | **4060 8GB / 32GB** 社区实测 | 960×544/15s/Light 1311s；768×1344/15s 1592→1450s；4060 Laptop 8GB/16GB 1344×768/10s/Light 1147s（v0.5.1 882s）；8GB 同负载 13 条中位 14.7min | — |
| AnimateDiff+SDXL | 2080S 8GB | 512px/8帧 **8.66GB 不可用**；SD1.5 512px/16帧 4.2–5.6GB | 越界 |

### 5.2 8GB 关键调优（跨来源一致）
- **ComfyUI 0.46 默认 Dynamic VRAM 必须保留**（LTX-2.5 实测 5.6GB 在显存 / 3.8GB 在内存）；不要加 `--lowvram`（dynamic VRAM 开启时被忽略）、`--disable-dynamic-vram`（LTX 6min→8min，Wan 仅快几秒但 committed memory 升到 34GB 触发页面文件）、`--fp8_e4m3fn-text-enc`（6min→11min）。
- **VAE Decode (Tiled) tile_size=512 是决定性参数**：首次 1280×704 超 20min → tiled 后解码 63s、整片 2min20s；tile_size=768 又溢出变 27min；overlap 0 出 tile seams，加倍 overlap 只变慢（63s→170s，PSNR 无差）。
- 步数量化：20步 14min6s 无伪影 / 14步 10min19s「Can't tell it from 20」/ 10步 7min47s 出现手部粉色条纹；Q4_K_M 3.4GB 15min51s / Q8_0 5.4GB 16min16s / fp16 10.0GB 16min3s ⇒ **速度不随量化变化，选 Q8_0 或 fp16**（fp16 手部最清晰）。LTX-2.5 Q3_K_M(10.5GB) 326→386s 且画质肉眼无差 ⇒ 8GB 用 Q2_K_XL 足够。
- **真正瓶颈是系统 RAM 不是显存**：LTX-2.5 文本编码器单文件 24.46GB，生成中 RAM 31.9GB/32GB；SOTAAZ 计算 8GB+16GB RAM 时一个 10s 768p 片要从 SSD 读 76.1GB、PCIe 搬 173.0GB，升到 32GB RAM 才降到 0GB。
- 官方权重 HF 需登录接受许可（LTX-2.5 gated），8GB 实测用 `unsloth/LTX-2.5-GGUF` 镜像（免登录，但 text encoder 只有 bf16 24.5GB，官方 int8 15.4GB 需登录）；建议图像与视频各装一套 ComfyUI 避免依赖冲突。

### 5.3 官方档位与体积
- Wan2.2 5B 官方三件：`wan2.2_ti2v_5B_fp16.safetensors` 10.0GB + `umt5_xxl_fp8_e4m3fn_scaled` 6.7GB + `wan2.2_vae` 1.4GB；QuantStack GGUF Q2_K 1.85 / Q3_K_M 2.55 / Q4_K_M 3.43 / Q6_K 4.21 / Q8_0 5.4GB；Apache-2.0。官方教程原话 "The Wan2.2 5B version should fit well on 8GB vram with the ComfyUI native offloading."
- LTX-2.5 官方要求 32GB+ VRAM / 32GB RAM / 100GB 磁盘（推荐 A100/H100、64GB+ RAM、200GB+ SSD）；8GB 跑法 5 文件 ≈36GB：`ltx-2.5-22b-distilled-UD-Q2_K_XL.gguf` 8.85 + `gemma4-12b-with-proj-ltx-2.5-bf16.safetensors` 24.46 + video VAE 1.35 + audio VAE 0.34 + x2 upscaler 0.93；需 ≈45GB 空盘；LTX-2.x Community License（年营收 <$10M 可商用输出）。
- MiniMax H3 官方精度阶梯：pruned_w6a8 16GB（最小 INT8 path）/ pruned_int8_convrot 21GB（默认）/ fp8 21GB / bf16 40GB / 66GB；"If VRAM is tight, step down a size"；官方栈 ≈51GB；RTX 30 系 INT8 约 2× FP16 且无 FP8 路径。FreeVideo 靠 weight streaming + 异步预取 + 分块计算实现 "as little as 8 GB of VRAM and 16 GB of RAM"，Windows 一键 FreeVideo.exe；代码 Apache-2.0、权重 MiniMax H3 Community License（含地域限制，排除 EU/UK/韩国等）。
- **音频条件化能力边界**：LTX-2.5 prompt 结尾 "Sound of …" 可出带声 mp4（实测海浪涌来音量变大、猫叫与口型略偏，BGM/环境音够用）；MiniMax H3 原生 32kHz 立体声、R2V `<Audio 1>` 参考标签最多 3 独立音频且 "reference keeps the timbre, rhythm, and delivery without copying the signal"，但 **"Audio carries timbre, not words"**、8 steps 时音频常是弱项；Wan2.2-S2V-14B 官方支持 dialogue/singing/performance 与 minute-level 分段（每 extend 77 帧 = 4.8125s），但官方 80GB 级/无 8GB 实测。

### 5.4 画质证据的冲突
- sota2.com VBench 2.0 客观榜：Wan 1.3B Human Fidelity 0.834 / Physics 0.7 / Aesthetic 0.4758 反超 Wan2.2 5B 的 0.823 / 0.598 / 0.4622，但 5B 时序流畅度略高且原生 720p vs 480p。
- GitHub Wan-Video/Wan2.2 issue #32「Wan 2.2 is a flop especially the 5B model」：官方称 5B "best model with 5B parameters"，社区称 "5b has nice movement, but quality not good"、甚至 "Wan2.1-1.3B even seems to perform better"。
- 同条件 RTX 5090 对比（note.com/aivylab）：LTX-2.5 速度/像素比 Wan2.2 快 26×；MiniMax H3 构图稳定性最好，LTX 系片尾构图易大幅漂移；8 片里 3 片音轨全静音，"cannot specify what kind of music or dialogue it will be"。fuser.studio 测 LTX-2.5 音轨 −54dB/−60dB，pixelrope 测 −45.8 LUFS ⇒ **8GB/量化档的音频质量是系统性弱项**。

---

## 6. 推荐落地路线（三档，均遵守全局单模型互斥）

### 方案 A（最省事、严格"一首歌→成片"）
1. 装 Glitchframe：Pinokio 搜索 glitchframe → Install → Start；或 `requirements.txt` 先于 `pip install -e ".[all]"`，`python -m app`。ffmpeg 放 PATH。
2. **8GB 首跑降配**：关 RIFE morph、SDXL 生成分辨率降到 768 级、输出 720p，先跑 10s preview；用逐词时间轴编辑器校歌词后再全片渲染。
3. 预期：全片 1–2+ 小时（单线程），接受 "vocal/lyrics matching can be unreliable"。
4. 若要自己生成歌曲再喂进去：ACE-Step 1.5 Windows 便携包，Tier3（2B turbo + 0.6B LM + INT8 + `pt`）出 120–180s 曲目，约 50s/3min 歌 / 4.6GB。

### 方案 B（8GB 验证最扎实、同步精度最高）
1. `stable-react` 的 `install.ps1`（克隆 ComfyUI v0.39.1，需 git/Python 3.12 或 uv/ffmpeg），准备一张源图或源视频。
2. SD1.5 档 512/640 起，10s 约 5min；验证 onset 7–13ms 精度与 4/4 拍语法后再上 768（15s 12–17min）。
3. 不要开 FLUX Hybrid（每拍 ≈15min、非商用许可）。

### 方案 C（效果上限最高的组合流水线，推荐给本机 Singsing 演进）
1. **音轨**：ACE-Step 1.5 Tier3 或既有母带，先定整曲（10s–10min）。
2. **切镜与 prompt**：`Locke-Werks/comfyui-musicvideo` 的 Shot plan / Prompt book / Audio curve / Beat times，或 `yvann-ba/ComfyUI_Yvann-Nodes` 的 Audio Analysis + Audio Peaks Detection；用 `tools/probe_song.py --click --phase-variants` 先听节拍相位，lock score <1.6 不要信网格。
3. **逐镜生成**：主力量 Wan2.2 5B Q8_0/14步/`--fast`（约 10min/5s，无音频，Apache-2.0）；只在需要自带音画的镜头用 LTX-2.5 UD-Q2_K_XL（36GB/45GB 空盘/RAM 顶格）；或用 FreeVideo/MiniMax H3 int8 做 0.25MP 起的分段。首帧图 + IPAdapter 保身份。
4. **拼接**：ComfyUI 原生 `ConcatenateVideo`（1–100 段）用 `complete_audio` 一次性 mux 原曲，避免各段自带音轨不一致。
5. **现实耗时**：无 8GB 端到端 3–5min MV 实测；线性外推 Wan2.2 5B Q8_0 ≈2.1h/分钟成片、Turbo `--fast` ≈33min/分钟、LTX-2.5 ≈1.9h/分钟、H3 Hybrid ≈53min/分钟（+cache ≈34min/分钟）、FreeVideo ≈1.46h/分钟。**结论：小时级批渲染 + 人工挑片，不是一次出片。**

---

## 7. 明确排除清单

| 项目 | 排除原因 |
|---|---|
| Lightricks/LTX-Desktop（★2422） | 官方推荐 24GB+ VRAM（32GB）+ 64GB RAM；Windows 上检查 9 GiB VRAM，8GB 会显示 "Coming soon to your device" |
| VisualFrisson/ComfyUI-OneShotMV / hexeosis-prime/nightshift / ckinpdx/FADE-Director / yuch85/alice-music-video | 24GB 级起步；FADE 官方 "tested on RTX 5090 32GB" 且需 Qwen3.6-35B-A3B Q4_K_M ≈22GB |
| Wan2.2 T2V-A14B / S2V-14B / HunyuanVideo 1.5 / CogVideoX-5B / Video-Rebirth/hyperflow-h3-flash | 官方 80GB / 14GB(offload) / 24GB / 24GB；S2V 无 8GB 可信端到端实测 |
| MiniMax-Music 3 | 官方 "Inference requires two CUDA GPUs" |
| jixiaozhong/Sonic（★3281，CVPR 2025） | 单 32G GPU 测试、Linux、CC BY-NC-SA-4.0 非商用；只做脸部区域驱动 |
| ZeyueT/VidMuse（★151，CVPR 2025） | 方向相反：Video→Music 生成配乐 |
| shansongliu/MuMu-LLaMA / OmniForcing / TanBryan ai-mv-generator | M2UGen 不生成视频且需 32GB V100；OmniForcing 训练最低 8×H200；ai-mv-generator 依赖 GPT-4o+DALL-E 3 付费云 |
| kevinraymond/ease / xaymup/SD-orb | 实时 VJ，无全片自动渲染/导出（ease）；SD-orb 仅手动录制 canvas、Linux 音频栈 |
| 估算类站点 | vramready.com / genvidkit.com / whatmodel.sh / ggufmodels.com / vramdb.com 均自述 "estimate, not a measurement" 或 "not run on our own bench"，不得当作实测 |

---

## 8. 证据冲突与证据不足（[INSUFFICIENT DATA]）

1. **质量排名无权威结论**：ACE-Step 论文自评、YuE2/WildSongBench 自评互相矛盾；论文 Table 1 加粗标注被 issue #41 质疑；不存在独立、同算力、同 prompt、盲听统计显著的音乐模型排名。
2. **Glitchframe 无 8GB 数字**：技术文档面向 12–24GB 卡，8GB 可行性仅由逐级释放显存 + SDXL 逐张 + VAE slicing/tiling 推断，未实机验证。
3. **无 RTX 4060 8GB + Win + 32GB 的同 prompt/seed 跨模型画质盲测**：hamutetu 是 2080 SUPER（Turing/无 FP8），alexanderharte 是 3070Ti/Linux/30GB RAM，lilting.ch 虽是真 4060 但只比了两种 Wan 配置。
4. **全部端到端候选均无第三方全片渲染耗时**；耗时数字均为官方自述/官方自测。
5. **3–5 分钟 MV 无任何 8GB 端到端实测**；分段长视频误差累积（H3 官方 "faces lose texture first"、musicvideo "Identity is not held across cuts"）无跨镜一致性量化指标。
6. **音频质量系统性偏弱**：AIVY 8 片 3 片全静音、Fuser −54/−60dB、pixelrope −45.8 LUFS；hamutetu 只验证环境音/猫叫，未验证音乐。
7. **峰值口径不统一**：hamutetu 是整机 GPU 显存显示值（含桌面），alexanderharte/stuubzzz 是 PyTorch/采样峰值；Dynamic VRAM 把瓶颈转到系统 RAM 与 NVMe，SATA/机械盘未测。
8. **许可证陷阱**：Sonic / ianbnet / YuE2 权重 / FLUX.1 Kontext [dev] 非商用；LTX-2.5 权重 Community License（代码 Apache-2.0）且官方权重 gated；MiniMax H3 含地域/用途限制且本地商用需另购 Comfy 授权。
9. **2026 新项目普遍 ★0–39、无社区验证**：stable-react、PulseForge、visualizer-studio、damdavid、ianbnet、mvdirector、comfyui-musicvideo 等。

---

## 9. 与本机 Singsing 项目的关系（落地建议）

本机 `D:\Py\singsing` 已具备 8GB MV 工具的骨架，且宪法 C-8 的 ≤7.2GB 比"能跑"更严格：

- `.sdd/story-visual-generation/spec.md:44`：本机生图与参考图控制须在 `singsing-ml`（缓存 `.ml/hf-cache`）顺序执行，峰值 ≤7.2GB 且不得与虚拟人像驱动同时常驻；动态短片云端优先经 llm_policy 白名单的智谱免费模型 `cogvideox-flash`；AC-2 单张参考图控制原画 P95 ≤28 秒；AC-5 动态短片失败 100% 回退静态原画。
- `.sdd/story-visual-generation/plan.md:4`：engines.story 统一编排纯纸面直出、本机 RTX GPU Diffusers Worker（独立子进程调用 singsing-ml）、本地 ComfyUI HTTP 工作流、llm_policy 免费云端生图；`engines/i2v.py` 独立实现按需动态短片；M2 待补 `@pytest.mark.gpu` 8GB VRAM/P95 计时验收（tasks.md T5 `[待补齐]`）。
- `src/singsing/llm_policy.py:40` `ZHIPU_FREE_VIDEO_MODELS = ("cogvideox-flash",)`；`cli.py:598` `--backend auto` 依次 ComfyUI → 本地 RTX GPU → 智谱免费 CogView-3-Flash；`workflows/story_t2i_sdxl.json` 为 SDXL 768×1344 / 24 steps / illustriousXL_v01。
- `references/opensource_projects_benchmark.md` 已沉淀的 8GB 结论（FasterLivePortrait 2–4GB 路线 A、DepthFlow 2.5D 视差、Z-Image GGUF、FramePack ≥6GB、pyJianYingDraft）与本次联网取证一致。

**因此若要"效果最好且最贴合这台机器"**：不必整套照搬外部项目，而是把 **ACE-Step 1.5 Tier3（音轨）→ Yvann-Nodes / comfyui-musicvideo 的节拍切镜层 → Wan2.2 5B Q8_0 或免费 cogvideox-flash（动态短片）→ ConcatenateVideo mux 原曲** 作为候选能力，按 AGENTS.md 的 SDD 铁律先补 `.sdd/<feature>/spec.md → plan.md → tasks.md` 并跑 `uv run --no-sync pytest -m "not gpu" --cov=singsing --cov-report=term-missing`，再改 `src/`；任何单阶段峰值须复核 ≤7.2GB（注意 LTX-2.5 实测 7.8–8.0GB 越界）。

---

## 10. 主要来源

**官方（P0）**：https://github.com/ACE-Music/ACE-Step-1.5/blob/main/README.md · https://github.com/ACE-Music/ACE-Step-1.5/blob/main/docs/zh/GPU_COMPATIBILITY.md · https://github.com/ACE-Music/ACE-Step-1.5/blob/main/docs/en/INSTALL.md · https://arxiv.org/html/2602.00744 · https://github.com/OlaProeis/Glitchframe/ · https://github.com/OlaProeis/Glitchframe/blob/master/docs/guides/getting-started-windows.md · https://github.com/kimmel68/stable-react · https://github.com/yvann-ba/ComfyUI_Yvann-Nodes · https://github.com/Locke-Werks/comfyui-musicvideo · https://docs.comfy.org/tutorials/video/wan/wan2_2.md · https://docs.comfy.org/tutorials/video/ltx/ltx-2-5.md · https://docs.comfy.org/tutorials/video/minimax/minimax-h3.md · https://docs.comfy.org/tutorials/audio/ace-step/ace-step-v1-5.md · https://docs.comfy.org/built-in-nodes/ConcatenateVideo.md · https://docs.ltx.io/open-source-model/getting-started/system-requirements.md · https://github.com/FlashML-org/FreeVideo · https://github.com/FlashML-org/FreeVideo/blob/main/docs/community-results.md · https://github.com/VisualFrisson/ComfyUI-OneShotMV · https://github.com/Niutonian/ComfyUI-Music-Canvas · https://github.com/songfilm-ai/mvdirector · https://github.com/kevinraymond/ease/blob/main/docs/GPU_REQUIREMENTS.md · https://comfy.org/hub/workflows/image-song-audio-reactive-video-977fefa2b934/

**第三方实测 / 评测（P1/P2）**：https://hamutetublog.com/en/ltx-2-5-comfyui-8gb-vram-video-with-audio/ · https://hamutetublog.com/en/local-ai-video-generation-8gb-vram-comfyui/ · https://hamutetublog.com/en/comfyui-8gb-vram-ai-video-claude-code/ · https://www.alexanderharte.com/wan-2-2-comfyui-guide/ · https://lilting.ch/articles/wan22-comfyui-rtx4060-i2v · https://stuubzzz.studio/blog/minimax-h3-8gb-vram-rtx-3060-ti-comfyui/ · https://lab.gcube.ai/en/blog/ace-step-15-rtx5060-ai-music-generation · https://quantslant.com/ace-step/ · https://github.com/multimodal-art-projection/YuE/blob/main/docs/benchmarks.md · https://github.com/ace-step/ACE-Step-1.5/issues/41 · https://huggingface.co/datasets/m-a-p/WildSongBench · https://note.com/rono_ai/n/n982a96de3812 · https://www.reddit.com/r/LTXvideo/comments/1uk4lm8/ · https://www.reddit.com/r/LocalLLM/comments/1u61cnd/ · https://note.com/aivylab/n/n494f51fec756 · https://fuser.studio/articles/best-open-source-video-models · https://www.sota2.com/research/sota/video-generation-on-vbench-2-0 · https://sotaaz.com/post/freevideo-8gb-anatomy-en · https://tingyudeco.com/blog/open-source-music-models-after-suno-limits · https://github.com/multimodal-art-projection/YuE/issues/262
