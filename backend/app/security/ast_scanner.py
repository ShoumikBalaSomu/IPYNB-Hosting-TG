"""Pre-run Python AST static safety scanner for .ipynb bots (non-blocking severity report)."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from enum import Enum
import json
import re
import shlex
from typing import Any

from pydantic import BaseModel, Field


class Severity(str, Enum):
    """Severity tiers ordered from highest to lowest risk."""

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


_SEVERITY_RANK: dict[Severity, int] = {
    Severity.CRITICAL: 5,
    Severity.HIGH: 4,
    Severity.MEDIUM: 3,
    Severity.LOW: 2,
    Severity.INFO: 1,
}

_SEVERITY_WEIGHT: dict[Severity, int] = {
    Severity.CRITICAL: 30,
    Severity.HIGH: 15,
    Severity.MEDIUM: 7,
    Severity.LOW: 2,
    Severity.INFO: 0,
}

_SENSITIVE_PATH_PATTERNS = (
    "/etc/passwd",
    "/etc/shadow",
    "/etc/sudoers",
    "/etc/ssh",
    "/etc/",
    "/proc/self/environ",
    "/proc/1/",
    "/var/run/docker.sock",
    "/.ssh/",
    ".aws/credentials",
)

_SHELL_INJECTION_TOKENS = (";", "&&", "||", "|", "`", "$(", ">>", "<<", "\n", "\r")
_SHELL_REDIRECT_RE = re.compile(r"(?:^|\s)[><]")
_UNSAFE_PIP_FLAGS = ("--index-url", "-i", "--extra-index-url", "--find-links", "-f", "--trusted-host")
_DANGEROUS_CELL_MAGICS = ("%%bash", "%%sh", "%%script", "%%system", "%%perl", "%%ruby")
_NETWORK_MODULES = frozenset({"requests", "httpx", "urllib", "urllib.request", "aiohttp", "socket", "http.client"})
_CRITICAL_MODULES = frozenset({"ctypes", "pickle", "_pickle", "cPickle", "marshal", "shelve"})
_ENV_PATTERN_RE = re.compile(r"^(/etc/|/proc/self/environ|/var/run/docker\.sock)")


class ASTFinding(BaseModel):
    """Single static safety finding emitted by the notebook AST scanner."""

    rule_id: str
    severity: Severity
    message: str
    cell_index: int
    line: int
    col: int = 0
    snippet: str = ""
    recommendation: str = ""


class ASTScanReport(BaseModel):
    """Aggregated severity-ranked AST security scan report for a notebook."""

    findings: list[ASTFinding] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
    highest_severity: Severity | None = None
    risk_score: int = 0
    cells_scanned: int = 0
    blocked: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize report into a JSON-compatible dictionary."""
        return self.model_dump(mode="json")


def _cell_source_text(source: Any) -> str:
    if isinstance(source, str):
        return source
    if isinstance(source, list):
        return "".join(str(line) for line in source)
    return ""


def _scan_pip_magic(line: str, *, cell_index: int, line_no: int) -> list[ASTFinding]:
    findings: list[ASTFinding] = []
    stripped = line.strip()
    if any(tok in stripped for tok in _SHELL_INJECTION_TOKENS) or _SHELL_REDIRECT_RE.search(stripped):
        findings.append(
            ASTFinding(
                rule_id="pip_shell_injection",
                severity=Severity.CRITICAL,
                message="Potential shell metacharacter injection inside %pip/!pip command.",
                cell_index=cell_index,
                line=line_no,
                snippet=stripped[:160],
                recommendation="Install only plain PyPI package specifications without shell chaining.",
            )
        )
        return findings

    try:
        tokens = shlex.split(stripped.lstrip("%!"))
    except ValueError:
        findings.append(
            ASTFinding(
                rule_id="pip_malformed_syntax",
                severity=Severity.HIGH,
                message="Unclosed quotes or malformed arguments in %pip/!pip line.",
                cell_index=cell_index,
                line=line_no,
                snippet=stripped[:160],
                recommendation="Use valid quoted package specifications.",
            )
        )
        return findings

    for tok in tokens[1:]:
        lower = tok.lower()
        if any(lower == flag or lower.startswith(flag + "=") for flag in _UNSAFE_PIP_FLAGS) or lower.startswith(
            ("http://", "https://", "git+", "ssh://", "file://")
        ):
            findings.append(
                ASTFinding(
                    rule_id="pip_untrusted_source",
                    severity=Severity.HIGH,
                    message=f"Custom index URL or VCS/URL package source detected in pip magic: {tok}",
                    cell_index=cell_index,
                    line=line_no,
                    snippet=stripped[:160],
                    recommendation="Pin dependencies from the default trusted PyPI index.",
                )
            )
            return findings

    findings.append(
        ASTFinding(
            rule_id="pip_magic_install",
            severity=Severity.INFO,
            message="Notebook installs packages via %pip/!pip magic (handled safely without shell).",
            cell_index=cell_index,
            line=line_no,
            snippet=stripped[:160],
            recommendation="Prefer pinning exact versions in a workspace requirements.txt.",
        )
    )
    return findings


