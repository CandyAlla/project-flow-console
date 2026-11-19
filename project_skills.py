"""Resolve configured Skill names to auditable files without invoking them."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterable


PROJECT_SKILL_DIRS = ("Doc/Skills", "Docs/Skills", ".codex/skills", ".agents/skills")
SKILL_NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class SkillConfigError(ValueError):
    pass


def validate_config(value: Any) -> dict[str, dict[str, str]]:
    """Validate skillSources syntax only; existence is checked for each stage."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SkillConfigError("skillSources 必须是按 Skill 名称组织的对象。")
    result = {}
    for name, source in value.items():
        if not isinstance(name, str) or not SKILL_NAME_PATTERN.fullmatch(name):
            raise SkillConfigError("skillSources 中存在不安全的 Skill 名称。")
        if not isinstance(source, dict) or set(source) != {"path", "scope"}:
            raise SkillConfigError(f"skillSources.{name} 只能且必须包含 path 和 scope。")
        scope = source["scope"]
        if scope not in ("project", "shared"):
            raise SkillConfigError(f"skillSources.{name}.scope 必须是 project 或 shared。")
        raw = source["path"]
        if not isinstance(raw, str) or not raw.strip() or any(ord(c) < 32 or ord(c) == 127 for c in raw):
            raise SkillConfigError(f"skillSources.{name}.path 必须是非空、无控制字符的路径。")
        raw = raw.strip()
        path = Path(raw)
        if "\\" in raw or ".." in path.parts or path.name != "SKILL.md":
            raise SkillConfigError(f"skillSources.{name}.path 必须直接指向 SKILL.md，且不能包含 .. 或反斜杠。")
        if scope == "project" and (path.is_absolute() or raw.startswith("~")):
            raise SkillConfigError(f"skillSources.{name}.path 在 project 范围内必须是仓库相对路径。")
        if scope == "shared" and not path.is_absolute():
            raise SkillConfigError(f"skillSources.{name}.path 在 shared 范围内必须是绝对路径。")
        result[name] = {"path": path.as_posix(), "scope": scope}
    return result


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _git_owner(path: Path) -> Path | None:
    for parent in path.parents:
        marker = parent / ".git"
        if marker.exists() or marker.is_symlink():
            return parent
    return None


def _root(value: Any, label: str) -> Path:
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise SkillConfigError(f"{label} 必须是绝对路径。")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise SkillConfigError(f"{label} 必须是绝对路径。")
    try:
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        raise SkillConfigError(f"{label} 无法解析：{exc}") from exc


def _default_personal_roots() -> list[Path]:
    roots = []
    codex_home = os.environ.get("CODEX_HOME", "")
    if codex_home and Path(codex_home).expanduser().is_absolute():
        roots.append(Path(codex_home).expanduser() / "skills")
    roots.extend((Path.home() / ".codex/skills", Path.home() / ".agents/skills"))
    return roots


def _row(name: str, status: str, origin: str, scope: str, *, path: str = "", reason: str = "", sha256: str = "") -> dict[str, str]:
    return {"name": name, "status": status, "path": path, "origin": origin,
            "scope": scope, "reason": reason, "sha256": sha256}


def _inspect(name: str, candidate: Path, origin: str, scope: str, active_root: Path, *, explicit_shared: bool = False) -> dict[str, str]:
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        return _row(name, "rejected", origin, scope, reason=f"路径无法安全解析：{candidate}（{exc}）")

    if scope == "project" and not _inside(resolved, active_root):
        return _row(name, "rejected", origin, scope, path=str(resolved),
                    reason=f"项目 Skill 路径越出当前 checkout：{candidate} → {resolved}")
    try:
        metadata = resolved.stat()
    except FileNotFoundError:
        return _row(name, "unresolved", origin, scope, reason=f"Skill 文件不存在：{candidate}")
    except OSError as exc:
        return _row(name, "rejected", origin, scope, path=str(resolved), reason=f"无法读取 Skill 文件信息：{exc}")
    if not stat.S_ISREG(metadata.st_mode):
        return _row(name, "rejected", origin, scope, path=str(resolved), reason="Skill 来源必须是普通文件。")

    owner = _git_owner(resolved)
    if not explicit_shared and owner is not None and owner != active_root:
        return _row(name, "rejected", origin, scope, path=str(resolved),
                    reason=f"Skill 属于其他 Git checkout：{owner}；需要显式 shared 来源才能跨项目使用。")
    if origin == "personal" and owner == active_root:
        scope = "project"
    try:
        digest = hashlib.sha256()
        with resolved.open("rb") as source:
            for chunk in iter(lambda: source.read(65536), b""):
                digest.update(chunk)
    except OSError as exc:
        return _row(name, "rejected", origin, scope, path=str(resolved), reason=f"无法读取 Skill 文件：{exc}")
    return _row(name, "resolved", origin, scope, path=str(resolved), sha256=digest.hexdigest())


