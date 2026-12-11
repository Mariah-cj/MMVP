"""Agent 四节点交互会话模型与持久化状态机（独立存储于 agent_session.json）。"""

from __future__ import annotations

import time
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from singsing.config import AspectRatioLiteral


class AgentCheckpoint(str, Enum):
    """外回路四节点逐步拍板检查点。"""

    IDLE = "idle"
    PROPOSAL = "proposal"
    STORYBOARD = "storyboard"
    VISUALS = "visuals"
    FINAL = "final"


class DirectorProposal(BaseModel):
    """节点 1 输出给创作者审阅拍板的《导演提案》。"""

    title: str = ""
    creative_mode: Literal["story_narrative", "stage_atmosphere"] = "story_narrative"
    visual_style_zh: str = "日系治愈手绘水彩"
    aspect_ratio: AspectRatioLiteral = "9:16"
    virtual_module_enabled: bool = True
    summary_zh: str = ""
    mood_arc: list[str] = Field(default_factory=list)
    recommended_shot_count: int = Field(default=4, ge=1)
    rationale_zh: str = ""


class ChatMessage(BaseModel):
    """对话流单条消息（支持附带结构化提案/拍板确认卡片）。"""

    role: Literal["user", "assistant", "system"]
    content: str
    checkpoint: AgentCheckpoint = AgentCheckpoint.IDLE
    timestamp: float = Field(default_factory=time.time)
    card: dict[str, Any] | None = None


class AgentSession(BaseModel):
    """单工程独立 Agent 会话持久化状态（映射为 agent_session.json）。"""

    version: str = "1.0"
    run_id: str = ""
    checkpoint: AgentCheckpoint = AgentCheckpoint.IDLE
    user_intent: str = ""
    proposal: DirectorProposal | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    pending_confirmation: bool = False
    last_critic_report: dict[str, Any] | None = None
    degradations: list[str] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path | str) -> "AgentSession":
        fp = Path(path)
        if not fp.exists():
            return cls()
        return cls.model_validate_json(fp.read_text(encoding="utf-8"))

    def save(self, path: Path | str) -> Path:
        fp = Path(path)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(self.model_dump_json(indent=2, exclude_none=False), encoding="utf-8")
        return fp

    def append_message(
        self,
        role: Literal["user", "assistant", "system"],
        content: str,
        *,
        card: dict[str, Any] | None = None,
    ) -> ChatMessage:
        msg = ChatMessage(
            role=role,
            content=content,
            checkpoint=self.checkpoint,
            card=card,
        )
        self.messages.append(msg)
        if len(self.messages) > 60:
            self.messages = self.messages[-60:]
        return msg