def _preprocess_magics(source: str, *, cell_index: int) -> tuple[str, list[ASTFinding]]:
    """Replace Jupyter line/cell magics with `pass` preserving line numbers and capturing findings."""
    findings: list[ASTFinding] = []
    lines = source.splitlines()
    if not lines:
        return source, findings

    # Handle whole-cell bash/script magics cleanly without crashing AST parser
    first_non_empty = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if first_non_empty is not None:
        first_stripped = lines[first_non_empty].strip()
        if first_stripped.startswith(_DANGEROUS_CELL_MAGICS):
            findings.append(
                ASTFinding(
                    rule_id="cell_shell_magic",
                    severity=Severity.CRITICAL,
                    message=f"Arbitrary shell/script cell magic detected ({first_stripped.split()[0]}).",
                    cell_index=cell_index,
                    line=first_non_empty + 1,
                    snippet=first_stripped[:160],
                    recommendation="Replace shell magics with explicit Python logic.",
                )
            )
            return "\n".join("pass" for _ in lines), findings
        if first_stripped.startswith("%%"):
            findings.append(
                ASTFinding(
                    rule_id="cell_magic",
                    severity=Severity.LOW,
                    message=f"IPython cell magic {first_stripped.split()[0]} detected.",
                    cell_index=cell_index,
                    line=first_non_empty + 1,
                    snippet=first_stripped[:160],
                )
            )
            return "\n".join("pass" for _ in lines), findings

    sanitized_lines: list[str] = []
    for idx, raw_line in enumerate(lines):
        line_no = idx + 1
        stripped = raw_line.lstrip()
        indent = raw_line[: len(raw_line) - len(stripped)]

        if stripped.startswith(("%pip", "!pip", "! pip")):
            findings.extend(_scan_pip_magic(stripped, cell_index=cell_index, line_no=line_no))
            sanitized_lines.append(f"{indent}pass")
        elif stripped.startswith("!"):
            findings.append(
                ASTFinding(
                    rule_id="shell_bang_escape",
                    severity=Severity.CRITICAL,
                    message="Direct shell escape ('!command') detected in notebook cell.",
                    cell_index=cell_index,
                    line=line_no,
                    snippet=stripped[:160],
                    recommendation="Avoid shell escapes; use safe Python stdlib calls.",
                )
            )
            sanitized_lines.append(f"{indent}pass")
        elif stripped.startswith("%"):
            if stripped.startswith(("%sx", "%system", "%sc", "%env")):
                sev = Severity.HIGH if stripped.startswith(("%sx", "%system", "%sc")) else Severity.MEDIUM
                findings.append(
                    ASTFinding(
                        rule_id="line_magic_privileged",
                        severity=sev,
                        message=f"Privileged IPython line magic detected: {stripped.split()[0]}",
                        cell_index=cell_index,
                        line=line_no,
                        snippet=stripped[:160],
                    )
                )
            sanitized_lines.append(f"{indent}pass")
        else:
            sanitized_lines.append(raw_line)

    return "\n".join(sanitized_lines), findings


