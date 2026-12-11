"""Singsing 翻唱 MV 自主导演 Agent 模块。"""

from singsing.agent.analyzer import MaterialAnalysis, analyze_project_materials
from singsing.agent.critic import (
    CriticReport,
    VisionCriticHook,
    evaluate_final_render,
    evaluate_lyrics_alignment,
    evaluate_storyboard,
    evaluate_visuals,
)
from singsing.agent.events import AgentEvent, EventLedger, SnapshotStore
from singsing.agent.orchestrator import AgentOrchestrator, AgentRunSummary
from singsing.agent.planner import LocalizedEditPlan, generate_director_proposal, parse_localized_edit_intent
from singsing.agent.session import AgentCheckpoint, AgentSession, ChatMessage, DirectorProposal

__all__ = [
    "AgentCheckpoint",
    "AgentEvent",
    "AgentOrchestrator",
    "AgentRunSummary",
    "AgentSession",
    "ChatMessage",
    "CriticReport",
    "DirectorProposal",
    "EventLedger",
    "LocalizedEditPlan",
    "MaterialAnalysis",
    "SnapshotStore",
    "VisionCriticHook",
    "analyze_project_materials",
    "evaluate_final_render",
    "evaluate_lyrics_alignment",
    "evaluate_storyboard",
    "evaluate_visuals",
    "generate_director_proposal",
    "parse_localized_edit_intent",
]
