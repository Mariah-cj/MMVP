"""Level 3 AI 导演模块（云端 OpenAI 兼容 LLM 拆镜 + 中文提示词扩写/中译英 + 日系治愈水彩离线规则兜底）。"""

from singsing.director.storyboard import (
    DirectResult,
    direct_project_storyboard,
    expand_creative_prompt,
    translate_zh_to_prompt_en,
)

__all__ = [
    "DirectResult",
    "direct_project_storyboard",
    "expand_creative_prompt",
    "translate_zh_to_prompt_en",
]
