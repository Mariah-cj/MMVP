"""第三方模型严格白名单与零意外扣费守卫（Demo 测试安全策略）。

依据 2026-11-28 查验的各平台官方 API 与定价文档：
1. 智谱 AI 开放平台 (`https://docs.bigmodel.cn/cn/guide/start/pricing`)：
   - 永久/常态 0 元免费文本模型：
     * `glm-4.7-flash`      (200K 上下文，输入/输出/缓存均免费)
     * `glm-4-flash-250414` (128K 上下文，输入/输出免费，并发最稳)
     * `glm-z1-flash`       (128K 上下文，输入/输出免费，带 `<think>` 推理链)
     注：`glm-4.7-flashx` / `glm-4-flashx-250414` / `glm-z1-flashx` / `glm-5.3-flash` 均收费，严禁放行。
   - 永久/常态 0 元免费图像模型：
     * `cogview-3-flash`    (多分辨率免费；`cogview-4` 0.06 元/次、`glm-image` 0.1 元/次均收费)

2. 阿里云百炼 / QWfree (`https://help.aliyun.com/zh/model-studio/new-free-quota` 与 `model-pricing`)：
   - 注意：`sk-ws-...` 属于阿里云百炼华北2（北京）通用按量 Key，并非无限永久免费 Key！
   - `qwen-flash`、`qwen-plus`、`qwen-turbo`、`qwen3.5-flash`、`qwen3.6-flash`、`qwen3.7-flash`、
     `qwen-image-2.0` 等老型号已在官方公告中下架免费额度，直接调用会立即按量扣费。
   - 因此严格模式下百炼仅放行仍在当前北京站有效免费期且低风险/不可超额扣费的文本模型：
     * `qwen3.8-flash`                 (100 万新人免费额度，低单价 0.8/2.7 元)
     * `qwen-flash-character`          (100 万新人免费额度，角色文案专用)
     * `deepseek-r1-distill-llama-70b` (官方标注“免费额度用完后不可调用”)
     * `deepseek-r1-distill-qwen-1.5b` (官方标注“限时免费”)
   - 严格模式下百炼禁止生图 API（免费生图请走本机 RTX GPU `segmind/SSD-1B` 或智谱 `cogview-3-flash`）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

ZHIPU_DEFAULT_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
DASHSCOPE_DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

ZHIPU_FREE_TEXT_MODELS: tuple[str, ...] = (
    "glm-4.7-flash",
    "glm-4-flash-250414",
    "glm-z1-flash",
)
ZHIPU_FREE_IMAGE_MODELS: tuple[str, ...] = ("cogview-3-flash",)
ZHIPU_FREE_VIDEO_MODELS: tuple[str, ...] = ("cogvideox-flash",)

DASHSCOPE_FREE_TEXT_MODELS: tuple[str, ...] = (
    "qwen3.8-flash",
    "qwen-flash-character",
    "deepseek-r1-distill-llama-70b",
    "deepseek-r1-distill-qwen-1.5b",
)
DASHSCOPE_FREE_IMAGE_MODELS: tuple[str, ...] = ()
DASHSCOPE_FREE_VIDEO_MODELS: tuple[str, ...] = ()

_CANONICAL_LOOKUP: dict[str, dict[str, tuple[str, ...]]] = {
    "zhipu": {
        "text": ZHIPU_FREE_TEXT_MODELS,
        "image": ZHIPU_FREE_IMAGE_MODELS,
        "video": ZHIPU_FREE_VIDEO_MODELS,
    },
    "dashscope": {
        "text": DASHSCOPE_FREE_TEXT_MODELS,
        "image": DASHSCOPE_FREE_IMAGE_MODELS,
        "video": DASHSCOPE_FREE_VIDEO_MODELS,
    },
    "openai": {
        "text": (),
        "image": (),
        "video": (),
    },
}


class FreeModelPolicyError(ValueError):
    """当尝试调用未列入免费/低风险白名单的付费模型时抛出。"""


@dataclass(frozen=True)
class LLMRouteTarget:
    """单个经过严格白名单校验的文本大模型调用目标。"""

    provider: Literal["zhipu", "dashscope", "openai"]
    model: str
    base_url: str
    api_key: str


def is_strict_free_mode() -> bool:
    """默认开启严格免费白名单保护，防止 Demo 测试阶段误用付费或已下架免费额度的模型。"""
    raw = os.environ.get("SINGSING_STRICT_FREE_MODELS", "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def detect_provider(base_url: str = "", explicit_provider: str | None = None) -> Literal["zhipu", "dashscope", "openai"]:
    """根据显式参数或 Base URL 识别模型服务商。"""
    if explicit_provider:
        norm = explicit_provider.strip().lower()
        if norm in {"zhipu", "bigmodel", "glm"}:
            return "zhipu"
        if norm in {"dashscope", "qwen", "qwfree", "bailian", "aliyun"}:
            return "dashscope"
        if norm in {"openai", "custom"}:
            return "openai"

    url = (base_url or "").strip().lower()
    if "bigmodel.cn" in url or "z.ai" in url:
        return "zhipu"
    if "dashscope" in url or "aliyuncs.com" in url:
        return "dashscope"
    return "openai"


def get_allowed_free_models(
    provider: str,
    *,
    modality: Literal["text", "image", "video"] = "text",
) -> tuple[str, ...]:
    norm = detect_provider("", provider) if provider not in _CANONICAL_LOOKUP else provider
    return _CANONICAL_LOOKUP.get(norm, {}).get(modality, ())


def validate_model_access(
    provider: str,
    model: str,
    *,
    modality: Literal["text", "image", "video"] = "text",
    strict: bool | None = None,
) -> str:
    """校验指定服务商与模型是否被允许调用，返回规范化后的官方 Model ID。"""
    norm_provider = provider if provider in _CANONICAL_LOOKUP else detect_provider("", provider)
    clean_model = (model or "").strip()
    if not clean_model:
        raise FreeModelPolicyError(f"未指定模型名称（provider={norm_provider}, modality={modality}）。")

    enforce = is_strict_free_mode() if strict is None else strict
    allowed = get_allowed_free_models(norm_provider, modality=modality)
    lower_map = {m.lower(): m for m in allowed}

    if clean_model.lower() in lower_map:
        return lower_map[clean_model.lower()]

    if not enforce:
        return clean_model

    if not allowed:
        raise FreeModelPolicyError(
            f"[严格免费守卫已拦截] provider='{norm_provider}' 在 modality='{modality}' 下没有任何白名单免费模型，"
            f"已拒绝调用 '{clean_model}'。\n"
            f"提示：文本请用智谱 {list(ZHIPU_FREE_TEXT_MODELS)} 或百炼 {list(DASHSCOPE_FREE_TEXT_MODELS)}；"
            f"生图请用本机 RTX GPU (`--backend local`) 或智谱 `{ZHIPU_FREE_IMAGE_MODELS[0]}`；"
            f"视频请用智谱 `{ZHIPU_FREE_VIDEO_MODELS[0]}`。"
        )

    raise FreeModelPolicyError(
        f"[严格免费守卫已拦截] 模型 '{clean_model}' (provider='{norm_provider}', modality='{modality}') "
        f"不在官方免费白名单中（可能是付费变体如 FlashX / Max / 旗舰版，或免费额度已下架）。\n"
        f"当前仅允许使用：{list(allowed)}"
    )


def resolve_director_targets(
    *,
    provider: str | None = None,
    model: str | None = None,
    strict: bool | None = None,
) -> list[LLMRouteTarget]:
    """按严格白名单解析 AI 导演候选调用链（自动支持同平台/跨平台免费回退）。"""
    enforce = is_strict_free_mode() if strict is None else strict
    pref_provider = (provider or os.environ.get("SINGSING_LLM_PROVIDER", "auto")).strip().lower()
    pref_model = (model or os.environ.get("SINGSING_LLM_MODEL", "")).strip()

    zhipu_key = os.environ.get("ZHIPU_API_KEY", "").strip()
    zhipu_url = os.environ.get("ZHIPU_BASE_URL", ZHIPU_DEFAULT_BASE_URL).strip() or ZHIPU_DEFAULT_BASE_URL

    dash_key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    dash_url = os.environ.get("DASHSCOPE_BASE_URL", DASHSCOPE_DEFAULT_BASE_URL).strip() or DASHSCOPE_DEFAULT_BASE_URL

    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    openai_url = os.environ.get("OPENAI_BASE_URL", "").strip()

    # 若用户仅在 OPENAI_API_KEY/OPENAI_BASE_URL 中配置了 Key，也通过域名自动识别到对应平台
    if openai_key and openai_url:
        detected = detect_provider(openai_url)
        if detected == "zhipu" and not zhipu_key:
            zhipu_key, zhipu_url = openai_key, openai_url
        elif detected == "dashscope" and not dash_key:
            dash_key, dash_url = openai_key, openai_url

    targets: list[LLMRouteTarget] = []

    def _append_zhipu(primary: str | None) -> None:
        if not zhipu_key:
            return
        candidates = ([primary] if primary else []) + [
            m for m in ZHIPU_FREE_TEXT_MODELS if m.lower() != (primary or "").lower()
        ]
        for m in candidates:
            canon = validate_model_access("zhipu", m, modality="text", strict=enforce)
            targets.append(LLMRouteTarget("zhipu", canon, zhipu_url, zhipu_key))

    def _append_dashscope(primary: str | None) -> None:
        if not dash_key:
            return
        chosen = primary or DASHSCOPE_FREE_TEXT_MODELS[0]
        canon = validate_model_access("dashscope", chosen, modality="text", strict=enforce)
        targets.append(LLMRouteTarget("dashscope", canon, dash_url, dash_key))
        if not primary:
            # 第二顺位仅用用完即停的 DeepSeek 蒸馏免费模型兜底，不碰高价 Qwen 模型
            for m in ("deepseek-r1-distill-llama-70b",):
                canon2 = validate_model_access("dashscope", m, modality="text", strict=enforce)
                targets.append(LLMRouteTarget("dashscope", canon2, dash_url, dash_key))

    if pref_provider in {"zhipu", "bigmodel", "glm"}:
        _append_zhipu(pref_model or None)
    elif pref_provider in {"dashscope", "qwen", "qwfree", "bailian", "aliyun"}:
        _append_dashscope(pref_model or None)
    elif pref_provider in {"openai", "custom"}:
        if openai_key and openai_url:
            det = detect_provider(openai_url)
            chosen = pref_model or (ZHIPU_FREE_TEXT_MODELS[0] if det == "zhipu" else DASHSCOPE_FREE_TEXT_MODELS[0])
            canon = validate_model_access(det, chosen, modality="text", strict=enforce)
            targets.append(LLMRouteTarget(det, canon, openai_url, openai_key))
    else:
        # auto 模式：绝对优先永久 0 元的智谱 Flash 梯队；若显式指定了百炼模型名则优先百炼
        if pref_model and pref_model.lower() in {m.lower() for m in DASHSCOPE_FREE_TEXT_MODELS}:
            _append_dashscope(pref_model)
            _append_zhipu(None)
        elif pref_model:
            # 显式模型名：按白名单归属路由，若未归属直接触发 FreeModelPolicyError
            if pref_model.lower() in {m.lower() for m in ZHIPU_FREE_TEXT_MODELS}:
                _append_zhipu(pref_model)
                _append_dashscope(None)
            elif zhipu_key:
                # 在严格模式下由 validate_model_access 拦截非白名单模型（例如 glm-5.4 / qwen4-max）
                det = "zhipu" if "glm" in pref_model.lower() else ("dashscope" if dash_key else "openai")
                validate_model_access(det, pref_model, modality="text", strict=enforce)
                if not enforce:
                    targets.append(LLMRouteTarget(det, pref_model, zhipu_url if det == "zhipu" else dash_url, zhipu_key if det == "zhipu" else dash_key))
            elif openai_key:
                det = detect_provider(openai_url)
                canon = validate_model_access(det, pref_model, modality="text", strict=enforce)
                targets.append(LLMRouteTarget(det, canon, openai_url or ZHIPU_DEFAULT_BASE_URL, openai_key))
        else:
            _append_zhipu(None)
            _append_dashscope(None)
            if not targets and openai_key:
                det = detect_provider(openai_url)
                fallback_model = ZHIPU_FREE_TEXT_MODELS[0] if det == "zhipu" else (DASHSCOPE_FREE_TEXT_MODELS[0] if det == "dashscope" else "gpt-4o-mini")
                canon = validate_model_access(det, fallback_model, modality="text", strict=enforce)
                targets.append(LLMRouteTarget(det, canon, openai_url, openai_key))

    return targets
