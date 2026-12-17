"""Small, non-retrying CLI boundary for the Feishu / Multica bridge.

Credentials remain owned by the installed CLIs.  This module never reads their
configuration files and never includes unfiltered CLI output in exceptions.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Any
import uuid


MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_RESULT_BYTES = 10 * 1024 * 1024
_RESULT_NAMES = {"bridge-conflict-result.json", "bridge-prd-result.json"}
_ATTACHMENT_NAMES = _RESULT_NAMES | {"bridge-source-snapshot.json"}
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")
_MESSAGE_ID = re.compile(r"om_[A-Za-z0-9_-]+\Z")


class CommandError(Exception):
    """A failed CLI operation; uncertain writes must be reconciled, not retried."""

    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message)
        self.uncertain = uncertain


def _uuid(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise ValueError(f"{label} must be a UUID")
    return str(uuid.UUID(value))


def _command(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value or any(
        not isinstance(item, str) or not item or "\0" in item for item in value
    ):
        raise ValueError(f"{label} must be a nonempty argument list")
    return list(value)


def _json_output(raw: str) -> Any:
    """Accept a CLI's progress line before its single JSON value."""
    decoder = json.JSONDecoder()
    for found in re.finditer(r"(?m)^\s*(?=[\[{])", raw):
        start = found.end()
        try:
            value, end = decoder.raw_decode(raw, start)
        except ValueError:
            continue
        if raw[end:].strip():
            continue
        return value
    raise ValueError("CLI returned no complete JSON value")


def _error_code(value: Any) -> str:
    """Only return controlled, short machine identifiers, never error messages."""
    if not isinstance(value, dict):
        return ""
    error = value.get("error")
    candidate = error if isinstance(error, dict) else value
    values = []
    for key in ("type", "subtype", "code"):
        item = candidate.get(key)
        if isinstance(item, (str, int)) and not isinstance(item, bool):
            item = str(item)
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", item):
                values.append(item)
    return ":".join(values)


def _failed(value: Any) -> bool:
    return isinstance(value, dict) and (
        value.get("ok") is False
        or value.get("success") is False
        or bool(value.get("error"))
        or (type(value.get("code")) is int and value["code"] != 0)
    )


def _object(value: Any, key: str) -> dict:
    if isinstance(value, dict) and isinstance(value.get("data"), dict):
        value = value["data"]
    if isinstance(value, dict) and isinstance(value.get(key), dict):
        value = value[key]
    if not isinstance(value, dict):
        raise ValueError(f"CLI returned no {key} object")
    return value


def _list(value: Any, key: str) -> list:
    if isinstance(value, dict):
        value = value.get("data", value)
    if isinstance(value, dict):
        value = value.get(key, value.get("items"))
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"CLI returned no {key} list")
    return value


