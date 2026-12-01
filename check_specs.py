"""Typed requests for fixed maintenance runners, plus isolated legacy adapters.

A spec requests a check; it is never execution evidence. No function here runs
shell text or resolves an output destination from a historical command.
"""
from __future__ import annotations

from pathlib import Path
import json
import re
import shlex
from typing import Any


LOG_SCANNER = "Tools/Docs/search_maintenance_logs.py"
SKILL_SCANNER = "Doc/Skills/skill-health-check/scripts/check_skill_health.py"
LOG_TYPE = "maintenance_log_scan"
SKILL_TYPE = "skill_health"
_LOG_STRINGS = ("scope", "query", "module", "platform", "key", "since", "until", "state")


def normalize(value: Any) -> dict[str, Any] | None:
    """Return a canonical supported spec, rejecting unknown fields and null."""
    if not isinstance(value, dict) or set(value) != {"type", "args"} or not isinstance(value["args"], dict):
        return None
    kind, args = value["type"], value["args"]
    if kind == LOG_TYPE:
        if set(args) - set(_LOG_STRINGS) - {"include_unknown"}:
            return None
        if any(not isinstance(args[key], str) or len(args[key]) > 4000 or "\x00" in args[key]
               for key in _LOG_STRINGS if key in args):
            return None
        if args.get("scope", "all") not in {"all", "task", "legacy"}:
            return None
        if "include_unknown" in args and not isinstance(args["include_unknown"], bool):
            return None
        result = {key: args[key] for key in _LOG_STRINGS if key in args and args[key] != ""}
        result["scope"] = args.get("scope", "all")
        if args.get("include_unknown"):
            result["include_unknown"] = True
        return {"type": LOG_TYPE, "args": result}
    if kind == SKILL_TYPE and not set(args) - {"strict"} and args.get("strict", True) is True:
        return {"type": SKILL_TYPE, "args": {"strict": True}}
    return None


def log_filters(spec: Any) -> list[str] | None:
    normalized = normalize(spec)
    if not normalized or normalized["type"] != LOG_TYPE:
        return None
    args = normalized["args"]
    result = []
    for name in _LOG_STRINGS:
        if name in args:
            result.extend(["--" + name, args[name]])
    if args.get("include_unknown"):
        result.append("--include-unknown")
    return result


def _literal_output_path(value: str) -> bool:
    """Validate only the spelling; never resolve or access this destination."""
    return bool(
        re.fullmatch(r"[\w./ -]+", value) and not value.endswith("/")
        and Path(value).name not in {"", ".", ".."} and ".." not in Path(value).parts
        and not any(value == prefix or value.startswith(prefix + "/") for prefix in ("/dev", "/proc", "/sys"))
    )


_JSON_STRING = r'"(?:[^"\\\x00-\x1f]|\\.)*"'
_LOG_SUMMARY_PROJECTION = re.compile(
    r'\{\s*[A-Za-z_]\w*\s*:\s*\(\s*\.errors\s*\|\s*length\s*\)\s*,\s*'
    r'[A-Za-z_]\w*\s*:\s*\[\s*\.errors\s*\[\s*\]\s*\|\s*select\s*\(\s*contains\s*\(\s*'
    r'(?P<needle>' + _JSON_STRING + r')\s*\)\s*\)\s*\]\s*,\s*'
    r'[A-Za-z_]\w*\s*:\s*\[\s*\.results\s*\[\s*\]\s*\|\s*select\s*\(\s*\.id\s*==\s*'
    r'(?P<record>' + _JSON_STRING + r')\s*\)\s*\|\s*\.id\s*\]\s*\}'
)


_INTERPRETER = re.compile(r"(?:python3|/(?:usr/bin|usr/local/bin|opt/homebrew/bin)/python3(?:\.[0-9]+)?)")


def _interpreter(word: str) -> bool:
    """Accept python3 or one exact absolute path from a fixed interpreter bin.

    Historical records named the interpreter either as PATH lookup or by an
    absolute install path. Both denote the same fixed runner; anything else
    (other programs, relative or home-relative paths, other directories) does
    not, so it must stay unrecognized rather than guess an executable.
    """
    return isinstance(word, str) and bool(_INTERPRETER.fullmatch(word))


def _log_display_pipeline(command: str) -> list[str] | None:
    """Recognize one historical JSON summary, never run or generally parse jq.

    pipefail preserves the scanner's failure. The only downstream expression
    counts errors and displays literal-filtered errors/record IDs; it cannot
    assert a condition, change exit policy, read files, or run another command.
    """
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split, lexer.commenters = True, ""
        words = list(lexer)
        if words[:4] != ["set", "-o", "pipefail", ";"] or words.count("|") != 1:
            return None
        pipe = words.index("|")
        if len(words[pipe + 1:]) != 2 or words[pipe + 1] != "jq":
            return None
        projection = _LOG_SUMMARY_PROJECTION.fullmatch(words[pipe + 2])
        if not projection or any(not isinstance(json.loads(projection[name]), str) for name in ("needle", "record")):
            return None
        scanner = words[4:pipe]
        script = 2 if len(scanner) > 1 and scanner[1] == "-B" else 1
        format_index = scanner.index("--format") if "--format" in scanner else -1
        if (not scanner or not _interpreter(scanner[0]) or len(scanner) <= script
                or scanner[script] != LOG_SCANNER
                or any(word and all(c in ";&|<>()" for c in word) for word in scanner)
                or format_index < 0 or format_index + 1 >= len(scanner)
                or scanner[format_index + 1] != "json"):
            return None
        return scanner
    except (ValueError, IndexError, TypeError):
        return None


