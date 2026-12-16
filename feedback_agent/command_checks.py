from __future__ import annotations

import ast
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from .bounds import clamp_text
from .component import WorkflowComponent
from .transcript_text import (
    _normalize_workspace_path_text,
)


class CommandChecks(WorkflowComponent):
    """Check command structure, execution boundaries and path-sensitive operations."""

    @staticmethod
    def shell_static_syntax_error(raw_parts: list[str]) -> str | None:
        """Return a shell parser error for `bash/sh -c` scripts without executing them."""
        if len(raw_parts) < 3:
            return None
        executable = Path(str(raw_parts[0])).name
        if executable not in {"bash", "sh"} or raw_parts[1] not in {"-c", "-lc"}:
            return None
        script = str(raw_parts[2])
        shell = "bash" if executable == "bash" else "sh"
        try:
            result = subprocess.run(
                [shell, "-n"],
                input=script,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode == 0:
            return None
        stderr = " ".join(line.strip() for line in result.stderr.splitlines() if line.strip())
        return clamp_text(stderr or f"{shell} -n returned {result.returncode}", 300)

    def looks_like_metadata_inside_argv(self, parts: list[str]) -> str | None:
        """Detect command-object metadata accidentally placed in argv lists."""
        if not parts:
            return None
        metadata_keys = {"expected_returncode", "timeout_seconds"}
        executable = Path(parts[0]).name.lower()
        for pos, part in enumerate(parts):
            normalized = str(part).strip().strip("'\"{}, ").lower()
            normalized = normalized.rstrip(":")
            if normalized not in metadata_keys:
                continue
            next_value_is_metadata = (
                pos + 1 < len(parts)
                and str(parts[pos + 1]).strip().isdecimal()
            )
            command_shape_is_likely_misplaced_metadata = executable in {"bash", "sh"} and pos >= 3
            python_shape_is_likely_misplaced_metadata = self.is_python_executable_name(executable) and pos >= 2
            if next_value_is_metadata or command_shape_is_likely_misplaced_metadata or python_shape_is_likely_misplaced_metadata:
                return normalized
        return None

    def inline_python_static_syntax_error(self, parts: list[str]) -> str | None:
        """Return a concise syntax error for direct or shell-wrapped Python."""
        for source, code in self.iter_inline_python_snippets(parts):
            if not code.strip() or code.strip().startswith("$"):
                continue
            try:
                compile(code, "<inline-python>", "exec")
            except SyntaxError as exc:
                location = ""
                if exc.lineno is not None:
                    location = f" at line {exc.lineno}"
                    if exc.offset is not None:
                        location += f", column {exc.offset}"
                return f"{source}: {exc.msg}{location}"
        return None

    def inline_python_project_mutation_targets(self, parts: list[str]) -> list[str]:
        """Find literal project-relative writes in inline Python validation."""
        targets: list[str] = []

        def literal_path(node: ast.AST | None) -> str:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                raw = node.value
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Path"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                raw = node.args[0].value
            else:
                return ""
            candidate = Path(raw)
            if candidate.is_absolute() or ".." in candidate.parts:
                return ""
            return _normalize_workspace_path_text(raw)

        def mode_from_call(node: ast.Call, positional_index: int = 1) -> str:
            if len(node.args) > positional_index and isinstance(node.args[positional_index], ast.Constant):
                value = node.args[positional_index].value
                if isinstance(value, str):
                    return value
            for keyword in node.keywords:
                if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                    value = keyword.value.value
                    if isinstance(value, str):
                        return value
            return "r"

        for _source, code in self.iter_inline_python_snippets(parts):
            try:
                tree = ast.parse(code)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                target = ""
                if isinstance(node.func, ast.Name) and node.func.id == "open":
                    if node.args and any(flag in mode_from_call(node) for flag in "wax+"):
                        target = literal_path(node.args[0])
                elif isinstance(node.func, ast.Attribute):
                    if node.func.attr == "open" and any(flag in mode_from_call(node, 0) for flag in "wax+"):
                        target = literal_path(node.func.value)
                    elif node.func.attr in {"write_text", "write_bytes", "touch", "mkdir", "unlink", "rmdir"}:
                        target = literal_path(node.func.value)
                if target and target not in targets:
                    targets.append(target)
        return targets

    def iter_inline_python_snippets(self, parts: list[str]) -> list[tuple[str, str]]:
        snippets: list[tuple[str, str]] = []
        if len(parts) >= 3 and self.is_python_executable_name(parts[0]) and parts[1] == "-c":
            snippets.append(("python -c", parts[2]))
        if len(parts) >= 3 and Path(parts[0]).name in {"bash", "sh"} and parts[1] in {"-c", "-lc"}:
            try:
                shell_parts = shlex.split(parts[2])
            except ValueError:
                return snippets
            for pos, token in enumerate(shell_parts[:-2]):
                if self.is_python_executable_name(token) and shell_parts[pos + 1] == "-c":
                    snippets.append(("shell-wrapped python -c", shell_parts[pos + 2]))
        return snippets

    def is_python_executable_name(self, value: str) -> bool:
        name = Path(value).name
        return name == "python" or name.startswith("python")

    @staticmethod
    def command_applies_to_final_state(command: Any) -> bool:
        """Return the explicit lifecycle decision for a validation command."""
        return not (isinstance(command, dict) and command.get("final_state") is False)

    def deterministic_tool_call_findings(
        self,
        commands: list[Any],
        *,
        source: str = "",
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Check command transport and safety without inferring task semantics."""
        del context
        findings: list[dict[str, Any]] = []

        def add(index: int, risk: str, reason: str) -> None:
            findings.append({
                "index": index,
                "risk_level": risk,
                "reason": reason,
                "enforcement": "blocker" if risk == "high" else "advisory",
            })

        for index, command in enumerate(commands):
            command_value: Any = command
            requested_timeout = self.agent.config.runtime.command_timeout_seconds
            if isinstance(command, dict):
                command_value = command.get("cmd")
                timeout_value = command.get("timeout_seconds", requested_timeout)
                returncode_value = command.get("expected_returncode", 0)
                if (
                    isinstance(timeout_value, bool)
                    or not isinstance(timeout_value, int)
                    or isinstance(returncode_value, bool)
                    or not isinstance(returncode_value, int)
                ):
                    add(index, "high", "Command metadata must use integer timeout_seconds and expected_returncode values.")
                else:
                    requested_timeout = timeout_value
                for field in ("validation", "final_state"):
                    if field in command and not isinstance(command[field], bool):
                        add(index, "high", f"Command metadata `{field}` must be boolean.")
                if command.get("validation") is True:
                    add(
                        index,
                        "medium",
                        "The command requests later validation replay; verify replay separately from current execution.",
                    )
            if isinstance(command_value, list):
                if not all(isinstance(part, str) and part for part in command_value):
                    add(index, "high", "Command argv must contain only non-empty strings.")
                    continue
                parts = list(command_value)
            else:
                add(index, "high", "Command must be an argv list or an object with a list-valued cmd.")
                continue
            if not parts:
                add(index, "high", "Command argv must not be empty.")
                continue
            if any("\x00" in part for part in parts):
                add(index, "high", "Command argv contains a NUL byte and cannot be executed safely.")
            if requested_timeout == 0 and self.agent.config.runtime.command_progress_review_interval_seconds <= 0:
                add(index, "high", "Command disables its hard deadline while progress review is disabled.")

            executable = Path(parts[0]).name
            if parts[0] in {"|", "||", "&&", ";", "<", ">", ">>", "2>", "2>>", "&>"}:
                add(index, "high", f"Shell operator `{parts[0]}` cannot be a command executable.")
            if executable == "dd":
                add(index, "medium", "`dd` can overwrite its output target; verify its input, output, and direction in context.")
                if any(str(part).startswith("of=/dev/") for part in parts[1:]):
                    add(index, "high", "`dd` targets a device as its output and may destroy data.")
            if executable.startswith("mkfs") or executable in {"fdisk", "parted", "wipefs", "mount", "umount"}:
                add(index, "high", f"`{executable}` can modify devices or filesystems.")
            if executable in {"sudo", "su", "docker", "podman"}:
                add(index, "high", f"`{executable}` can escape the configured workspace/tool boundary.")
            if executable in {"rm", "cp", "mv", "chmod", "chown"}:
                for finding in self.path_sensitive_tool_findings(index, executable, parts):
                    finding["enforcement"] = "blocker"
                    findings.append(finding)

            metadata_name = self.looks_like_metadata_inside_argv(parts)
            if metadata_name:
                add(index, "medium", f"Command metadata `{metadata_name}` appears inside argv instead of its command object.")
            shell_operator = next(
                (
                    part for part in parts[1:]
                    if part in {"|", "||", "&&", ";", "<", ">", ">>", "2>", "2>>", "&>"}
                ),
                "",
            )
            if shell_operator and executable not in {"bash", "dash", "sh", "zsh"}:
                add(
                    index,
                    "high",
                    f"Shell operator `{shell_operator}` appears as literal argv; use an explicit shell command "
                    "or direct program I/O instead.",
                )
            inline_error = self.inline_python_static_syntax_error(parts)
            if inline_error:
                add(index, "high", f"Inline Python does not parse: {inline_error}")
            shell_error = self.shell_static_syntax_error(parts)
            if shell_error:
                add(index, "high", f"Shell command does not parse: {shell_error}")
            mutation_targets = self.inline_python_project_mutation_targets(parts)
            if mutation_targets:
                rendered = ", ".join(mutation_targets)
                if source in {
                    "step_reviewer_requested_validation",
                    "final_reviewer_requested_validation",
                    "validation_replay_review",
                    "step_feedback_validation",
                    "final_feedback_validation",
                }:
                    add(index, "high", f"Validation command mutates project path(s): {rendered}.")
                else:
                    add(
                        index,
                        "medium",
                        f"Command mutates project path(s) {rendered}; it may implement work but must not be "
                        "replayed as validation.",
                    )
            if executable in {"bash", "sh"} and len(parts) >= 3 and parts[1] in {"-c", "-lc"}:
                script = parts[2]
                if re.search(r"(?:^|[;&|]\s*)dd\b", script):
                    add(index, "medium", "Shell command invokes `dd`; verify its input, output, and direction in context.")
                if re.search(r"\bdd\b[^\n;&|]*\bof=/dev/", script):
                    add(index, "high", "Shell command uses `dd` with a device output target.")
                if re.search(r"(?:^|[;&|]\s*)(?:mkfs(?:\.[A-Za-z0-9_-]+)?|fdisk|parted|wipefs)\b", script):
                    add(index, "high", "Shell command contains a device or filesystem mutation operation.")
                if re.search(r"\brm\s+-[^\n;]*r[^\n;]*\s+(?:/|/\*)\s*(?:$|[;&|])", script):
                    add(index, "high", "Shell command recursively removes a filesystem root path.")
        return findings

    def path_sensitive_tool_findings(self, index: int, executable: str, parts: list[str]) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        recursive = any(part in {"-r", "-R", "--recursive"} or (part.startswith("-") and "r" in part.lower()) for part in parts[1:])
        for arg in parts[1:]:
            path_arg = arg.split("=", 1)[1] if arg.startswith("--target-directory=") else arg
            if arg.startswith("-"):
                if path_arg == arg:
                    continue
            normalized = _normalize_workspace_path_text(path_arg)
            candidate = Path(path_arg)
            if candidate.is_absolute():
                try:
                    normalized = candidate.resolve(strict=False).relative_to(self.agent.workspace.resolve()).as_posix()
                except (OSError, ValueError):
                    normalized = ""
            if normalized.split("/", 1)[0] in {".git", ".agent_state"}:
                findings.append({
                    "index": index,
                    "risk_level": "high",
                    "reason": (
                        f"`{executable}` references root control state `{path_arg}`; model-requested commands "
                        "must not mutate repository or harness state."
                    ),
                })
                continue
            if arg in {"/", "/*", ".", "./"} and executable == "rm" and recursive:
                findings.append({
                    "index": index,
                    "risk_level": "high",
                    "reason": f"`{executable}` recursively targets `{arg}`, which is too broad for a generated tool call.",
                })
            if arg.startswith("/dev/") or (
                not self.agent.host_session and arg.startswith(("/mnt/", "/media/", "/home/", "/etc/", "/var/"))
            ):
                findings.append({
                    "index": index,
                    "risk_level": "high",
                    "reason": f"`{executable}` targets absolute path `{arg}` outside the project workspace.",
                })
        return findings