class _SafetyASTVisitor(ast.NodeVisitor):
    """Walks Python AST tracking imports, aliases, risky calls, sensitive paths, and env exfil."""

    def __init__(self, source_lines: list[str], *, cell_index: int) -> None:
        self.source_lines = source_lines
        self.cell_index = cell_index
        self.findings: list[ASTFinding] = []
        self.aliases: dict[str, str] = {}
        self.has_network_usage = False
        self.env_bulk_nodes: list[ast.AST] = []
        self.env_single_nodes: list[ast.AST] = []
        self.network_nodes: list[ast.AST] = []

    def _snippet(self, node: ast.AST) -> str:
        line_no = getattr(node, "lineno", 1) - 1
        if 0 <= line_no < len(self.source_lines):
            return self.source_lines[line_no].strip()[:160]
        return ""

    def _add(
        self,
        node: ast.AST,
        *,
        rule_id: str,
        severity: Severity,
        message: str,
        recommendation: str = "",
    ) -> None:
        self.findings.append(
            ASTFinding(
                rule_id=rule_id,
                severity=severity,
                message=message,
                cell_index=self.cell_index,
                line=getattr(node, "lineno", 1),
                col=getattr(node, "col_offset", 0),
                snippet=self._snippet(node),
                recommendation=recommendation,
            )
        )

    def _resolve_dotted_name(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = self._resolve_dotted_name(node.value)
            if base:
                return f"{base}.{node.attr}"
        return None

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound_name = alias.asname or alias.name.split(".", 1)[0]
            self.aliases[bound_name] = alias.name if alias.asname else alias.name.split(".", 1)[0]
            top_mod = alias.name.split(".", 1)[0]
            if alias.name in _CRITICAL_MODULES or top_mod in _CRITICAL_MODULES:
                self._add(
                    node,
                    rule_id=f"import_{top_mod}",
                    severity=Severity.HIGH if top_mod != "ctypes" else Severity.CRITICAL,
                    message=f"Risky module '{alias.name}' imported.",
                    recommendation="Avoid unsafe native FFI (ctypes) or pickle/marshal deserialization.",
                )
            if alias.name in _NETWORK_MODULES or top_mod in _NETWORK_MODULES:
                self.has_network_usage = True
                self.network_nodes.append(node)
                if top_mod == "socket":
                    self._add(
                        node,
                        rule_id="raw_socket_import",
                        severity=Severity.HIGH,
                        message="Raw 'socket' module imported.",
                        recommendation="Prefer high-level HTTP clients subject to egress controls.",
                    )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        top_mod = module.split(".", 1)[0]
        for alias in node.names:
            bound_name = alias.asname or alias.name
            self.aliases[bound_name] = f"{module}.{alias.name}" if module else alias.name
        if module in _CRITICAL_MODULES or top_mod in _CRITICAL_MODULES:
            self._add(
                node,
                rule_id=f"import_{top_mod}",
                severity=Severity.CRITICAL if top_mod == "ctypes" else Severity.HIGH,
                message=f"Risky symbol imported from '{module}'.",
                recommendation="Avoid ctypes FFI or unsafe binary deserializers.",
            )
        if module in _NETWORK_MODULES or top_mod in _NETWORK_MODULES:
            self.has_network_usage = True
            self.network_nodes.append(node)
            if top_mod == "socket":
                self._add(
                    node,
                    rule_id="raw_socket_import",
                    severity=Severity.HIGH,
                    message="Symbol imported from raw 'socket' module.",
                )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in ("__subclasses__", "__globals__", "__builtins__", "__mro__", "__code__"):
            self._add(
                node,
                rule_id="sandbox_escape_dunder",
                severity=Severity.CRITICAL,
                message=f"Python introspection dunder attribute '{node.attr}' accessed.",
                recommendation="Remove reflective sandbox-escape constructs.",
            )
        resolved = self._resolve_dotted_name(node)
        if resolved == "os.environ":
            self.env_bulk_nodes.append(node)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            val = node.value
            for sensitive in _SENSITIVE_PATH_PATTERNS:
                if val == sensitive or val.startswith(sensitive) or (len(sensitive) > 5 and sensitive in val):
                    if sensitive == "/etc/" and not _ENV_PATTERN_RE.match(val):
                        continue
                    self._add(
                        node,
                        rule_id="sensitive_path_literal",
                        severity=Severity.HIGH,
                        message=f"Reference to sensitive host path '{sensitive}' detected.",
                        recommendation="Operate strictly within the bot workspace directory.",
                    )
                    break
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        target = self._resolve_dotted_name(node.func)
        if target:
            self._check_call_target(node, target)
        self.generic_visit(node)

    def _check_call_target(self, node: ast.Call, target: str) -> None:
        # Process / shell execution
        if target in ("os.system", "os.popen") or target.startswith(("os.spawn", "os.exec", "pty.spawn")):
            self._add(
                node,
                rule_id="os_command_exec",
                severity=Severity.CRITICAL,
                message=f"Direct OS command execution via '{target}()'.",
                recommendation="Remove shell/process spawning from notebook bot logic.",
            )
            return

        if target.startswith("subprocess."):
            shell_true = any(
                kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in node.keywords
            )
            self._add(
                node,
                rule_id="subprocess_shell" if shell_true else "subprocess_exec",
                severity=Severity.CRITICAL if shell_true else Severity.HIGH,
                message=(
                    f"'{target}(..., shell=True)' enables command injection."
                    if shell_true
                    else f"Subprocess invocation via '{target}()' detected."
                ),
                recommendation="Avoid subprocess calls in hosted bot notebooks.",
            )
            return

        # Dynamic code evaluation
        if target in ("eval", "exec", "builtins.eval", "builtins.exec", "__import__", "builtins.__import__"):
            self._add(
                node,
                rule_id=f"dynamic_{target.split('.')[-1]}",
                severity=Severity.CRITICAL if "exec" in target or "eval" in target else Severity.HIGH,
                message=f"Dynamic code execution/import via '{target}()'.",
                recommendation="Replace dynamic evaluation with explicit static code.",
            )
            return

        if target in ("compile", "importlib.import_module"):
            self._add(
                node,
                rule_id="dynamic_code_load",
                severity=Severity.HIGH,
                message=f"Dynamic code compilation/loading via '{target}()'.",
            )
            return

        # Unsafe deserialization
        if target in (
            "pickle.load",
            "pickle.loads",
            "cPickle.load",
            "cPickle.loads",
            "_pickle.load",
            "_pickle.loads",
            "marshal.load",
            "marshal.loads",
            "shelve.open",
        ):
            self._add(
                node,
                rule_id="unsafe_deserialization",
                severity=Severity.CRITICAL,
                message=f"Unsafe binary deserialization via '{target}()'.",
                recommendation="Use JSON or Pydantic validation instead of pickle/marshal.",
            )
            return

        if target == "yaml.load":
            has_safe_loader = any(
                kw.arg == "Loader" and self._resolve_dotted_name(kw.value) in ("yaml.SafeLoader", "yaml.CSafeLoader")
                for kw in node.keywords
            )
            if not has_safe_loader:
                self._add(
                    node,
                    rule_id="unsafe_yaml_load",
                    severity=Severity.CRITICAL,
                    message="yaml.load() without SafeLoader can execute arbitrary Python objects.",
                    recommendation="Use yaml.safe_load() instead.",
                )
            return

        # ctypes FFI
        if target.startswith("ctypes."):
            self._add(
                node,
                rule_id="ctypes_ffi",
                severity=Severity.CRITICAL,
                message=f"Native memory/FFI call via '{target}()'.",
                recommendation="Remove ctypes calls; they bypass Python-level safety.",
            )
            return

        # Raw socket operations
        if target.startswith("socket.") and target.split(".")[-1] in ("socket", "create_connection", "fromfd", "socketpair"):
            self.has_network_usage = True
            self.network_nodes.append(node)
            self._add(
                node,
                rule_id="raw_socket_call",
                severity=Severity.HIGH,
                message=f"Raw network socket creation via '{target}()'.",
            )
            return

        # Network HTTP calls tracked for env exfiltration correlation
        if target.startswith(("requests.", "httpx.", "urllib.request.", "aiohttp.")):
            self.has_network_usage = True
            self.network_nodes.append(node)

        # Environment access
        if target in ("os.getenv", "os.environ.get"):
            self.env_single_nodes.append(node)
        elif target in ("os.environ.items", "os.environ.keys", "os.environ.values", "os.environ.copy"):
            self._add(
                node,
                rule_id="env_bulk_read",
                severity=Severity.MEDIUM,
                message=f"Bulk environment variable enumeration via '{target}()'.",
                recommendation="Read only explicitly needed keys via os.getenv('KEY').",
            )
            self.env_bulk_nodes.append(node)

        # Destructive filesystem helpers
        if target in ("shutil.rmtree", "os.remove", "os.unlink", "os.rmdir"):
            self._add(
                node,
                rule_id="destructive_fs_call",
                severity=Severity.MEDIUM,
                message=f"Filesystem deletion call '{target}()' detected.",
            )


def scan_python_source(source: str, *, cell_index: int = 0) -> list[ASTFinding]:
    """Scan a single Python/IPython cell string and return AST safety findings."""
    if not isinstance(source, str) or not source.strip():
        return []

    cleaned, findings = _preprocess_magics(source, cell_index=cell_index)
    lines = source.splitlines()
    try:
        tree = ast.parse(cleaned)
    except SyntaxError as exc:
        findings.append(
            ASTFinding(
                rule_id="syntax_error",
                severity=Severity.MEDIUM,
                message=f"Cell contains Python syntax error ({exc.msg}); static AST analysis incomplete.",
                cell_index=cell_index,
                line=exc.lineno or 1,
                col=exc.offset or 0,
            )
        )
        return findings

    visitor = _SafetyASTVisitor(lines, cell_index=cell_index)
    visitor.visit(tree)
    findings.extend(visitor.findings)

    # Correlate bulk env read + outbound network call within the same cell
    if visitor.has_network_usage and visitor.env_bulk_nodes:
        anchor = visitor.env_bulk_nodes[0]
        findings.append(
            ASTFinding(
                rule_id="potential_env_exfiltration",
                severity=Severity.HIGH,
                message="Bulk os.environ access combined with outbound network API in the same cell.",
                cell_index=cell_index,
                line=getattr(anchor, "lineno", 1),
                col=getattr(anchor, "col_offset", 0),
                recommendation="Access only named per-bot env vars and restrict outbound destinations.",
            )
        )
    return findings


def scan_notebook(
    notebook: Mapping[str, Any] | str | bytes,
    *,
    fail_on_severity: Severity | None = None,
) -> ASTScanReport:
    """Scan all code cells in an .ipynb notebook and emit a severity-ranked non-crashing report."""
    if isinstance(notebook, bytes):
        nb_obj = json.loads(notebook.decode("utf-8"))
    elif isinstance(notebook, str):
        nb_obj = json.loads(notebook)
    elif isinstance(notebook, Mapping):
        nb_obj = dict(notebook)
    else:
        raise ValueError("notebook must be a mapping, JSON string, or UTF-8 bytes.")

    cells = nb_obj.get("cells", [])
    all_findings: list[ASTFinding] = []
    cells_scanned = 0
    notebook_has_bulk_env = False
    notebook_has_network = False
    first_bulk_env_finding: ASTFinding | None = None

    for idx, cell in enumerate(cells):
        if not isinstance(cell, Mapping) or cell.get("cell_type") != "code":
            continue
        cells_scanned += 1
        src = _cell_source_text(cell.get("source", ""))
        cell_findings = scan_python_source(src, cell_index=idx)
        for item in cell_findings:
            if item.rule_id == "env_bulk_read":
                notebook_has_bulk_env = True
                if first_bulk_env_finding is None:
                    first_bulk_env_finding = item
            if item.rule_id in ("raw_socket_import", "raw_socket_call"):
                notebook_has_network = True
        if any(mod in src for mod in ("requests", "httpx", "urllib", "aiohttp", "socket")):
            notebook_has_network = True
        all_findings.extend(cell_findings)

    # Cross-cell correlation: bulk env read in one cell + network usage in another
    if (
        notebook_has_bulk_env
        and notebook_has_network
        and first_bulk_env_finding is not None
        and not any(f.rule_id == "potential_env_exfiltration" for f in all_findings)
    ):
        all_findings.append(
            ASTFinding(
                rule_id="potential_env_exfiltration",
                severity=Severity.HIGH,
                message="Notebook enumerates os.environ and uses outbound networking across cells.",
                cell_index=first_bulk_env_finding.cell_index,
                line=first_bulk_env_finding.line,
                recommendation="Verify no host secrets are transmitted externally.",
            )
        )

    all_findings.sort(key=lambda f: (-_SEVERITY_RANK[f.severity], f.cell_index, f.line, f.col))
    summary = {sev.value: 0 for sev in Severity}
    score = 0
    highest: Severity | None = None
    for item in all_findings:
        summary[item.severity.value] += 1
        score += _SEVERITY_WEIGHT[item.severity]
        if highest is None or _SEVERITY_RANK[item.severity] > _SEVERITY_RANK[highest]:
            highest = item.severity

    blocked = False
    if fail_on_severity is not None and highest is not None:
        blocked = _SEVERITY_RANK[highest] >= _SEVERITY_RANK[fail_on_severity]

    return ASTScanReport(
        findings=all_findings,
        summary=summary,
        highest_severity=highest,
        risk_score=min(100, score),
        cells_scanned=cells_scanned,
        blocked=blocked,
    )
