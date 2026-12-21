"""Non-interactive worktree preparation with per-gitlink local reuse."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import time


class PreparationError(RuntimeError):
    """User-facing failure. Do not include Git command lines, URLs or credential output."""


def run(command: list[str], cwd: Path, *, timeout: float, extra_env=None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="false",
               SSH_ASKPASS="false", SSH_ASKPASS_REQUIRE="never", GCM_INTERACTIVE="Never",
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
    env.update(extra_env or {})
    process = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, errors="replace")
    try:
        output, errors = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # git-remote-https and credential helpers inherit both pipes. Closing
        # only the direct child leaves orphaned prompts and stale index locks.
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            except ProcessLookupError:
                pass
        else:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()
        raise PreparationError("Git 操作超时，已停止本次操作。") from None
    return subprocess.CompletedProcess(command, process.returncode, output, errors)


def _links(repo, git):
    # Match committed gitlinks by path, including custom submodule names and
    # paths with whitespace. Never select a revision from a cached branch tip.
    links = {}
    for entry in git(repo, "ls-tree", "-rz", "HEAD").split("\0"):
        if entry.startswith("160000 commit "):
            metadata, relative = entry.split("\t", 1)
            links[relative] = metadata.split()[-1]
    if not links:
        return
    if git(repo, "diff", "--quiet", "HEAD", "--", ".gitmodules", optional=True) is None:
        raise PreparationError("工作树的 .gitmodules 与锁定版本不一致，请核对后重试。")
    names = {}
    config = git(repo, "config", "--null", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$")
    for record in config.split("\0"):
        if record:
            key, path = record.split("\n", 1)
            names[path] = key[len("submodule."):-len(".path")]
    for path, oid in links.items():
        name = names.get(path)
        if (not name or Path(name).is_absolute() or ".." in Path(name).parts or
                (repo / path).resolve() != repo / path or repo not in (repo / path).parents):
            raise PreparationError("子模块路径与 .gitmodules 不一致，请核对工作树。")
        if git(repo, "ls-files", "--stage", "-z", "--", path) != f"160000 {oid} 0\t{path}\0":
            raise PreparationError(f"子模块 {path} 的暂存版本与任务提交不一致，已保留本地改动。")
        yield name, path, oid


def initialize(primary: Path, worktree: Path, *, notify=None, timeout=900) -> str:
    """Pin every module to the committed gitlink. Do not sync shared URL overrides."""
    deadline = time.monotonic() + timeout
    messages = []

    def log(line):
        messages.append(line)
        if notify:
            notify(line)

    def git(repo, *args, optional=False, env=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PreparationError("子模块准备超时。")
        result = run(["git", "--literal-pathspecs", "-c", "submodule.recurse=false", *args], repo, timeout=min(remaining, 180), extra_env=env)
        if not result.returncode:
            return result.stdout
        if optional:
            return None
        raise PreparationError(f"Git {args[0]} 失败，请核对本地改动、网络和 Git 凭据。")

    primary_git = Path(git(primary, "rev-parse", "--absolute-git-dir").strip())
    root = worktree.resolve()

    def local_update(repo, child, name, cache, oid, update):
        already_cloned = (child / ".git").exists()
        readable = already_cloned and git(child, "cat-file", "-t", oid, optional=True) == "commit\n"
        if not readable and (not cache.is_dir() or cache.resolve() != cache or
                             git(cache, "cat-file", "-t", oid, optional=True) != "commit\n"):
            return False
        log(f"{child.relative_to(root)} · 复用本地提交 {oid[:12]}")
        if already_cloned:
            # Existing clones can have a custom remote. Fetch the single
            # gitlink directly without writing tracking branches or FETCH_HEAD.
            if not readable and git(child, "fetch", "--no-recurse-submodules", "--no-tags", "--no-write-fetch-head",
                                    cache.as_uri(), oid, optional=True, env={"GIT_ALLOW_PROTOCOL": "file"}) is None:
                return False
            git(repo, "submodule", "update", "--checkout", "--no-fetch", "--", str(child.relative_to(repo)))
            return True

        url = git(repo, "config", "--get", f"submodule.{name}.url").rstrip("\n")
        # Git rejects missing bare filesystem paths before it consults
        # insteadOf. Feed it a URI for those paths during clone only.
        clone_url = Path(url).as_uri() if os.path.isabs(url) else url
        index = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
        env = {"GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_COUNT": str(index + 2),
               f"GIT_CONFIG_KEY_{index}": f"url.{cache.as_uri()}.insteadOf",
               f"GIT_CONFIG_VALUE_{index}": clone_url,
               f"GIT_CONFIG_KEY_{index + 1}": f"submodule.{name}.url",
               f"GIT_CONFIG_VALUE_{index + 1}": clone_url}
        ready = git(repo, *update, optional=True, env=env) is not None
        if clone_url != url and (child / ".git").exists() and git(
                child, "config", "--local", "--get", "remote.origin.url", optional=True) == clone_url + "\n":
            git(child, "config", "--local", "remote.origin.url", url)
        return ready

    def visit(repo, source_git):
        for name, relative, oid in _links(repo, git):
            child = repo / relative
            path = child.relative_to(root)
            cache = source_git / "modules" / name
            try:
                if (child / ".git").exists():
                    if Path(git(child, "rev-parse", "--show-toplevel").strip()).resolve() != child:
                        raise PreparationError("子模块目录异常。")
                    if git(child, "status", "--porcelain", "--ignore-submodules=all").strip():
                        raise PreparationError("存在未提交改动，已保留原文件。")
                elif child.exists() and any(child.iterdir()):
                    raise PreparationError("目录非空，已保留原文件。")
                # init resolves relative URLs and respects existing user-local
                # configuration. The cache substitution lives in this call only.
                git(repo, "submodule", "init", "--", relative)
                ready = ((child / ".git").exists()
                         and (git(child, "rev-parse", "--verify", "HEAD", optional=True) or "").strip() == oid)
                if not ready:
                    update = ("submodule", "update", "--checkout", "--", relative)
                    if not local_update(repo, child, name, cache, oid, update):
                        log(f"{path} · 本地无法补齐 {oid[:12]}，正在非交互拉取")
                        git(repo, *update)
                if not (child / ".git").exists() or git(child, "rev-parse", "HEAD").strip() != oid:
                    raise PreparationError("检出的版本与任务锁定版本不一致。")
                log(f"{path} · 已核对 {oid[:12]}")
            except PreparationError as exc:
                raise PreparationError(f"子模块 {path} 准备失败。{exc} 工作树已保留，可重试创建 Worktree。") from exc
            visit(child, cache)

    visit(root, primary_git)
    status = git(root, "submodule", "status", "--recursive")
    if any(line.startswith(("-", "+", "U")) for line in status.splitlines()):
        raise PreparationError("子模块递归版本核对失败，请检查工作树后重试。")
    return "\n".join(messages) or "无需初始化子模块。"