class CliClients:
    def __init__(self, config: dict, work_dir: Path):
        self.config = dict(config)
        self.work_dir = Path(work_dir).expanduser().resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.lark = _command(config.get("lark_command", ["lark-cli"]), "lark_command")
        self.multica = _command(config.get("multica_command", ["multica"]), "multica_command")
        self.profile = config["lark_profile"]
        if not isinstance(self.profile, str) or not self.profile or "\0" in self.profile:
            raise ValueError("lark_profile is required")
        self.server_url = config["server_url"]
        if not isinstance(self.server_url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/?", self.server_url):
            raise ValueError("server_url must be an HTTPS origin without credentials")
        self.workspace_id = _uuid(config["workspace_id"], "workspace_id")
        self.timeout = config.get("command_timeout", config.get("command_timeout_seconds", 90))
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float)) or not 1 <= self.timeout <= 600:
            raise ValueError("command_timeout_seconds must be between 1 and 600")

    def _multica(self, *args: str) -> list[str]:
        return [*self.multica, "--server-url", self.server_url,
                "--workspace-id", self.workspace_id, *args]

    def _lark(self, *args: str) -> list[str]:
        return [*self.lark, "--profile", self.profile, *args]

    def _execute(self, argv: list[str], operation: str, *, mutation: bool = False,
                 expect_json: bool = True, cwd: Path | None = None) -> Any:
        env = os.environ.copy()
        env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
        env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                result = subprocess.run(
                    argv, cwd=str(cwd or self.work_dir), stdin=subprocess.DEVNULL,
                    stdout=stdout, stderr=stderr, timeout=self.timeout, env=env,
                    shell=False, check=False,
                )
            except subprocess.TimeoutExpired:
                raise CommandError(f"{operation}: command timed out", uncertain=mutation) from None
            except OSError:
                raise CommandError(f"{operation}: command could not start") from None
            stdout.seek(0)
            stderr.seek(0)
            raw_stdout = stdout.read(MAX_OUTPUT_BYTES + 1)
            raw_stderr = stderr.read(MAX_OUTPUT_BYTES + 1)
        if len(raw_stdout) > MAX_OUTPUT_BYTES or len(raw_stderr) > MAX_OUTPUT_BYTES:
            raise CommandError(f"{operation}: CLI output exceeded limit", uncertain=mutation)
        try:
            out = raw_stdout.decode("utf-8")
            err = raw_stderr.decode("utf-8")
        except UnicodeDecodeError:
            raise CommandError(f"{operation}: CLI returned invalid UTF-8", uncertain=mutation) from None
        parsed = None
        for candidate in (out, err):
            try:
                item = _json_output(candidate)
            except ValueError:
                continue
            if _failed(item):
                code = _error_code(item)
                raise CommandError(f"{operation}: CLI rejected request" + (f" ({code})" if code else ""), uncertain=mutation)
            if candidate is out:
                parsed = item
        if result.returncode != 0:
            raise CommandError(f"{operation}: CLI exited {result.returncode}", uncertain=mutation)
        if expect_json and parsed is None:
            raise CommandError(f"{operation}: missing JSON receipt", uncertain=mutation)
        return parsed if expect_json else out

    def preflight(self) -> dict:
        """Read-only identity, authentication and exact runtime checks."""
        identity = self._execute(self._lark("whoami", "--as", "bot"), "lark identity")
        expected = self.config["expected_app_id"]
        if not isinstance(identity, dict) or identity.get("appId") != expected or identity.get("identity") != "bot" or identity.get("available") is not True:
            raise CommandError("lark identity: wrong or unavailable bot application")
        event = self._execute(self._lark("event", "consume", "im.message.receive_v1", "--as", "bot",
                                        "--timeout", "10s", "--dry-run"), "lark event preflight")
        decision = event.get('data', {}).get('decision', {}) if isinstance(event, dict) else {}
        if event.get('ok') is not True or decision.get('status') != 'ready':
            raise CommandError('lark event: message permissions or published event are not ready')
        reader_command = _command(self.config.get('reader_lark_command', self.lark), 'reader_lark_command')
        reader_profile = self.config.get('reader_profile')
        if reader_profile:
            reader = self._execute([*reader_command, '--profile', reader_profile, 'whoami', '--as', 'bot'], 'reader identity')
            if (reader.get('appId') != self.config.get('expected_reader_app_id') or reader.get('identity') != 'bot'
                    or reader.get('available') is not True):
                raise CommandError('reader identity: wrong or unavailable bot application')
        # auth status is plain text and may contain a token prefix: never return it.
        self._execute(self._multica("auth", "status"), "multica authentication", expect_json=False)
        runtime = _uuid(self.config["runtime_id"], "runtime_id")
        agents = []
        for key in ("agent_conflict_id", "agent_prd_id"):
            agent_id = _uuid(self.config[key], key)
            raw = self._execute(self._multica("agent", "get", agent_id, "--output", "json"), "multica agent")
            try:
                agent = _object(raw, "agent")
            except ValueError:
                raise CommandError("multica agent: missing agent receipt") from None
            if agent.get("id") != agent_id or agent.get("runtime_id") != runtime:
                raise CommandError("multica agent: agent or runtime does not match configuration")
            if agent.get("archived_at") or agent.get("archived") is True:
                raise CommandError("multica agent: configured agent is archived")
            agents.append({"id": agent_id, "runtime_id": runtime})
        return {"ok": True, "app_id": expected, "profile": self.profile, "identity": "bot", "agents": agents}

    def get_issue(self, issue_id: str) -> dict:
        raw = self._execute(self._multica('issue', 'get', _uuid(issue_id, 'issue_id'), '--output', 'json'), 'get issue')
        return _object(raw, 'issue')

    def create_issue(self, agent_id: str, title: str, body: str, attachment: Path | None = None) -> dict:
        agent_id = _uuid(agent_id, "agent_id")
        if agent_id not in (self.config["agent_conflict_id"], self.config["agent_prd_id"]):
            raise ValueError("agent_id is outside this bridge's configured agents")
        if not isinstance(title, str) or not title.strip() or len(title) > 512 or "\0" in title:
            raise ValueError("invalid issue title")
        if not isinstance(body, str) or not body.strip() or len(body.encode("utf-8")) > MAX_RESULT_BYTES:
            raise ValueError("invalid issue body")
        with tempfile.TemporaryDirectory(prefix="create-", dir=self.work_dir) as folder:
            root = Path(folder)
            (root / "description.md").write_text(body, encoding="utf-8")
            argv = self._multica("issue", "create", "--assignee-id", agent_id,
                                 "--title", title, "--description-file", "description.md", "--output", "json")
            if attachment is not None:
                source = Path(attachment)
                if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_RESULT_BYTES:
                    raise ValueError("attachment must be a bounded regular file")
                name = source.name
                if name not in _ATTACHMENT_NAMES:
                    raise ValueError("unexpected review attachment filename")
                shutil.copyfile(source, root / name)
                argv += ["--attachment", name]
            raw = self._execute(argv, "create issue", mutation=True, cwd=root)
        try:
            issue = _object(raw, "issue")
            issue_id = _uuid(issue.get("id"), "issue.id")
            identifier = issue.get("identifier")
            if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*-[0-9]+", identifier):
                raise ValueError("missing issue identifier")
            if issue.get("workspace_id", self.workspace_id) != self.workspace_id:
                raise ValueError("wrong workspace")
            if issue.get("assignee_id", agent_id) != agent_id:
                raise ValueError("wrong agent")
        except ValueError:
            raise CommandError("create issue: invalid receipt; reconcile before resubmitting", uncertain=True) from None
        return {"id": issue_id, "identifier": identifier}

    def issue_runs(self, issue_id: str) -> list:
        issue_id = _uuid(issue_id, "issue_id")
        raw = self._execute(self._multica("issue", "runs", issue_id, "--output", "json"), "issue runs")
        try:
            return _list(raw, "runs")
        except ValueError:
            raise CommandError("issue runs: invalid response") from None

    def run_messages(self, run_id: str, issue_id: str) -> list:
        run_id, issue_id = _uuid(run_id, "run_id"), _uuid(issue_id, "issue_id")
        raw = self._execute(self._multica("issue", "run-messages", run_id, "--issue", issue_id, "--output", "json"), "run messages")
        try:
            return _list(raw, "messages")
        except ValueError:
            raise CommandError("run messages: invalid response") from None

    def download_result(self, attachment_id: str, filename: str, destination: Path) -> dict:
        attachment_id = _uuid(attachment_id, "attachment_id")
        if filename not in _RESULT_NAMES:
            raise ValueError("unexpected result filename")
        destination = Path(destination)
        if not destination.is_absolute():
            destination = self.work_dir / destination
        destination = destination.resolve()
        if not destination.is_relative_to(self.work_dir):
            raise ValueError("download destination must be inside work_dir")
        destination.mkdir(parents=True, exist_ok=True)
        # A separate empty directory makes stale or different-name files unable
        # to masquerade as this response. The CLI determines the actual name.
        folder = Path(tempfile.mkdtemp(prefix=f"{attachment_id}-", dir=destination))
        relative = str(folder.relative_to(self.work_dir))
        self._execute(self._multica("attachment", "download", attachment_id, "--output-dir", relative), "download result", expect_json=False)
        children = list(folder.iterdir())
        expected = folder / filename
        if len(children) != 1 or children[0].name != filename:
            raise CommandError("download result: attachment filename does not match receipt")
        info = expected.lstat()
        if not stat.S_ISREG(info.st_mode) or expected.is_symlink() or not expected.resolve().is_relative_to(folder):
            raise CommandError("download result: unsafe downloaded file")
        if info.st_size > MAX_RESULT_BYTES:
            raise CommandError("download result: JSON exceeds 10 MB")
        try:
            with expected.open("rb") as stream:
                data = stream.read(MAX_RESULT_BYTES + 1)
            if len(data) > MAX_RESULT_BYTES:
                raise ValueError("oversized")
            value = json.loads(data.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("not an object")
        except (ValueError, UnicodeDecodeError):
            raise CommandError("download result: invalid JSON object") from None
        return value

    def reply(self, message_id: str, text: str, idempotency_key: str) -> dict:
        if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
            raise ValueError("invalid message_id")
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 16000 or "\0" in text:
            raise ValueError("reply must be nonempty and at most 16000 UTF-8 bytes")
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,50}", idempotency_key):
            raise ValueError("invalid idempotency key")
        raw = self._execute(self._lark(
            "im", "+messages-reply", "--message-id", message_id, "--text", text,
            "--idempotency-key", idempotency_key, "--as", "bot", "--format", "json",
        ), "reply", mutation=True)
        try:
            if not isinstance(raw, dict) or raw.get("ok") is not True or raw.get("identity") != "bot":
                raise ValueError("wrong identity")
            receipt = _object(raw, "message")
            if not isinstance(receipt.get("message_id"), str) or not _MESSAGE_ID.fullmatch(receipt["message_id"]):
                raise ValueError("missing message id")
        except ValueError:
            raise CommandError("reply: missing bot delivery receipt", uncertain=True) from None
        return {key: receipt[key] for key in ("message_id", "chat_id", "create_time") if key in receipt}
