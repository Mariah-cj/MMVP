"""Automated SDD constitutional & architectural compliance checks for Singsing."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from singsing import llm_policy
from singsing.studio.server import run_studio

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PKG = REPO_ROOT / "src" / "singsing"
SDD_ROOT = REPO_ROOT / ".sdd"
SPECIFY_CONSTITUTION = REPO_ROOT / ".specify" / "memory" / "constitution.md"
HOOK_SCRIPT = REPO_ROOT / ".agents" / "hooks" / "sdd_gate.py"

LOWER_LAYERS = ("prep", "audio", "director", "engines", "render", "export")
ALL_LAYERS = LOWER_LAYERS + ("agent", "studio", "cli")
FOUNDATION_FILES = ("schemas.py", "config.py", "llm_policy.py")

# Local-only helper modules whose network access checks local model/cache availability, not cloud LLM generation.
LOCAL_ASSET_CHECK_EXEMPTIONS = {
    "engines/story_diffusers_worker.py",
}

SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"ghp_[A-Za-z0-9]{36}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]


def _iter_py_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _extract_imported_modules(tree: ast.AST) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def _extract_c_clauses(markdown: str) -> list[tuple[str, str]]:
    clauses: list[tuple[str, str]] = []
    for line in markdown.splitlines():
        m = re.match(r"^\s*-\s+\*\*(C-\d+)\*\*：(.+)$", line)
        if m:
            clauses.append((m.group(1), m.group(2).strip()))
    return clauses


def test_c3_unidirectional_layer_imports() -> None:
    """C-3: 下层业务模块禁止反向导入 cli 或 studio，基础模块禁止反向依赖上层。"""
    violations: list[str] = []

    for layer in LOWER_LAYERS:
        layer_dir = SRC_PKG / layer
        if not layer_dir.exists():
            continue
        for py_file in _iter_py_files(layer_dir):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for mod in _extract_imported_modules(tree):
                if mod == "singsing.cli" or mod.startswith("singsing.cli."):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")
                if mod == "singsing.studio" or mod.startswith("singsing.studio."):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")
                if mod == "singsing.agent" or mod.startswith("singsing.agent."):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")

    agent_dir = SRC_PKG / "agent"
    if agent_dir.exists():
        for py_file in _iter_py_files(agent_dir):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for mod in _extract_imported_modules(tree):
                if mod == "singsing.cli" or mod.startswith("singsing.cli."):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")
                if mod == "singsing.studio" or mod.startswith("singsing.studio."):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {mod}")

    for base_name in FOUNDATION_FILES:
        base_file = SRC_PKG / base_name
        if not base_file.exists():
            continue
        tree = ast.parse(base_file.read_text(encoding="utf-8"), filename=str(base_file))
        for mod in _extract_imported_modules(tree):
            for layer in ALL_LAYERS:
                if mod == f"singsing.{layer}" or mod.startswith(f"singsing.{layer}."):
                    violations.append(f"{base_file.relative_to(REPO_ROOT)} imports upper layer {mod}")

    assert not violations, "C-3 违反单向分层导入约束:\n" + "\n".join(violations)


def test_c5_no_shell_true_or_os_system() -> None:
    """C-5: 全仓 src/ 与 hooks 禁止出现 shell=True 或 os.system。"""
    violations: list[str] = []
    scan_roots = [SRC_PKG, REPO_ROOT / ".agents" / "hooks"]

    for root in scan_roots:
        if not root.exists():
            continue
        for py_file in _iter_py_files(root):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for kw in node.keywords:
                    if kw.arg == "shell":
                        if not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                            violations.append(
                                f"{py_file.relative_to(REPO_ROOT)}:{node.lineno} uses non-False shell=..."
                            )
                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                    and node.func.attr == "system"
                ):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno} calls os.system")

    assert not violations, "C-5 违反子进程安全约束:\n" + "\n".join(violations)


def test_c6_no_hardcoded_secrets_and_studio_loopback_only() -> None:
    """C-6: 源码禁止硬编码密钥；Web Studio 默认且仅允许监听本机回环地址。"""
    secret_hits: list[str] = []
    public_bind_hits: list[str] = []

    for py_file in _iter_py_files(SRC_PKG):
        rel = py_file.relative_to(SRC_PKG).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for pat in SECRET_PATTERNS:
                    if pat.search(node.value):
                        secret_hits.append(f"{rel}:{node.lineno}")
                if rel.startswith("studio/") and node.value in {"0.0.0.0", "::"}:
                    public_bind_hits.append(f"{rel}:{node.lineno} -> {node.value!r}")

    assert not secret_hits, f"C-6 疑似硬编码密钥: {secret_hits}"
    assert not public_bind_hits, f"C-6 Studio 存在非回环地址字面量: {public_bind_hits}"

    with pytest.raises(ValueError, match="127.0.0.1"):
        run_studio(REPO_ROOT, host="0.0.0.0", port=8765)


def test_c7_cloud_clients_routed_via_llm_policy_and_strict_free_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """C-7: 默认开启严格免费白名单；所有云端生文/生图/生视频模块必须接入 llm_policy。"""
    monkeypatch.delenv("SINGSING_STRICT_FREE_MODELS", raising=False)
    assert llm_policy.is_strict_free_mode() is True

    network_libs = {"urllib.request", "httpx", "requests", "openai", "zhipuai", "dashscope"}
    unguarded: list[str] = []

    for py_file in _iter_py_files(SRC_PKG):
        rel = py_file.relative_to(SRC_PKG).as_posix()
        if rel in LOCAL_ASSET_CHECK_EXEMPTIONS:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        imports = _extract_imported_modules(tree)
        uses_net = any(
            mod == lib or mod.startswith(f"{lib}.")
            for mod in imports
            for lib in network_libs
        )
        if not uses_net:
            continue
        uses_policy = any(mod == "singsing.llm_policy" or mod.startswith("singsing.llm_policy.") for mod in imports)
        if not uses_policy:
            unguarded.append(rel)

    assert not unguarded, f"C-7 以下网络调用模块未接入 singsing.llm_policy: {unguarded}"


def test_c11_constitution_sync_and_sdd_specs_valid() -> None:
    """C-11: .sdd/constitution.md 与 .specify/memory/constitution.md 保持 C-1~C-12 同步且不超过 12 条。"""
    sdd_const = SDD_ROOT / "constitution.md"
    assert sdd_const.exists(), "缺少 .sdd/constitution.md"
    assert SPECIFY_CONSTITUTION.exists(), "缺少 .specify/memory/constitution.md"

    sdd_clauses = _extract_c_clauses(sdd_const.read_text(encoding="utf-8"))
    specify_clauses = _extract_c_clauses(SPECIFY_CONSTITUTION.read_text(encoding="utf-8"))

    assert 1 <= len(sdd_clauses) <= 12
    assert sdd_clauses == specify_clauses, "两处 constitution.md 的 C-* 条款未同步一致"

    feature_dirs = [d for d in SDD_ROOT.iterdir() if d.is_dir()]
    assert feature_dirs, ".sdd/ 下未找到任何模块规格目录"
    for fdir in feature_dirs:
        spec_file = fdir / "spec.md"
        plan_file = fdir / "plan.md"
        tasks_file = fdir / "tasks.md"
        assert spec_file.exists(), f"{fdir.name} 缺少 spec.md"
        assert plan_file.exists(), f"{fdir.name} 缺少 plan.md"
        assert tasks_file.exists(), f"{fdir.name} 缺少 tasks.md"

        spec_acs = set(re.findall(r"\bAC-\d+\b", spec_file.read_text(encoding="utf-8")))
        assert spec_acs, f"{fdir.name}/spec.md 缺少 AC-N 验收标准"
        tasks_text = tasks_file.read_text(encoding="utf-8")
        tasks_acs = set(re.findall(r"\bAC-\d+\b", tasks_text))
        missing_acs = sorted(spec_acs - tasks_acs)
        assert not missing_acs, f"{fdir.name}/tasks.md 未覆盖以下 AC: {missing_acs}"


def test_c12_sdd_hook_gate_behavior() -> None:
    """C-12: 验证 .agents/hooks/sdd_gate.py 的拦截与放行逻辑正确。"""
    assert HOOK_SCRIPT.exists(), "缺少 .agents/hooks/sdd_gate.py"
    spec = importlib.util.spec_from_file_location("sdd_gate", HOOK_SCRIPT)
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)

    session_res = gate.evaluate({"hookEventName": "SessionStart"})
    assert "injectSteps" in session_res
    assert "v1.1.0" in session_res["injectSteps"][0]["systemMessage"]["systemMessage"]

    deny_shell = gate.evaluate(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "edit_file",
                "args": {
                    "Path": str(SRC_PKG / "audio" / "extract.py"),
                    "Replacement": "subprocess.run('ffmpeg', shell=True)",
                },
            },
        }
    )
    assert deny_shell["decision"] == "deny"

    deny_reverse = gate.evaluate(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "edit_file",
                "args": {
                    "Path": str(SRC_PKG / "render" / "compositor.py"),
                    "Replacement": "from singsing.cli import console",
                },
            },
        }
    )
    assert deny_reverse["decision"] == "deny"

    deny_public_studio = gate.evaluate(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "edit_file",
                "args": {
                    "Path": str(SRC_PKG / "studio" / "server.py"),
                    "Replacement": 'host = "0.0.0.0"',
                },
            },
        }
    )
    assert deny_public_studio["decision"] == "deny"

    ask_contract = gate.evaluate(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "edit_file",
                "args": {
                    "Path": str(SRC_PKG / "schemas.py"),
                    "Replacement": "class ShotItem(BaseModel): pass",
                },
            },
        }
    )
    assert ask_contract["decision"] == "ask"

    allow_test = gate.evaluate(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "write_file",
                "args": {
                    "Path": str(REPO_ROOT / "tests" / "test_tmp.py"),
                    "Content": "def test_ok(): assert True",
                },
            },
        }
    )
    assert allow_test["decision"] == "allow"

    cli_proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps({"hookEventName": "SessionStart"}),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    cli_out = json.loads(cli_proc.stdout)
    assert "injectSteps" in cli_out