def _legacy_words(command: Any) -> list[str] | None:
    if not isinstance(command, str) or any(token in command for token in ("\n", "\r", "`", "\x00")):
        return None
    pipeline = _log_display_pipeline(command)
    if pipeline:
        # This is a request adapter. Only its fixed scanner arguments survive;
        # the original command remains in the signed failed evidence record.
        command = shlex.join(pipeline)
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split, lexer.commenters = True, ""
        words = list(lexer)
    except ValueError:
        return None
    if ">" in words:
        redirect = re.fullmatch(r"(.+)\s+>\s+(.+?)\s*", command)
        if words.count(">") != 1 or len(words) < 3 or words[-2] != ">" or not redirect:
            return None
        target = words[-1]
        if not _literal_output_path(target):
            return None
        try:
            if shlex.split(redirect[1]) != words[:-2] or shlex.split(redirect[2]) != [target]:
                return None
        except ValueError:
            return None
        words = words[:-2]
    if any(word and all(c in ";&|<>()" for c in word) for word in words):
        return None
    # Only extract a request from known historical environment prefixes.
    # These assignments never reach the fixed runner or select its executable.
    # An env wrapper must have assignments; options and arbitrary variables
    # remain unsupported. PATH accepts literal absolute entries and an optional
    # trailing $PATH, without evaluating any expansion.
    wrapped = bool(words and words[0] == "env")
    if wrapped:
        words.pop(0)
    assignments = set()
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
        name, value = words[0].split("=", 1)
        path_entries = value.split(":")
        if path_entries[-1:] == ["$PATH"]:
            path_entries = path_entries[:-1]
        literal_path = bool(path_entries) and all(
            re.fullmatch(r"/(?:[A-Za-z0-9_.+ -]+/)*[A-Za-z0-9_.+ -]+", entry)
            and not {".", ".."}.intersection(Path(entry).parts)
            for entry in path_entries
        )
        safe_assignment = (
            name == "GIT_OPTIONAL_LOCKS" and value == "0"
        ) or (
            name == "PATH" and literal_path
        )
        if not safe_assignment or name in assignments:
            return None
        assignments.add(name)
        words.pop(0)
    if wrapped and not assignments:
        return None
    if any("$" in word for word in words):
        return None
    if not words or not _interpreter(words[0]):
        return None
    words.pop(0)
    if words and words[0] == "-B":
        words.pop(0)
    return words


def legacy(command: Any, root: Path | None = None) -> dict[str, Any] | None:
    """Translate only supported historical command records; never execute them."""
    words = _legacy_words(command)
    if not words:
        return None
    script = words.pop(0)
    if script == SKILL_SCANNER:
        # Keep this adapter's old skill-health spelling narrow; redirection was
        # not previously supported for this checker.
        if ">" in command:
            return None
        if words == ["--strict", "--project-root", "."]:
            return normalize({"type": SKILL_TYPE, "args": {}})
        if len(words) != 3 or words[0] != "--project-root" or words[2] != "--strict":
            return None
        if words[1] != "." and (root is None or (root / words[1]).resolve() != root):
            return None
        return normalize({"type": SKILL_TYPE, "args": {}})
    if script != LOG_SCANNER:
        return None
    args, seen = {}, set()
    accepted = {"--" + name for name in _LOG_STRINGS} | {"--format", "--repo-root", "--include-unknown", "--output"}
    while words:
        flag = words.pop(0)
        if flag in seen or flag not in accepted:
            return None
        seen.add(flag)
        if flag == "--include-unknown":
            args["include_unknown"] = True
            continue
        if not words:
            return None
        value = words.pop(0)
        if value.startswith("--"):
            return None
        if flag == "--format":
            if value not in {"text", "json"}:
                return None
        elif flag == "--output":
            # Historical report destinations are presentation only. Fixed
            # runners capture stdout themselves and never receive this path.
            if value.startswith("-") or not _literal_output_path(value):
                return None
        elif flag == "--repo-root":
            if root is None:
                return None
            candidate = Path(value).expanduser()
            if (candidate if candidate.is_absolute() else root / candidate).resolve() != root:
                return None
        else:
            args[flag[2:]] = value
    return normalize({"type": LOG_TYPE, "args": args})


def request(item: Any, root: Path | None = None) -> dict[str, Any] | None:
    """Resolve a typed request or an old command; contradictory input fails closed.

    An explicit invalid spec never falls back to a valid-looking command. A
    business validator cannot be relabeled as maintenance by attaching a spec.
    """
    if not isinstance(item, dict):
        return None
    if "spec" not in item:
        return legacy(item.get("command"), root)
    spec = normalize(item["spec"])
    command = item.get("command", "")
    if spec is None or not isinstance(command, str):
        return None
    if command.strip() and legacy(command, root) != spec:
        return None
    return spec
