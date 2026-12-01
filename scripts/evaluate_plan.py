#!/usr/bin/env python3
"""Run an isolated structured-output probe and an optional paired Plan trial."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import codex_output
import plan_blueprint
from plan_trial_trace import TrialConfig, run_trial
from scripts.evaluate_workflow import command, sha, utc, write_json


PROBE_VALUE = "plan-transport-ready"
PROBE_SCHEMA = {"type": "object", "properties": {"value": {"type": "string"}},
                "required": ["value"], "additionalProperties": False}
FIXTURE_INSTRUCTIONS = (
    "Read only the named fixture files in this checkout. Use local tools to inspect them. "
    "Do not read other projects, use external tools, delegate, or modify files. "
    "Return the requested JSON as your final response, without intermediate reports.\n"
)
GIT_LOCATION_OVERRIDES = {"GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                          "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                          "GIT_SHALLOW_FILE", "GIT_QUARANTINE_PATH"}


def init_checkout(repo, files):
    if os.environ.keys() & GIT_LOCATION_OVERRIDES:
        raise ValueError("Unset Git repository-location overrides before running the isolated trial.")
    repo.mkdir()
    for name, content in files.items():
        (repo / name).write_bytes(content)
    command(["git", "init", "--template=", "-b", "main"], repo)
    command(["git", "add", "--", *files], repo)
    command(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Plan Trial", "-c", "user.email=trial@example.invalid",
             "commit", "-m", "Freeze isolated Plan inputs"], repo)


class IsolatedTransport:
    """Use the production Plan prompt and renderer with an observable CLI lifecycle."""

    def __init__(self, server, mode, options, config, dest):
        self.server = server
        self.mode = mode
        self.options = {**options, "multiAgent": False}
        self.config = config
        self.dest = dest
        self.result = None
        self.report_source = None

    def request(self, argv, cwd, schema):
        output = self.dest / "cli-output.json"
        schema_file = self.dest / "schema.json"
        write_json(schema_file, schema)
        argv = list(argv)
        argv[argv.index("-o") + 1] = str(output)
        schema_index = argv.index("--output-schema")
        if self.options["structuredOutput"] == "schema":
            argv[schema_index + 1] = str(schema_file)
        else:
            del argv[schema_index:schema_index + 2]
        argv[-1] = self.server.structured_output_prompt(argv[-1], schema, self.options, require_tools=True)
        write_json(self.dest / "request.json", {
            "prompt_bytes": len(argv[-1].encode("utf-8")),
            "prompt_sha256": hashlib.sha256(argv[-1].encode("utf-8")).hexdigest(),
            "schema_sha256": sha(schema_file),
        })
        argv[1:1] = ["--disable", "multi_agent"]
        argv.insert(argv.index("exec") + 1, "--ephemeral")
        argv, env = self.server.codex_process_spec(argv, mode=self.mode)

        def valid_report(text):
            try:
                codex_output.parse_structured_output(text, schema)
                return True
            except ValueError:
                return False

        self.result = run_trial(argv, cwd, config=self.config, env=env, output_paths=[output],
                                evidence_path=self.dest / "trace.json", report_is_valid=valid_report)
        if self.result.status != "completed":
            raise RuntimeError(self.result.timeout_reason or self.result.error or self.result.status)
        with self.result.phase("schema_validation"):
            content = ""
            if output.is_file() and not output.is_symlink():
                try:
                    with output.open("rb") as stream:
                        content = stream.read(4_000_001)
                    content = content.decode("utf-8") if len(content) <= 4_000_000 else ""
                except (OSError, UnicodeError):
                    content = ""
            for source, candidate in (("file", content), ("final_message", self.result.last_agent_message)):
                if candidate:
                    try:
                        payload, _ = codex_output.parse_structured_output(candidate, schema)
                    except ValueError:
                        continue
                    self.report_source = source
                    return payload
            raise ValueError("CLI did not return a schema-valid report.")

    def plan(self, _task_id, operation, argv, cwd, _output, _slot):
        if operation != "plan" or "resume" in argv:
            raise ValueError("Plan trial requires a fresh, read-only Plan call.")
        server = self.server
        schema = server.schema_for_usage(json.loads((server.SCHEMA_ROOT / "plan.schema.json").read_text()), False)
        schema = server.task_rules.schema_for_rules(schema, enabled=False)
        if server.PROJECT_PROFILE["structuredPlan"]:
            schema = plan_blueprint.schema(schema)
        schema = server.collaboration_report.schema_for_report(schema)
        payload = self.request(argv, cwd, schema)
        return payload, None


def run_attempt(server, dest, mode, options, config, files, *, local=None):
    dest.mkdir()
    transport = IsolatedTransport(server, mode, options, config, dest)
    record = {"started_at": utc(), "status": "failed"}
    try:
        with tempfile.TemporaryDirectory(prefix="isolated-plan-") as directory:
            workspace = Path(directory).resolve()
            repo = workspace / "repo"
            init_checkout(repo, files)
            try:
                if local is None:
                    argv = [server.CODEX_BIN, "exec", "--json", "--sandbox", "read-only", "-C", str(repo),
                            "--output-schema", "schema", "-o", "output",
                            'Read probe.txt using one local tool. Return its exact text in the JSON field "value".']
                    result = transport.request(argv, repo, PROBE_SCHEMA)
                    if result != {"value": files["probe.txt"].decode("utf-8")}:
                        raise ValueError("Probe value did not match probe.txt.")
                    milestones = transport.result.milestones
                    if ("first_successful_command_completed" not in milestones
                            or transport.report_source != "file" or not transport.result.result_file_nonempty):
                        raise ValueError("Probe did not observe a successful local command and a written output file.")
                else:
                    run_plan(server, workspace, repo, dest, transport, local)
                record["status"] = "completed"
            finally:
                record["inputs_unchanged"] = all((repo / name).is_file() and (repo / name).read_bytes() == data
                                                 for name, data in files.items())
                if not record["inputs_unchanged"] and record["status"] == "completed":
                    record["status"] = "input_changed"
    except Exception as exc:
        record["failure"] = (type(exc).__name__ if transport.result is None else
                             transport.result.timeout_reason or "cli_or_report_failure")
    finally:
        if transport.result is not None:
            write_json(dest / "trace.json", transport.result.to_dict())
            record["cli_status"] = transport.result.status
            record["cli_elapsed_ms"] = transport.result.elapsed_ms
            record["report_source"] = transport.report_source
        record["finished_at"] = utc()
        write_json(dest / "record.json", record)
    print(json.dumps({"attempt": dest.name, **record}, ensure_ascii=False), flush=True)
    return record["status"] == "completed"


def run_plan(server, workspace, repo, dest, transport, local):
    profile = json.loads((ROOT / "profiles/example.json").read_text())
    profile.update(id="isolated-plan-trial", name="Isolated Plan Trial", workspaceRoot=str(workspace),
                   repoRoot=str(repo), docsRoot=str(workspace / "docs"), worktreesRoot=str(workspace / "trees"),
                   htmlTaskRoot=str(workspace / "docs" / "html"), repositoryUrl="", projectFacts=[], structuredPlan=local,
                   planTemplate="", knowledgeRepository={"enabled": False},
                   skills={stage: [] for stage in profile["skills"]})
    profile["memory"]["enabled"] = False
    server.RUNTIME_BASE = workspace / "runtime"
    server.apply_project_profile(profile, workspace / "profile.json")
    identity = str(uuid.uuid4())
    html = server.HTML_TASK_ROOT / "plan.html"
    task = {
        "id": identity, "title": "隔离 Plan 对照", "stage": "discuss",
        "maxStageIndex": server.STAGE_INDEX["discuss"], "sessions": {}, "events": [],
        "source": {"type": "text", "text": (repo / "requirements.md").read_text(encoding="utf-8")},
        "discussion": {"status": "ready", "threadId": "isolated-plan-seed",
                       "result": {"summary": "已确认需求", "ready_for_plan": True, "questions": []}},
        "plan": {"status": "idle", "approved": False},
        "worktree": {"status": "ready", "path": str(repo), "branch": "main", "name": "fixture"},
        "paths": {"planRelative": "plan.md", "htmlRelative": str(html), "htmlAbsolute": str(html),
                  "htmlUrl": "/task-html/plan.html"},
        "execution": {}, "verification": {"approved": False},
    }
    server.TASKS[identity] = task
    render = plan_blueprint.render

    def measured_render(*args, **kwargs):
        with transport.result.phase("local_render"):
            return render(*args, **kwargs)

    try:
        with patch.object(server, "run_codex_structured", transport.plan), \
                patch.object(plan_blueprint, "render", measured_render):
            server.plan_job(identity, {}, "读取 module.py，再按已确认的需求返回方案与验收口径。")
        if task["plan"]["status"] != "ready":
            raise ValueError("Plan did not publish both artifacts.")
        (dest / "plan.md").write_bytes(Path(task["plan"]["draftPath"]).read_bytes())
        (dest / "plan.html").write_bytes(html.read_bytes())
    finally:
        server.TASKS.pop(identity, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New local evidence directory.")
    parser.add_argument("--case-dir", type=Path, help="After the probe, compare Plan modes on requirements.md and module.py.")
    parser.add_argument("--connection", help="Use an existing background connection for both arms.")
    parser.add_argument("--idle", type=int, default=120)
    parser.add_argument("--hard", type=int, default=600)
    args = parser.parse_args()
    if not 0 < args.idle <= args.hard:
        parser.error("Require 0 < idle <= hard.")
    config = TrialConfig(idle_timeout=args.idle, hard_timeout=args.hard)
    case = None
    if args.case_dir:
        case = {name: (args.case_dir / name).read_bytes() for name in ("requirements.md", "module.py")}
        if any(not data or len(data) > 64000 for data in case.values()):
            parser.error("Both fixture files must have 1–64,000 bytes.")
        case["AGENTS.md"] = FIXTURE_INSTRUCTIONS.encode()
    import server
    mode = args.connection or server.codex_connections.background_connection()["id"]
    options = server.codex_connections.background_execution_options(mode=mode)
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True)
    write_json(output / "protocol.json", {
        "connection": mode, "structured_output": options["structuredOutput"], "idle_seconds": args.idle,
        "hard_seconds": args.hard, "closeout_seconds": config.closeout_timeout, "retries": 0,
        "order": ["probe", "legacy", "local"] if case is not None else ["probe"],
        "case_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in (case or {}).items()},
    })
    probe = {"probe.txt": (PROBE_VALUE + "\n").encode(), "AGENTS.md": FIXTURE_INSTRUCTIONS.encode()}
    if not run_attempt(server, output / "probe", mode, options, config, probe):
        return 2
    if case is None:
        return 0
    results = [run_attempt(server, output / name, mode, options, config, case, local=local)
               for name, local in [("legacy", False), ("local", True)]]
    return 0 if all(results) else 2


if __name__ == "__main__":
    sys.exit(main())
