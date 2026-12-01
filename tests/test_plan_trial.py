from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from plan_trial_trace import TrialConfig, TrialResult, run_trial
from scripts import evaluate_plan


class PlanTrialTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_child(self, code, *, idle=.4, hard=2, closeout=.15, **kwargs):
        config = TrialConfig(idle_timeout=idle, hard_timeout=hard, closeout_timeout=closeout,
                             poll_interval=.01, kill_grace=.2)
        return run_trial([sys.executable, "-B", "-c", code], self.root, config=config,
                         evidence_path=self.root / "trace.json", **kwargs)

    def test_valid_report_and_turn_complete_then_process_really_exits(self):
        result = self.run_child("""
import json
from pathlib import Path
print(json.dumps({'type': 'item.completed', 'item': {
    'type': 'command_execution', 'id': 'item-1', 'exit_code': 0, 'command': 'PRIVATE'}}), flush=True)
Path('result.json').write_text('{"value":"sample"}')
print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 3, 'output_tokens': 1}}), flush=True)
import time
time.sleep(.12)
""", output_paths=["result.json"], report_is_valid=lambda text: json.loads(text) == {"value": "sample"})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(result.result_file_nonempty)
        for stage in ("first_successful_tool_completed", "valid_report_received", "turn_completed", "process_exit"):
            self.assertIn(stage, result.milestones)
        trace = (self.root / "trace.json").read_text()
        self.assertNotIn("PRIVATE", trace)
        self.assertEqual(json.loads(trace)["usage"]["output_tokens"], 1)

    def test_text_only_and_reconnect_noise_do_not_defer_idle_timeout(self):
        result = self.run_child("""
import json, sys, time
print(json.dumps({'type': 'item.completed', 'item': {'type':'agent_message', 'text': 'not a report'}}), flush=True)
while True:
    print('Reconnecting 1/5, Bearer PRIVATE', file=sys.stderr, flush=True)
    time.sleep(.025)
""", report_is_valid=lambda _: False)
        self.assertEqual((result.timeout_reason, result.timeout_phase), ("idle", "awaiting_turn_completed"))
        self.assertNotIn("valid_report_received", result.milestones)
        self.assertNotIn("PRIVATE", (self.root / "trace.json").read_text())

    def test_terminal_turn_and_retained_process_are_closeout_timeout(self):
        result = self.run_child("""
import json, time
print(json.dumps({'type': 'turn.completed'}), flush=True)
time.sleep(10)
""")
        self.assertEqual((result.timeout_reason, result.timeout_phase), ("closeout", "cli_closeout"))
        self.assertIn("process_exit", result.milestones)

    def test_real_progress_cannot_extend_hard_limit(self):
        result = self.run_child("""
import json, time
for idx in range(100):
    print(json.dumps({'type': 'item.completed', 'item': {
        'type': 'command_execution', 'id': str(idx), 'exit_code': 0}}), flush=True)
    time.sleep(.045)
""", idle=.4, hard=.6)
        self.assertEqual(result.timeout_reason, "hard")
        self.assertGreater(result.progress_count, 2)

    def test_report_validation_cannot_block_the_cli_deadline(self):
        ready = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_validation(_):
            ready.set()
            release.wait(2)
            return True

        result = self.run_child("""
import json, time
print(json.dumps({'type': 'item.completed', 'item': {
    'type': 'agent_message', 'text': '{}'}}), flush=True)
time.sleep(10)
""", idle=.5, hard=.5, report_is_valid=slow_validation)
        self.assertTrue(ready.is_set())
        self.assertEqual(result.timeout_reason, "hard")
        self.assertLess(result.elapsed_ms, 1500)

    def test_inherited_git_location_override_is_rejected_before_checkout_setup(self):
        with patch.dict("os.environ", {"GIT_INDEX_FILE": str(self.root / "outside-index")}):
            with self.assertRaisesRegex(ValueError, "Git repository-location"):
                evaluate_plan.init_checkout(self.root / "checkout", {})
        self.assertFalse((self.root / "checkout").exists())

    def test_both_plan_paths_publish_after_successful_isolated_transport(self):
        import server

        def response(_argv, _cwd, **kwargs):
            output, = kwargs["output_paths"]
            schema = json.loads(output.with_name("schema.json").read_text())
            payload = {"summary": "保存旧进度", "delivery_kind": "implementation",
                       "blocking_issues": [], "scope": ["恢复存档"], "non_scope": [],
                       "acceptance": ["保留有效存档"], "risks": [], "collaboration": None}
            if "sections" in schema["properties"]:
                payload["sections"] = [{"title": "实施", "markdown": "检查存档。"}]
                payload["flows"] = [{"title": "恢复", "entry": "done",
                                     "nodes": [{"id": "done", "title": "恢复完成", "kind": "result",
                                                "detail": "保存旧进度"}], "edges": []}]
            else:
                payload.update(markdown="# 恢复存档", html="<html>保存旧进度</html>")
            content = json.dumps(payload)
            self.assertTrue(kwargs["report_is_valid"](content))
            output.write_text(content)
            return TrialResult(status="completed", turn_completed=True, exit_code=0)

        files = {"module.py": b"VALUE = 1\n", "requirements.md": b"Keep old saves."}
        with patch.object(server, "codex_process_spec", side_effect=lambda argv, **_: (argv, {})), \
                patch.object(evaluate_plan, "run_trial", side_effect=response):
            original = server.PROJECT_PROFILE, server.PROFILE_PATH
            runtime = server.RUNTIME_BASE
            try:
                for name, mode in (("legacy", False), ("local", True)):
                    target = self.root / name
                    self.assertTrue(evaluate_plan.run_attempt(
                        server, target, "account", {"structuredOutput": "schema"}, TrialConfig(), files, local=mode))
                    self.assertTrue((target / "plan.md").is_file())
                    self.assertIn("保存旧进度", (target / "plan.html").read_text())
                    phases = json.loads((target / "trace.json").read_text())["phases"]
                    self.assertEqual([p["name"] for p in phases],
                                     ["schema_validation", "local_render"] if mode else ["schema_validation"])
            finally:
                server.RUNTIME_BASE = runtime
                server.apply_project_profile(*original, require_repo=False)
