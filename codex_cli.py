"""Find installed Codex executables without relying on a desktop launcher's PATH."""

from __future__ import annotations

import os
import shutil
from collections import deque
from pathlib import Path
from typing import Iterable


CODEX_BIN_ENV = "PROJECT_FLOW_CODEX_BIN"
CODEX_FALLBACK_PATHS = (
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
    Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
    Path("/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex"),
    Path("/Applications/Codex.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
    Path("/Applications/Codex.app/Contents/Resources/codex"),
    Path.home() / "Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    Path.home() / "Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    Path.home() / "Applications/ChatGPT.app/Contents/Resources/codex",
    Path.home() / "Applications/Codex.app/Contents/Resources/codex-cli/bin/codex",
    Path.home() / "Applications/Codex.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    Path.home() / "Applications/Codex.app/Contents/Resources/codex",
    Path("/opt/homebrew/bin/codex"),
    Path("/usr/local/bin/codex"),
    Path.home() / ".local" / "bin" / "codex",
    Path.home() / ".npm-global" / "bin" / "codex",
    Path.home() / ".volta" / "bin" / "codex",
)
MAX_BUNDLE_DIRECTORIES = 600
MAX_BUNDLE_DEPTH = 10


def _bundle_root(path: Path) -> Path | None:
    # Restrict discovery to the explicitly supported application bundles. Never
    # search the user's home, a repository, or the whole Applications directory.
    for parent in reversed(path.parents):
        if parent.suffix == ".app":
            return parent
    return None


def _bundle_executables(bundle: Path) -> Iterable[Path]:
    pending = deque([(bundle / "Contents", 0)])
    visited = 0
    while pending and visited < MAX_BUNDLE_DIRECTORIES:
        directory, depth = pending.popleft()
        visited += 1
        try:
            # Prefer likely runtime directories before unrelated app resources.
            entries = sorted(directory.iterdir(), key=lambda p: ("codex" not in p.name.lower(), p.name))
        except OSError:
            continue
        directories: list[tuple[Path, int]] = []
        for entry in entries:
            try:
                if entry.name == "codex" and entry.is_file() and os.access(entry, os.X_OK):
                    yield entry
                elif depth < MAX_BUNDLE_DEPTH and not entry.is_symlink() and entry.is_dir():
                    directories.append((entry, depth + 1))
            except OSError:
                continue
        # Descend into likely runtime subtrees before spending the search budget
        # on sibling resource directories (e.g. hundreds of localization packs).
        pending.extendleft(reversed(directories))
        while len(pending) + visited > MAX_BUNDLE_DIRECTORIES:
            pending.pop()


def discover_candidates(fallback_paths: Iterable[Path]) -> list[Path]:
    """Return explicit override, PATH, known installs, then bounded bundle search.

    Candidate execution and version validation belong to the caller. Discovery
    does not install software, write configuration, or invoke a login shell.
    """
    fallback_paths = tuple(Path(path).expanduser() for path in fallback_paths)
    candidates: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = os.path.abspath(path)
        if key not in seen:
            candidates.append(path)
            seen.add(key)

    override = os.environ.get(CODEX_BIN_ENV, "").strip()
    if override:
        add(Path(override).expanduser())
    discovered = shutil.which("codex")
    if discovered:
        add(Path(discovered))
    bundles: list[Path] = []
    for candidate in fallback_paths:
        add(candidate)
        bundle = _bundle_root(candidate)
        if bundle is not None and bundle not in bundles:
            bundles.append(bundle)
    for bundle in bundles:
        for candidate in _bundle_executables(bundle):
            add(candidate)
    return candidates