def _choose(name: str, candidates: Iterable[dict[str, str]], origin: str, scope: str) -> dict[str, str] | None:
    found = [row for row in candidates if row["status"] != "unresolved"]
    rejected = [row for row in found if row["status"] == "rejected"]
    if rejected:
        result = dict(rejected[0])
        result["reason"] = "；".join(row["reason"] for row in rejected)
        return result
    distinct = {row["path"]: row for row in found}
    if len(distinct) > 1:
        return _row(name, "conflict", origin, scope,
                    reason="存在多个不同的 Skill 文件，请用 skillSources 显式选择：" + "、".join(sorted(distinct)))
    return next(iter(distinct.values()), None)


def resolve_stage(profile: dict[str, Any], stage: str, worktree: Path | str | None = None,
                  personal_roots: Iterable[Path | str] | None = None) -> list[dict[str, str]]:
    """Bind legacy stage names to one checkout; never fall back to another one."""
    sources = validate_config(profile.get("skillSources"))
    skills = profile.get("skills")
    if skills is None:
        skills = {}
    if not isinstance(skills, dict):
        raise SkillConfigError("skills 必须是按阶段组织的对象。")
    names = skills.get(stage) or []
    if not isinstance(names, list) or len(names) > 12:
        raise SkillConfigError(f"skills.{stage} 必须是最多 12 项的数组。")
    if any(not isinstance(name, str) or not SKILL_NAME_PATTERN.fullmatch(name.strip()) for name in names):
        raise SkillConfigError(f"skills.{stage} 中存在不安全的 Skill 名称。")
    names = list(dict.fromkeys(name.strip() for name in names))
    if not names:
        return []
    selected_worktree = worktree is not None and str(worktree) != ""
    active_root = _root(worktree if selected_worktree else profile.get("repoRoot"),
                        "worktree" if selected_worktree else "repoRoot")
    project_origin = "worktree" if selected_worktree else "repository"
    personal = None
    rows = []
    for name in names:
        source = sources.get(name)
        if source is not None:
            scope = source["scope"]
            candidate = active_root / source["path"] if scope == "project" else Path(source["path"])
            rows.append(_inspect(name, candidate, "explicit", scope, active_root, explicit_shared=scope == "shared"))
            continue
        project = _choose(name, (
            _inspect(name, active_root / directory / name / "SKILL.md", project_origin, "project", active_root)
            for directory in PROJECT_SKILL_DIRS
        ), project_origin, "project")
        if project is not None:
            rows.append(project)
            continue
        if personal is None:
            roots = _default_personal_roots() if personal_roots is None else list(personal_roots)
            personal = list(dict.fromkeys(_root(root, "personal_roots[]") for root in roots))
        shared = _choose(name, (
            _inspect(name, root / name / "SKILL.md", "personal", "shared", active_root)
            for root in personal
        ), "personal", "shared")
        rows.append(shared or _row(name, "unresolved", project_origin, "project",
                                   reason=f"当前 checkout {active_root} 与允许的个人 Skill 根目录均无可用文件；不得按名称调用。"))
    return rows


def format_prompt(rows: Iterable[dict[str, str]]) -> str:
    rows = list(rows)
    if not rows:
        return "本阶段未配置 Skill；遵循项目规则。"
    lines = ["本阶段 Skill 来源已绑定到具体文件。只读取下列已解析路径，不得按名称查找或调用其他同名 Skill："]
    for row in rows:
        if row["status"] == "resolved":
            lines.append(f"- {row['name']}：path={json.dumps(row['path'], ensure_ascii=False)}；"
                         f"scope={row['scope']}；origin={row['origin']}；sha256={row['sha256']}。")
        else:
            lines.append(f"- {row['name']}：{row['status']}；{row['reason']} 不得执行该 Skill，须先修复来源配置。")
    lines.append("sha256 标识本次解析时的文件内容，不代表该 Skill 已被读取、执行或验证；内容变化后须重新解析。")
    return "\n".join(lines)
