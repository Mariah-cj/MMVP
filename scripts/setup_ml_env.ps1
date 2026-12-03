<#
.SYNOPSIS
    一键初始化 Singsing 独立 Conda GPU 推理环境 (singsing-ml) 与项目本目录 .ml/ 资源。
    严禁修改或污染既有 aicode / seedvr2 / upscale / vs 等 Conda 环境。
#>

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$MlRoot = Join-Path $RepoRoot ".ml"
$FlDir = Join-Path $MlRoot "FasterLivePortrait"
$HfCache = Join-Path $MlRoot "hf-cache"
$EnvName = "singsing-ml"

Write-Host "=== 1. 创建目录 $MlRoot ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $MlRoot, $HfCache | Out-Null

$existing = conda env list | Select-String -Pattern ("^\s*" + [regex]::Escape($EnvName) + "\s")
if (-not $existing) {
    Write-Host "=== 2. 创建独立 Conda 环境 $EnvName (Python 3.10) ===" -ForegroundColor Cyan
    conda create -n $EnvName python=3.10 -y
} else {
    Write-Host "=== 2. 检测到已存在独立 Conda 环境 $EnvName ===" -ForegroundColor Green
}

$PyExe = (conda run -n $EnvName python -c "import sys; print(sys.executable)").Trim()
Write-Host "Python 解释器: $PyExe" -ForegroundColor Gray

Write-Host "=== 3. 安装 CUDA PyTorch 与视觉推理依赖 ===" -ForegroundColor Cyan
& $PyExe -m pip install --upgrade pip
& $PyExe -m pip install torch==2.3.1 torchvision==0.18.1 --index-url https://download.pytorch.org/whl/cu121
& $PyExe -m pip install `
    "diffusers==0.32.2" `
    "transformers==4.48.3" `
    "tokenizers==0.21.4" `
    "accelerate>=0.34.0" `
    "safetensors>=0.4.5" `
    "huggingface_hub>=0.26.0" `
    "nvidia-cudnn-cu12==8.9.7.29" `
    "nvidia-cublas-cu12" `
    "ffmpeg-python" `
    "onnx" `
    "opencv-python-headless<5.0" `
    "numpy==1.26.4" `
    "omegaconf" `
    "pillow" `
    "scikit-image" `
    "mediapipe" `
    "torchgeometry" `
    "insightface" `
    "einops" `
    "scipy" `
    "tqdm"
# 确保仅保留支持 5D GridSample + CUDAExecutionProvider 的 onnxruntime-gpu，避免被 CPU 版覆盖
& $PyExe -m pip uninstall -y onnxruntime | Out-Null
$CustomOrt = Join-Path $FlDir "checkpoints\liveportrait_onnx\onnxruntime_gpu-1.17.0-cp310-cp310-win_amd64.whl"
if (Test-Path $CustomOrt) {
    & $PyExe -m pip install --force-reinstall --no-deps $CustomOrt
} else {
    & $PyExe -m pip install --no-deps "onnxruntime-gpu==1.18.1"
}

if (-not (Test-Path (Join-Path $FlDir "src\pipelines\faster_live_portrait_pipeline.py"))) {
    Write-Host "=== 4. 克隆 FasterLivePortrait 到 $FlDir ===" -ForegroundColor Cyan
    if (Test-Path $FlDir) { Remove-Item -Recurse -Force $FlDir }
    git clone --depth 1 https://github.com/warmshao/FasterLivePortrait.git $FlDir
    Write-Host "[提示] 请按 FasterLivePortrait README 下载预训练权重至 $FlDir\checkpoints" -ForegroundColor Yellow
} else {
    Write-Host "=== 4. 检测到 $FlDir 已就绪 ===" -ForegroundColor Green
}

Write-Host "=== 完成！请确认 .env 中包含以下配置 ===" -ForegroundColor Green
Write-Host "SINGSING_ML_PYTHON=$PyExe"
Write-Host "SINGSING_LIVEPORTRAIT_DIR=$FlDir"
Write-Host "HF_HUB_CACHE=$HfCache"
