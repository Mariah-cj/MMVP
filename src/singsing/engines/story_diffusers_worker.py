"""本地 RTX GPU Diffusers 故事分镜原画生成 Worker（在独立 CUDA venv 中运行）。

支持 SDXL / SSD-1B 等文本生图模型，默认使用轻量高质量的 `segmind/SSD-1B` (fp16, ~2.6GB UNet)，
可在 8GB 显存的笔记本显卡（如 RTX 4060）上原生渲染 9:16 (768x1344) 或 16:9 (1344x768)
日系治愈水彩绘本分镜图。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Singsing Local GPU Diffusers Story Worker")
    parser.add_argument("--manifest", required=True, help="JSON 任务清单路径")
    parser.add_argument("--model", default="segmind/SSD-1B", help="HuggingFace 模型 ID 或本地路径")
    parser.add_argument("--steps", type=int, default=26, help="采样步数")
    parser.add_argument("--guidance", type=float, default=7.5, help="CFG 引导系数")
    args = parser.parse_args()

    # 配置 HuggingFace 缓存到项目内 .ml/hf-cache，并禁用易卡死的 Xet 协议
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    default_cache = Path(__file__).resolve().parents[3] / ".ml" / "hf-cache"
    if not os.environ.get("HF_HOME") and not os.environ.get("HF_HUB_CACHE"):
        default_cache.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(default_cache)
        os.environ["HF_HUB_CACHE"] = str(default_cache)

    # 若环境变量指向 hf-mirror.com 但直连 huggingface.co 更快/无 308 跨站重定向，自动探测一次
    if os.environ.get("HF_ENDPOINT", "").startswith("https://hf-mirror.com"):
        import urllib.request

        try:
            with urllib.request.urlopen("https://huggingface.co/api/models/segmind/SSD-1B", timeout=4) as r:
                if r.status == 200:
                    os.environ["HF_ENDPOINT"] = "https://huggingface.co"
        except Exception:
            pass

    import torch
    from diffusers import AutoPipelineForText2Image, DPMSolverMultistepScheduler

    manifest_path = Path(args.manifest).resolve()
    jobs = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if isinstance(jobs, dict):
        jobs = [jobs]
    if not jobs:
        print("WORKER_OK: 0 jobs")
        return

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    print(f"[story-worker] Loading {args.model} on {device} ({dtype})...", flush=True)
    t0 = time.time()

    load_kwargs: dict = {
        "torch_dtype": dtype,
        "use_safetensors": True,
    }
    if dtype == torch.float16:
        load_kwargs["variant"] = "fp16"

    try:
        pipe = AutoPipelineForText2Image.from_pretrained(args.model, **load_kwargs)
    except Exception:
        load_kwargs.pop("variant", None)
        pipe = AutoPipelineForText2Image.from_pretrained(args.model, **load_kwargs)

    # DPM++ 2M Karras：水彩笔触细腻且 24~28 步即收敛
    try:
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            pipe.scheduler.config,
            use_karras_sigmas=True,
            algorithm_type="dpmsolver++",
        )
    except Exception:
        pass

    if device == "cuda":
        # 8GB 显存友好：CPU offload + VAE slicing/tiling，彻底规避 OOM
        pipe.enable_model_cpu_offload()
        if hasattr(pipe, "enable_vae_slicing"):
            pipe.enable_vae_slicing()
        if hasattr(pipe, "enable_vae_tiling"):
            pipe.enable_vae_tiling()
    else:
        pipe.to("cpu")

    print(f"[story-worker] Model ready in {time.time() - t0:.1f}s", flush=True)

    # 按需挂载 SDXL IP-Adapter 主角外观参考控制（仅在存在参考图且权重加载成功时启用，失败平滑回退）
    has_ref_jobs = any(
        job.get("reference_image") and float(job.get("reference_strength", 0.0)) > 0.01 for job in jobs
    )
    ip_adapter_ready = False
    if has_ref_jobs and hasattr(pipe, "load_ip_adapter"):
        try:
            print("[story-worker] Loading IP-Adapter reference control weights...", flush=True)
            pipe.load_ip_adapter(
                "h94/IP-Adapter",
                subfolder="sdxl_models",
                weight_name="ip-adapter_sdxl.bin",
            )
            ip_adapter_ready = True
            print("[story-worker] IP-Adapter ready.", flush=True)
        except Exception as exc:
            print(f"[story-worker] IP-Adapter unavailable, fallback to text-only prompt: {exc}", flush=True)

    from PIL import Image

    for idx, job in enumerate(jobs, start=1):
        out_path = Path(job["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        seed = int(job.get("seed", 202600 + idx * 17))
        width = int(job.get("width", 768))
        height = int(job.get("height", 1344))
        prompt = str(job["prompt"])
        negative = str(job.get("negative_prompt", ""))
        steps = int(job.get("steps", args.steps))
        guidance = float(job.get("guidance", args.guidance))
        ref_path = job.get("reference_image")
        ref_strength = float(job.get("reference_strength", 0.45))

        call_kwargs: dict = {
            "prompt": prompt,
            "negative_prompt": negative,
            "width": width,
            "height": height,
            "num_inference_steps": steps,
            "guidance_scale": guidance,
        }
        if ip_adapter_ready and ref_path and Path(str(ref_path)).exists() and ref_strength > 0.01:
            pipe.set_ip_adapter_scale(min(1.0, max(0.0, ref_strength)))
            call_kwargs["ip_adapter_image"] = Image.open(str(ref_path)).convert("RGB")
        elif ip_adapter_ready:
            pipe.set_ip_adapter_scale(0.0)

        gen = torch.Generator(device=device).manual_seed(seed)
        call_kwargs["generator"] = gen
        jt0 = time.time()
        print(
            f"[story-worker] ({idx}/{len(jobs)}) Generating {job.get('id', out_path.stem)} "
            f"{width}x{height} seed={seed} steps={steps}...",
            flush=True,
        )
        result = pipe(**call_kwargs)
        img = result.images[0]
        img.save(out_path, format="PNG")
        print(
            f"[story-worker] Saved {out_path.name} ({img.size[0]}x{img.size[1]}) in {time.time() - jt0:.1f}s",
            flush=True,
        )

    print(f"WORKER_OK: generated {len(jobs)} image(s)", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"WORKER_ERROR: {exc}", file=sys.stderr, flush=True)
        raise
