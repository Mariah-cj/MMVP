"""AI 导演与分镜视觉提示词生成器（Level 3）。

设计准则（对标视觉调研系列 01）：
1. 9:16 构图法则：故事主体压在中下 35%~65%，上方 45%+ 留给水彩天空/云海/星河，
   且根据每镜的 frame_position 自动将故事主体摆在相框的视觉对侧（左下相框→主体偏右，右下相框→主体偏左）；
2. 画风一致性锚点：全局锁定日系治愈水彩 + 暖棕细线稿 + 纸纹肌理 + 意境剪影/背影（规避多余正脸细节）；
3. 双轨可用：配置 OPENAI_API_KEY 时调用云端 OpenAI 兼容 LLM 返回严格 JSON；
   未配置或传 --offline 时使用内置情绪色板与意象库生成高质量英文 Prompt，确保零门槛跑通。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from rich.console import Console

from singsing.llm_policy import (
    FreeModelPolicyError,
    LLMRouteTarget,
    resolve_director_targets,
    validate_model_access,
)
from singsing.schemas import CameraMotion, FramePosition, Project, Shot

console = Console()

STYLE_ANCHOR_EN = (
    "Japanese healing watercolor storybook illustration, Studio Ghibli pastel watercolor wash, "
    "delicate warm-brown pencil linework, cold-press watercolor paper texture, low saturation, "
    "soft diffused light, poetic atmosphere, distant atmospheric perspective"
)

# 按关键词映射经典治愈意象（离线导演兜底，兼容《我记得》及通用抒情华语翻唱）
# 注意：更具体的复合意象（如 剪刀/站在一起）放前面，避免被通用词（如 行李）提前拦截
_IMAGERY_RULES: list[tuple[tuple[str, ...], str, str, str]] = [
    (
        ("故去", "路上", "遇到", "多年", "相遇"),
        "薄雾柔和的林荫小路尽头，温暖晨光里浮现一位熟悉而温柔的远去故人身影，微风拂动路旁草叶与光尘",
        "soft misty sunlit tree-lined path, gentle warm morning light revealing a familiar graceful silhouette ahead on the road, drifting golden dust motes and swaying roadside grass",
        "#D8C7AE",
    ),
    (
        ("马尾", "年轻", "长发", "发丝", "扎着"),
        "暖金色逆光微风中，一位年轻女子扎着轻盈的过肩马尾静立光晕中，柔和发丝与衣角随风轻轻飘扬",
        "warm golden backlit watercolor meadow, graceful young woman with flowing shoulder-length ponytail seen in gentle side profile, wind softly lifting hair strands and light dress hem",
        "#EAC9A6",
    ),
    (
        ("露出", "笑", "微笑", "眼神", "温柔"),
        "柔和暖杏光斑洒在熟悉的窗台与微风花影间，剪影回眸扬起温暖治愈的弧度，金色阳光如涟漪散开",
        "warm apricot sunlight dappled through breezy flower petals, gentle silhouette turning slightly in glowing sunlit halo with serene warm smile ambiance, floating golden bokeh light",
        "#F5D4A0",
    ),
    (
        ("成长", "故事", "讲了", "小时候", "童年", "牵手"),
        "暖黄旧街巷与斑驳树影间，大小两个温暖背影沿着记忆长路并肩缓步前行，泛黄相片般的记忆光瓣飘起",
        "nostalgic golden-hour quiet lane beneath dappled tree shade, mother and child silhouettes walking hand in hand along memory path, glowing sepia petals and drifting warm light",
        "#E9C298",
    ),
    (
        ("墓碑", "名字", "永恒", "石碑"),
        "宁静青蓝暮色山坡上，刻满思念印记的石碑前摆放着一束淡白野花，温柔星光与萤火缓缓升向天际",
        "quiet misty hillside at twilight, weathered stone memorial framed by soft white wildflowers and warm candle glow, delicate luminous fireflies rising toward deep starry sky",
        "#7E8FB8",
    ),
    (
        ("剪刀", "站在一起", "告别", "同行", "人群", "桥"),
        "暖米与淡琥珀晨雾石桥边，几个温柔小巧的背影剪影静立光晕中，轻盈丝带与光尘随风升空",
        "warm ivory and misty amber watercolor morning sky, quiet misty stone bridge with gentle distant back-view silhouettes, weightless glowing ribbons and dust motes drifting upward",
        "#E6D3B8",
    ),
    (
        ("闪电", "光圈", "雷", "光", "霓虹"),
        "暮紫与淡蓝梦境夜空，云层高处闪过柔和银白微光，柔金光环在薄雾山影间轻盈浮现",
        "dreamy lavender-indigo twilight watercolor sky, delicate distant silver lightning shimmer high in clouds, floating warm golden-white luminous halo rings above misty hills",
        "#9EA8D6",
    ),
    (
        ("行李", "尼罗河", "海", "船", "河", "渡"),
        "淡青蓝水彩云海与平静水面，孤舟载着小小旧行李箱与微弱提灯缓缓漂行",
        "vast pale cerulean watercolor sky with drifting white clouds in upper half, calm misty river surface, tiny wooden boat carrying a vintage leather suitcase and warm lantern",
        "#B8C8E8",
    ),
    (
        ("擦拭", "脑袋", "返回", "记忆", "忘记", "风", "吹"),
        "暖杏夕阳余晖微风中，山坡小背影静望天际，发光蒲公英与回忆光瓣缓缓飘向广阔天空",
        "warm apricot-peach watercolor sunset sky upper half, solitary small back-view silhouette on grassy hilltop facing breeze, glowing dandelion seeds and golden petals drifting into sky",
        "#F2C69B",
    ),
    (
        ("声音", "确定是你", "屋檐", "回家", "炊烟", "夕阳", "树林", "山坡", "枣树"),
        "金色黄昏小镇屋檐与温柔炊烟，一扇亮着暖光的窗与蜿蜒小路在暮色微风中静候归人",
        "golden-hour warm honey-amber watercolor sunset sky, silhouetted tiled-roof cottages on quiet hillside, curling white chimney smoke, one warm glowing amber window and lantern",
        "#F6CFA0",
    ),
    (
        ("记得", "星河", "星空", "圆圈", "相见", "夜", "梦", "重逢", "墓碑", "灯火"),
        "深暮蓝星河与粉白地平线柔光，平静湖面倒映满天星辉，远岸一盏温暖小屋灯光静静守候",
        "deep indigo twilight starry milky way watercolor sky upper 65 percent, soft pastel pink-ivory horizon glow, calm mirror lake reflection, single tiny warm golden cottage lamp on far shore",
        "#6E82B4",
    ),
]


@dataclass(frozen=True)
class DirectResult:
    """AI 导演拆镜执行结果。"""

    project_path: Path
    updated_shots: int
    skipped_locked: int
    backend: str


def _composition_hint_for_slot(pos: FramePosition) -> str:
    if pos == FramePosition.STAGE_CENTER:
        return "minimalist pure blank warm ivory watercolor paper wash, soft airy open space around center, serene empty memory canvas"
    if pos == FramePosition.BOTTOM_LEFT:
        return "upper 48 percent open airy sky negative space, visual focal subject composed on lower-right third"
    if pos == FramePosition.BOTTOM_RIGHT:
        return "upper 48 percent open airy sky negative space, visual focal subject composed on lower-left third"
    if pos == FramePosition.CENTER_FOCUS:
        return "symmetrical serene composition, vast luminous sky filling upper 60 percent, calm distant horizon in lower third"
    return "upper 45 percent airy sky negative space, balanced poetic landscape composition in lower middle"


def _inject_character_card(prompt_en: str, card_en: str, shot: Shot) -> str:
    """将全局固定角色外观卡锚点注入非空白分镜的英文 Prompt，避免多镜角色外貌漂移。"""
    clean_card = card_en.strip().strip(",")
    if not clean_card:
        return prompt_en
    if shot.frame_position == FramePosition.STAGE_CENTER and not (shot.lyric_text or "").strip():
        return prompt_en
    # 检查前 2 个核心特征短语是否已存在于 prompt_en 中，避免重复拼接
    probes = [seg.strip().lower() for seg in clean_card.split(",") if len(seg.strip()) >= 4][:2]
    low_prompt = prompt_en.lower()
    if probes and all(p in low_prompt for p in probes):
        return prompt_en
    return f"{clean_card}, {prompt_en}"


def _offline_direct_shot(
    shot: Shot,
    idx: int,
    total: int,
    *,
    story_concept: str = "",
    character_card_zh: str = "",
    character_card_en: str = "",
) -> tuple[str, str, str]:
    """根据歌词意象、全片故事构思、全局角色卡与相框位置生成中英文描述与情绪主色。"""
    text = shot.lyric_text or ""
    if shot.frame_position == FramePosition.STAGE_CENTER and not text.strip():
        return (
            "纯净暖象牙白水彩留白画纸底景，柔光晕染，留出呼吸空白突显主角回忆母亲的神态表情",
            f"minimalist blank warm ivory watercolor paper background, subtle soft cream light wash, completely empty clean scenery, no objects, {STYLE_ANCHOR_EN}",
            "#F6F0E3",
        )

    matched_rule: tuple[str, str, str] | None = None
    for keywords, desc_zh, core_en, color in _IMAGERY_RULES:
        if any(k in text for k in keywords):
            matched_rule = (desc_zh, core_en, color)
            break

    if matched_rule is None:
        # 按全曲情绪弧线兜底（淡青 → 暖杏 → 柔米 → 暮蓝星河）
        fallback_idx = min(len(_IMAGERY_RULES) - 1, int(round(idx / max(1, total - 1) * (len(_IMAGERY_RULES) - 1))))
        _, desc_zh, core_en, color = _IMAGERY_RULES[fallback_idx]
    else:
        desc_zh, core_en, color = matched_rule

    if any(k in story_concept for k in ("母亲", "妈妈", "母爱", "童年")):
        desc_zh = f"关于母亲的回忆：{desc_zh}"
        core_en = f"{core_en}, tender childhood memory with mother, nostalgic maternal warmth"
    if character_card_zh.strip():
        desc_zh = f"[{character_card_zh.strip()}] {desc_zh}"

    comp_hint = _composition_hint_for_slot(shot.frame_position)
    prompt_en = f"{core_en}, {comp_hint}, {STYLE_ANCHOR_EN}"
    prompt_en = _inject_character_card(prompt_en, character_card_en, shot)
    return desc_zh, prompt_en, color


def _strip_reasoning_wrappers(content: str) -> str:
    """去除推理模型 <think> 草稿、Markdown 代码块与多余引号包裹。"""
    cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()
    return cleaned.strip().strip('"').strip("'")


def _extract_json_object(content: str) -> dict:
    """兼容推理模型（去除 <think>...</think> 与 Markdown 代码块）提取严格 JSON 对象。"""
    cleaned = _strip_reasoning_wrappers(content)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", cleaned, flags=re.S)
    if not m:
        raise ValueError(f"模型输出中未找到有效 JSON 对象: {cleaned[:160]}")
    parsed = json.loads(m.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的顶层 JSON 不是对象")
    return parsed


def _post_chat_completion(
    target: LLMRouteTarget,
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 2048,
    temperature: float = 0.6,
    expect_json: bool = False,
    timeout: int = 45,
) -> str:
    """统一经过白名单验证的 OpenAI 兼容对话请求 helper。"""
    safe_model = validate_model_access(target.provider, target.model, modality="text")
    endpoint = target.base_url.rstrip("/") + "/chat/completions"
    payload: dict = {
        "model": safe_model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    is_reasoning_only = safe_model in {"glm-z1-flash", "deepseek-r1-distill-llama-70b", "deepseek-r1-distill-qwen-1.5b"}
    if expect_json and not is_reasoning_only:
        payload["response_format"] = {"type": "json_object"}
    if target.provider == "zhipu" and safe_model == "glm-4.7-flash":
        payload["thinking"] = {"type": "disabled"}
    elif target.provider == "dashscope" and safe_model == "qwen3.8-flash":
        payload["enable_thinking"] = False

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {target.api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8"))

    return (raw["choices"][0]["message"].get("content") or "").strip()


_ZH_TO_EN_HINTS: tuple[tuple[str, str], ...] = (
    ("母亲", "gentle young mother"),
    ("妈妈", "warm loving mother"),
    ("童年", "nostalgic childhood memory"),
    ("外婆", "kind silver-haired grandmother"),
    ("小猪", "cute cartoon piglet silhouette"),
    ("女孩", "young girl"),
    ("少年", "slender boy"),
    ("碎花裙", "pale floral sundress"),
    ("米色", "warm cream beige tones"),
    ("红连帽", "red hooded jacket"),
    ("帽子", "knitted hat"),
    ("围巾", "soft knitted scarf"),
    ("眼镜", "round glasses"),
    ("短发", "short neat hair"),
    ("长发", "soft flowing hair"),
    ("马尾", "gentle ponytail"),
    ("水彩", "Japanese healing watercolor style"),
    ("星河", "starry milky way sky"),
    ("星空", "twilight starry night sky"),
    ("湖面", "calm mirror lake reflection"),
    ("小舟", "tiny wooden boat on misty river"),
    ("行李", "vintage leather suitcase"),
    ("灯火", "warm glowing lantern light"),
    ("小屋", "cozy hillside cottage"),
    ("草坪", "sunlit grassy meadow"),
    ("山坡", "breezy green hillside"),
    ("石桥", "quiet stone bridge in morning mist"),
    ("夕阳", "golden amber sunset sky"),
    ("黄昏", "warm honey twilight glow"),
    ("晨雾", "soft ivory morning mist"),
    ("蒲公英", "drifting golden dandelion seeds"),
    ("雨", "soft misty rainlight"),
    ("海", "vast calm pastel sea"),
    ("火车", "nostalgic vintage train window"),
)


def _offline_translate_zh_to_en(text_zh: str, *, kind: Literal["character", "scene"] = "scene") -> str:
    clean = text_zh.strip()
    if not clean:
        return ""
    matched = [en for zh, en in _ZH_TO_EN_HINTS if zh in clean]
    # 去重保序
    deduped = list(dict.fromkeys(matched))
    if kind == "character":
        core = ", ".join(deduped) if deduped else "warm storybook protagonist silhouette, distinct signature outfit and hair"
        return f"consistent character appearance anchor: {core}, back-view or distant poetic figure"
    core = ", ".join(deduped) if deduped else "warm nostalgic storybook scene, soft pastel horizon and drifting light motes"
    return f"{core}, serene poetic atmosphere"


def translate_zh_to_prompt_en(
    text_zh: str,
    *,
    kind: Literal["character", "scene"] = "scene",
    offline: bool = False,
    provider: str | None = None,
    model: str | None = None,
) -> str:
    """将中文角色外观卡或中文画面描述自动翻译为英文生图提示词（前端零英文输入）。"""
    clean = text_zh.strip()
    if not clean:
        return ""

    load_dotenv(override=False)
    if not offline:
        targets = resolve_director_targets(provider=provider, model=model)
        role_hint = (
            "concise comma-separated English visual character appearance anchor (12-28 words, no negative prompts)"
            if kind == "character"
            else "concise English watercolor illustration prompt (20-45 words, no 'no ...' negative phrases)"
        )
        system_prompt = (
            f"Translate the Chinese visual description into a {role_hint}. "
            "Output ONLY the plain English phrase without quotes, explanations, or markdown."
        )
        for target in targets:
            try:
                content = _post_chat_completion(
                    target,
                    system_prompt=system_prompt,
                    user_prompt=clean,
                    max_tokens=256,
                    temperature=0.3,
                    expect_json=False,
                    timeout=20,
                )
                cleaned = _strip_reasoning_wrappers(content).replace("\n", " ").strip()
                if cleaned and any("a" <= ch.lower() <= "z" for ch in cleaned):
                    return cleaned
            except FreeModelPolicyError:
                raise
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
                continue

    return _offline_translate_zh_to_en(clean, kind=kind)


def _normalize_expanded_zh(raw: str, *, field: Literal["story", "char"], seed_text: str) -> str:
    """确保中文扩写结果稳定落在 150~300 字之间，句尾自然收束。"""
    cleaned = re.sub(r"\s+", " ", _strip_reasoning_wrappers(raw)).strip()
    cleaned = re.sub(r"^(?:扩写结果|故事构思|角色描述)[：:]\s*", "", cleaned).strip()

    story_fillers = [
        "清晨薄雾在淡青色天际缓缓散开，微风拂过熟悉的旧木窗与青石小路，细碎光尘在空气中轻盈浮沉，牵引出深藏记忆深处的温暖旧事。",
        "随着旋律由轻声低吟推向开阔副歌，画面色调从柔和晨曦渐变为暖杏黄昏，远处的剪影并肩走过微光桥头，带着淡淡的思念却充满治愈的力量。",
        "当夜幕与星河在平静湖面悄然倒映，一盏温暖微光在远岸静静亮起，将那些未能说出口的牵挂与重逢的期盼温柔安放进手绘水彩纸纹之中。",
    ]
    char_fillers = [
        "整体造型采用低饱和暖色调日系手绘水彩质感，搭配细腻的暖棕色铅笔轮廓线与冷压纸纹肌理，让服饰褶皱与发丝光影柔和自然。",
        "角色举止安静温柔且富有故事感，微风吹动衣角与发梢时流露出怀旧而真诚的情绪，即使仅以远景背影或侧面剪影入画也能一眼辨识。",
        "衣着色彩与配饰细节在全片各个镜头中保持高度统一，与周围的晨雾、落日余晖以及夜晚星辉形成温柔呼应，增强整体绘本般的叙事连贯性。",
    ]

    if not cleaned:
        cleaned = (
            f"围绕「{seed_text.strip() or '温柔记忆与重逢'}」展开一段细腻治愈的画卷。"
            if field == "story"
            else f"主角设定基于「{seed_text.strip() or '温柔清新的绘本少年感形象'}」展开细节刻画。"
        )

    fillers = story_fillers if field == "story" else char_fillers
    idx = 0
    while len(cleaned) < 165 and idx < len(fillers):
        if cleaned and cleaned[-1] not in "。！？…":
            cleaned += "。"
        cleaned += fillers[idx]
        idx += 1

    # 极端短输入兜底补足至 >= 155 字
    if len(cleaned) < 155:
        extra = (
            "全片节奏舒缓克制，光影流转顺滑自然，每一帧都像翻开一页泛黄却被珍藏多年的手工相册，静静诉说时间里不变的陪伴与守候。"
            if field == "story"
            else "面部神态保持克制柔和，眼神清澈微亮，在逆光与暖灯映照下散发安心温度，确保跨分镜连续绘制时不发生外貌与服装漂移。"
        )
        cleaned = (cleaned + ("。" if cleaned[-1] not in "。！？…" else "") + extra)

    if len(cleaned) > 295:
        clipped = cleaned[:292]
        last_stop = max(clipped.rfind("。"), clipped.rfind("！"), clipped.rfind("？"))
        if last_stop >= 155:
            cleaned = clipped[: last_stop + 1]
        else:
            cleaned = clipped.rstrip("，、； ") + "。"

    return cleaned


def expand_creative_prompt(
    field: Literal["story", "char"],
    text: str,
    *,
    offline: bool = False,
    provider: str | None = None,
    model: str | None = None,
) -> tuple[str, str]:
    """将创作者的一句话简短想法扩写为 150~300 字中文描述（经 llm_policy 严格白名单路由）。"""
    seed = text.strip()
    if not seed:
        raise ValueError("请先输入一句简短想法或关键词后再点击「提示词扩写」。")

    load_dotenv(override=False)
    if not offline:
        targets = resolve_director_targets(provider=provider, model=model)
        if field == "story":
            system_prompt = (
                "你是资深治愈系翻唱 MV 故事策划。请把创作者提供的一句话故事构思，扩写为 180~260 个汉字的完整中文故事线，"
                "包含开头氛围、中段记忆意象变化与结尾情绪升华。要求纯中文叙述、分段自然或流畅一段话，严禁输出英文、标题、项目符号或字数说明。"
            )
        else:
            system_prompt = (
                "你是日系水彩绘本角色设定师。请把创作者提供的一句话角色想法，扩写为 180~260 个汉字的中文固定角色外观卡，"
                "明确外貌轮廓、发型、服装款式与主配色、标志性配饰以及神态性格细节，用于保证全片人物连续性。要求纯中文叙述，严禁输出英文或字数说明。"
            )

        for target in targets:
            try:
                content = _post_chat_completion(
                    target,
                    system_prompt=system_prompt,
                    user_prompt=f"请基于以下简短输入扩写为 180~260 字中文内容：\n{seed}",
                    max_tokens=768,
                    temperature=0.7,
                    expect_json=False,
                    timeout=30,
                )
                normalized = _normalize_expanded_zh(content, field=field, seed_text=seed)
                if 150 <= len(normalized) <= 300:
                    return normalized, f"{target.provider}/{target.model}"
            except FreeModelPolicyError:
                raise
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
                continue

    return _normalize_expanded_zh("", field=field, seed_text=seed), "offline-prompt-expander"


def _call_director_target(project: Project, target: LLMRouteTarget) -> dict:
    """按严格白名单校验后的目标接口调用大模型生成全片分镜 JSON。"""
    shots_brief = [
        {
            "id": s.id,
            "start": s.start,
            "end": s.end,
            "frame_position": s.frame_position.value,
            "lyric_text": s.lyric_text,
        }
        for s in project.shots
    ]
    system_prompt = (
        "你是资深日系治愈水彩手绘 MV 视觉导演。请为每个分镜输出严格 JSON 对象：\n"
        '{"story_concept":"全片一句话视觉意境","character_card_en":"英文固定人物外观锚点（如衣着颜色、发型、远景背影特征）","shots":[{"id":"shot_01","scene_description_zh":"...","prompt_en":"...","i2v_prompt":"...","mood_color":"#RRGGBB","camera_motion":"zoom_in|zoom_out|pan_left|pan_right"}]}\n'
        "构图、歌词绑定与提示词硬性约束（用于生图与图生视频 I2V）：\n"
        "1. 【逐句歌词严格对应 + 零重复】：每一镜的 scene_description_zh、prompt_en 与 i2v_prompt 必须紧扣本镜 lyric_text 的真实具体意象与剧情推进！严禁不同镜头复制粘贴或套用相同描述，每镜必须有截然不同的场景道具、人物动作、景别与光影变化；\n"
        "2. 9:16 竖屏留白：上方 45%+ 描写通透天空/云海/星河留白，核心故事主体安排在画面中上部至中下部视觉中心区（避开最底端角落小相框）；\n"
        "3. 前景相框已经放了唱歌主角，因此背景原画禁止画猪或大头自拍特写，只画与歌词呼应的回忆故事场景、道具细节与诗意远景/背影人物！frame_position=stage_center 且无歌词时只画极简空白水彩纸（minimalist blank cream watercolor paper wash, empty center）；\n"
        "4. 全局角色外观连续性：若输入了 character_card_zh，提炼英文固定角色外观锚点并保持所有非空白分镜的人物服装/发型特征一致；\n"
        "5. prompt_en 必须纯英文撰写（35~60 词），包含 Japanese healing watercolor illustration, Studio Ghibli pastel wash, delicate brown ink linework, cold-press paper texture，严禁出现 'no ...' 否定词或 pig/piglet；\n"
        "6. i2v_prompt 必须用纯英文撰写（18~35 词），明确写出肉眼清晰可见的动态运动（如人物行走/转头/挥手、发丝与衣角随风明显飘动、云海流动、花瓣/星光粒子飘升、镜头平滑推拉/横摇），严禁只写微弱静止动作。\n"
        "只返回纯 JSON，不要包含 Markdown 代码块。"
    )
    user_prompt = json.dumps(
        {
            "title": project.title,
            "artist": project.artist,
            "story_concept": project.story_concept,
            "character_card_zh": project.character_card_zh,
            "full_lyrics_context": [s["lyric_text"] for s in shots_brief if s["lyric_text"]],
            "shots": shots_brief,
        },
        ensure_ascii=False,
    )
    content = _post_chat_completion(
        target,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_tokens=2048,
        temperature=0.6,
        expect_json=True,
        timeout=45,
    )
    return _extract_json_object(content)


def direct_project_storyboard(
    project_dir: Path | str,
    *,
    concept: str | None = None,
    character_card: str | None = None,
    offline: bool = False,
    overwrite_locked: bool = False,
    provider: str | None = None,
    model: str | None = None,
) -> DirectResult:
    """为 project.json 中的所有分镜生成统一的日系水彩故事描述、注入全局角色卡英文 Prompt 与情绪色调。"""
    load_dotenv(override=False)
    proj_dir = Path(project_dir).resolve()
    pj_path = proj_dir / "project.json"
    project = Project.load(pj_path)

    if concept:
        project.story_concept = concept
    if character_card is not None:
        project.character_card_zh = character_card.strip()

    llm_map: dict[str, dict] = {}
    derived_character_en = ""
    backend = "offline-watercolor-director"
    project.apply_orchestration_to_shots()

    if not offline:
        # 若显式传入或环境变量配置了禁用模型，此处会直接抛出 FreeModelPolicyError 严厉拦截
        targets = resolve_director_targets(provider=provider, model=model)
        for target in targets:
            try:
                console.print(
                    f"[cyan]正在调用免费白名单 AI 导演[/cyan] "
                    f"(`{target.provider}/{target.model}`) 拆解 {len(project.shots)} 幕分镜..."
                )
                parsed = _call_director_target(project, target)
                if parsed.get("story_concept") and not concept:
                    project.story_concept = str(parsed["story_concept"])
                if parsed.get("character_card_en"):
                    derived_character_en = str(parsed["character_card_en"]).strip()
                for item in parsed.get("shots", []):
                    if isinstance(item, dict) and item.get("id"):
                        llm_map[str(item["id"])] = item
                if llm_map:
                    backend = f"{target.provider}/{target.model}"
                    break
            except FreeModelPolicyError:
                raise
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError) as exc:
                err_detail = str(exc)
                if isinstance(exc, urllib.error.HTTPError):
                    try:
                        err_detail = f"HTTP {exc.code}: {exc.read().decode('utf-8', 'ignore')[:180]}"
                    except Exception:
                        pass
                console.print(
                    f"[yellow]模型 {target.provider}/{target.model} 调用受限或失败（{err_detail}），尝试下一免费白名单候选...[/yellow]"
                )
        if targets and not llm_map:
            console.print("[yellow]所有免费白名单云端端点均忙碌或不可达，自动切换为内置日系水彩离线导演。[/yellow]")

    if not project.story_concept:
        project.story_concept = f"《{project.title}》日系治愈水彩绘本叙事：淡青微光 → 暖杏回忆 → 暮蓝星河。"
    if project.character_card_zh.strip() and not derived_character_en:
        derived_character_en = translate_zh_to_prompt_en(
            project.character_card_zh,
            kind="character",
            offline=offline,
            provider=provider,
            model=model,
        )

    updated = 0
    skipped = 0
    total = len(project.shots)
    seen_zh_norm: set[str] = set()
    for idx, shot in enumerate(project.shots):
        if shot.locked and not overwrite_locked:
            skipped += 1
            continue

        llm_item = llm_map.get(shot.id)
        if llm_item:
            cand_zh = str(llm_item.get("scene_description_zh") or shot.scene_description_zh).strip()
            norm_zh = re.sub(r"\s+", "", cand_zh)
            is_dup = bool(norm_zh and (shot.lyric_text or "").strip() and norm_zh in seen_zh_norm)
            if is_dup:
                # 拦截云端小模型跨镜复制粘贴雷同文案，自动切回逐句歌词差异化生成
                desc_zh, prompt_en, color = _offline_direct_shot(
                    shot,
                    idx,
                    total,
                    story_concept=project.story_concept,
                    character_card_zh=project.character_card_zh,
                    character_card_en=derived_character_en,
                )
                if re.sub(r"\s+", "", desc_zh) in seen_zh_norm and (shot.lyric_text or "").strip():
                    desc_zh = f"紧扣「{shot.lyric_text.strip()}」：{desc_zh}"
                shot.scene_description_zh = desc_zh
                shot.prompt_en = prompt_en
                shot.mood_color = color
            else:
                shot.scene_description_zh = cand_zh
                raw_prompt_en = str(llm_item.get("prompt_en") or shot.prompt_en)
                if not raw_prompt_en.strip() and shot.scene_description_zh.strip():
                    raw_prompt_en = translate_zh_to_prompt_en(
                        shot.scene_description_zh,
                        kind="scene",
                        offline=offline,
                        provider=provider,
                        model=model,
                    )
                shot.prompt_en = _inject_character_card(raw_prompt_en, derived_character_en, shot)
                if llm_item.get("mood_color"):
                    shot.mood_color = str(llm_item["mood_color"])
                if llm_item.get("i2v_prompt") and str(llm_item["i2v_prompt"]).strip():
                    shot.i2v_prompt = str(llm_item["i2v_prompt"]).strip()
            cm = llm_item.get("camera_motion")
            if cm in {m.value for m in CameraMotion}:
                shot.camera_motion = CameraMotion(cm)
        else:
            desc_zh, prompt_en, color = _offline_direct_shot(
                shot,
                idx,
                total,
                story_concept=project.story_concept,
                character_card_zh=project.character_card_zh,
                character_card_en=derived_character_en,
            )
            if re.sub(r"\s+", "", desc_zh) in seen_zh_norm and (shot.lyric_text or "").strip():
                desc_zh = f"呼应「{shot.lyric_text.strip()}」：{desc_zh}"
            shot.scene_description_zh = desc_zh
            shot.prompt_en = prompt_en
            shot.mood_color = color

        final_norm = re.sub(r"\s+", "", shot.scene_description_zh or "")
        if final_norm and (shot.lyric_text or "").strip():
            seen_zh_norm.add(final_norm)
        if shot.seed is None:
            shot.seed = 202600 + (idx + 1) * 17
        updated += 1

    # 严格保留用户在全片分镜编排视图设定的覆写参数与段落规则
    project.apply_orchestration_to_shots()
    project.save(pj_path)
    return DirectResult(
        project_path=pj_path,
        updated_shots=updated,
        skipped_locked=skipped,
        backend=backend,
    )
