"""Singsing SDD lifecycle hook gate (SessionStart briefing & PreToolUse guard)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PKG_ROOT = REPO_ROOT / "src" / "singsing"
SDD_ROOT = REPO_ROOT / ".sdd"

LOWER_LAYERS = ("prep", "audio", "director", "engines", "render", "export")
CONTRACT_FILES = {
    "schemas.py",
    "cli.py",
    "llm_policy.py",
    "config.py",
    "studio/server.py",
}

FEATURE_MAP: list[tuple[str, str]] = [
    ("prep/", "singer-prep-and-avatar"),
    ("engines/liveportrait", "singer-prep-and-avatar"),
    ("audio/", "audio-lyrics-timeline"),
    ("director/", "ai-director-and-quota-guard"),
    ("llm_policy.py", "ai-director-and-quota-guard"),
    ("engines/", "story-visual-generation"),
    ("render/", "mv-compositor-and-export"),
    ("export/", "mv-compositor-and-export"),
    ("studio/", "creation-studio-ui"),
]

SHELL_TRUE_RE = re.compile(r"(?m)^[^#\n]*\bshell\s*=\s*True\b")
REVERSE_IMPORT_RE = re.compile(
    r"(?m)^\s*(?:from|import)\s+singsing\.(?:cli|studio)\b"
)
PUBLIC_BIND_RE = re.compile(
    r"""(?i)\bhost\b\s*[:=]\s*["'](?:0\.0\.0\.0|::)["']"""
)
SECRET_LITERAL_RE = re.compile(
    r"""(?:sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{35}|ghp_[A-Za-z0-9]{36}|AKIA[0-9A-Z]{16})"""
)


def _resolve_repo_relative(raw_path: str, cwd: str | None) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        base = Path(cwd) if cwd else REPO_ROOT
        candidate = (base / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        candidate.relative_to(REPO_ROOT.resolve())
        return candidate
    except ValueError:
        return None


def _map_feature_dir(rel_under_pkg: str) -> str | None:
    norm = rel_under_pkg.replace("\\", "/")
    for prefix, feature in FEATURE_MAP:
        if norm.startswith(prefix):
            return feature
    return None


def handle_session_start() -> dict:
    specs: list[str] = []
    missing_plan: list[str] = []
    if SDD_ROOT.exists():
        for entry in sorted(SDD_ROOT.iterdir()):
            if entry.is_dir() and (entry / "spec.md").exists():
                specs.append(entry.name)
                if not (entry / "plan.md").exists() or not (entry / "tasks.md").exists():
                    missing_plan.append(entry.name)

    gap_note = (
        f"；待补齐 plan/tasks: {', '.join(missing_plan)}"
        if missing_plan
        else "；全部模块 plan/tasks 已对齐"
    )
    msg = (
        f"[SDD 三层联防已启用] 宪法 v1.1.0 | 权威目录 `.sdd/`（{len(specs)} 份 spec{gap_note}）。"
        "改动 `schemas.py` / `cli.py` / `llm_policy.py` / `studio/server.py` 前须先改 Spec；"
        "提交前运行 `uv run --extra dev pytest`。"
    )
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}


def handle_pre_tool_use(payload: dict) -> dict:
    tool_call = payload.get("toolCall") or {}
    tool_name = (tool_call.get("name") or "").lower()
    if tool_name not in {"write_file", "edit_file"}:
        return {"decision": "allow"}

    args = tool_call.get("args") or {}
    raw_path = args.get("Path") or args.get("path") or ""
    target = _resolve_repo_relative(str(raw_path), payload.get("cwd"))
    if target is None:
        return {"decision": "allow"}

    try:
        rel_pkg = target.relative_to(SRC_PKG_ROOT.resolve()).as_posix()
    except ValueError:
        # Non-src edits (e.g., .sdd/, tests/, scripts/, docs) pass directly.
        return {"decision": "allow"}

    proposed = str(args.get("Replacement") or args.get("Content") or "")

    # Constitutional redlines: hard deny immediately.
    if SHELL_TRUE_RE.search(proposed):
        return {
            "decision": "deny",
            "reason": "[SDD C-5 拦截] 严禁在子进程调用中启用 shell=True，请改为参数列表传参。",
        }

    top_layer = rel_pkg.split("/", 1)[0]
    if top_layer in LOWER_LAYERS and REVERSE_IMPORT_RE.search(proposed):
        return {
            "decision": "deny",
            "reason": (
                f"[SDD C-3 拦截] 下层模块 `{rel_pkg}` 严禁反向导入 `singsing.cli` 或 "
                "`singsing.studio`，请通过 `schemas.py` 或上层服务编排交换状态。"
            ),
        }

    if rel_pkg.startswith("studio/") and PUBLIC_BIND_RE.search(proposed):
        return {
            "decision": "deny",
            "reason": "[SDD C-6 拦截] Web Studio 严禁监听 0.0.0.0 / :: 公开地址，仅允许绑定 127.0.0.1 回环地址。",
        }

    if SECRET_LITERAL_RE.search(proposed):
        return {
            "decision": "deny",
            "reason": "[SDD C-6 拦截] 检测到疑似硬编码 API Key/Token，请改用 .env 或系统环境变量注入。",
        }

    # Contract & unmapped module gate: prompt confirmation cleanly.
    feature = _map_feature_dir(rel_pkg)
    feature_hint = f".sdd/{feature}/" if feature else ".sdd/<feature>/"
    if rel_pkg in CONTRACT_FILES:
        return {
            "decision": "ask",
            "reason": (
                f"[SDD C-12 契约门禁] 正在修改核心契约/接口文件 `src/singsing/{rel_pkg}`。"
                f"若涉及新增字段、外部命令、阈值或策略变化，请确认已先同步 {feature_hint}spec.md 与 plan.md。"
            ),
        }

    is_new_file = tool_name == "write_file" and not target.exists() and not args.get("Append")
    if is_new_file and (feature is None or not (SDD_ROOT / feature / "spec.md").exists()):
        return {
            "decision": "ask",
            "reason": (
                f"[SDD C-11/C-12 门禁] 正在新建核心源码 `src/singsing/{rel_pkg}`，"
                f"但 `{feature_hint}spec.md` 尚不存在。请确认是否已通过 Spec Kit 建档或属于临时验证。"
            ),
        }

    return {"decision": "allow"}


def evaluate(payload: dict) -> dict:
    event = payload.get("hookEventName") or ""
    if event == "SessionStart":
        return handle_session_start()
    if event == "PreToolUse":
        return handle_pre_tool_use(payload)
    return {}


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return 0

    try:
        result = evaluate(payload)
    except Exception as exc:
        sys.stderr.write(f"sdd_gate error: {exc}\n")
        result = {"decision": "allow"} if payload.get("hookEventName") == "PreToolUse" else {}

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
