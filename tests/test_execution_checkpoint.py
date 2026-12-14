"""An interruption keeps observable work without granting any completion gate."""
import copy
import unittest

import execution_checkpoint as checkpoint


class ExecutionCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.execution = {"result": {"outcome": "blocked"}, "review": {"verdict": "needs_fix"}}
        self.basis = {"worktree": "/tmp/project", "head": "commit", "code_digest": "code",
                      "plan_digest": "plan", "attachment_digest": "image", "inputs": "inputs"}
        self.requested = [{"check_id": "first", "scope": "first scope"},
                          {"check_id": "second", "scope": "second scope"}]
        checkpoint.start(self.execution, "run-1", "review", self.basis, self.requested, "start")

    def command(self, event_id, command="python check.py", code=0, output="Checked scope", *, basis=None, app=False):
        basis = self.basis if basis is None else basis
        item = {"id": event_id, "type": "commandExecution" if app else "command_execution", "command": command}
        def event(state):
            return ({"method": "item/" + state, "params": {"item": copy.deepcopy(item)}} if app
                    else {"type": "item." + state, "item": copy.deepcopy(item)})
        checkpoint.observe(self.execution, "run-1", event("started"), basis, "started")
        item.update({"exitCode" if app else "exit_code": code,
                     "aggregatedOutput" if app else "aggregated_output": output})
        return checkpoint.observe(self.execution, "run-1", event("completed"), basis, "finished")

    def resume(self, *, basis=None, requested=None):
        checkpoint.finish(self.execution, "run-1", "interrupted", "stop", reason="timeout")
        return checkpoint.resume_view(self.execution, "review", basis or self.basis,
                                      self.requested if requested is None else requested)

    def test_receipts_survive_json_reload_and_never_close_checks(self):
        import json
        self.assertTrue(self.command("a"))
        original = copy.deepcopy((self.execution["result"], self.execution["review"]))
        self.execution = json.loads(json.dumps(self.execution))
        resumed = self.resume()
        self.assertEqual(resumed["commands"][0]["runId"], "run-1")
        self.assertEqual(resumed["commands"][0]["exitCode"], 0)
        self.assertEqual(resumed["remaining"], self.requested)
        self.assertEqual(resumed["reviewed"], [])
        self.assertEqual((self.execution["result"], self.execution["review"]), original)

    def test_failed_then_successful_commands_both_survive(self):
        self.command("failed", code=1, output="FAIL: old save remains broken")
        self.command("passed", code=0, output="New command run completed")
        resumed = self.resume()
        self.assertEqual({row["exitCode"] for row in resumed["commands"]}, {0, 1})
        self.assertTrue(any("FAIL" in row["outputExcerpt"] for row in resumed["commands"]))

    def test_app_server_receipt_and_idempotent_event(self):
        self.assertTrue(self.command("app-command", app=True))
        self.assertFalse(self.command("app-command", app=True))
        self.assertEqual(len(self.resume()["commands"]), 1)

    def test_stale_source_requirements_or_attachment_do_not_reuse(self):
        self.command("a")
        for field in ("head", "code_digest", "plan_digest", "attachment_digest", "inputs"):
            with self.subTest(field=field):
                current = {**self.basis, field: "changed"}
                resumed = self.resume(basis=current)
                self.assertEqual(resumed["commands"], [])
                self.assertEqual(resumed["remaining"], self.requested)
                self.assertEqual(resumed["staleRunIds"], ["run-1"])

    def test_missing_start_event_or_source_change_during_command_is_not_current(self):
        event = {"type": "item.completed", "item": {"id": "unknown", "type": "command_execution",
                 "command": "python check.py", "exit_code": 0, "aggregated_output": "passed"}}
        self.assertTrue(checkpoint.observe(self.execution, "run-1", event, self.basis, "now"))
        event["item"]["id"] = "changed"
        start = {"type": "item.started", "item": copy.deepcopy(event["item"])}
        checkpoint.observe(self.execution, "run-1", start, {**self.basis, "code_digest": "old"}, "start")
        checkpoint.observe(self.execution, "run-1", event, self.basis, "end")
        self.assertEqual(self.resume()["commands"], [])
        records = self.execution["runCheckpoints"]["review"]["commands"]
        self.assertEqual(len(records), 2)
        self.assertTrue(all(row["freshness"] == "unknown" for row in records))

    def test_command_after_interrupted_write_can_bind_new_candidate(self):
        candidate = {**self.basis, "code_digest": "new-file-bytes"}
        self.command("after-write", basis=candidate)
        resumed = self.resume(basis=candidate)
        self.assertEqual([row["eventId"] for row in resumed["commands"]], ["after-write"])

    def test_validated_partial_scope_keeps_missing_and_failed_items_pending(self):
        receipt = {"runId": "run-1", "sessionSlot": "review", "finishedAt": "end", "toolCompletions": 2}
        passed = {**self.requested[0], "status": "passed", "evidence_refs": ["file.py:1"]}
        self.assertTrue(checkpoint.record_coverage(self.execution, "run-1", [passed], self.basis,
                                                   "now", receipt=receipt))
        resumed = self.resume()
        self.assertEqual(resumed["remaining"], [self.requested[1]])
        self.assertEqual(resumed["reviewed"][0]["receipt"]["runId"], "run-1")
        failure = {**self.requested[1], "status": "failed", "evidence_refs": ["broken.py:3"]}
        self.assertTrue(checkpoint.record_coverage(self.execution, "run-1", [failure], self.basis,
                                                   "now", receipt=receipt))
        self.assertEqual(self.resume()["remaining"], [self.requested[1]])
        self.assertFalse(checkpoint.record_coverage(self.execution, "run-1", [{**failure, "status": "passed"}],
                                                    self.basis, "now", receipt=receipt))

    def test_unbound_or_out_of_scope_coverage_is_rejected(self):
        for receipt in ({}, {"runId": "another", "sessionSlot": "review", "finishedAt": "end", "toolCompletions": 1},
                        {"runId": "run-1", "sessionSlot": "execution", "finishedAt": "end", "toolCompletions": 1}):
            self.assertFalse(checkpoint.record_coverage(self.execution, "run-1", self.requested, self.basis,
                                                        "now", receipt=receipt))
        self.assertEqual(self.resume()["reviewed"], [])

    def test_cancelled_or_completed_record_does_not_resume(self):
        self.command("a")
        for status in ("cancelled", "completed"):
            self.execution["runCheckpoints"]["review"]["status"] = status
            self.assertEqual(self.resume()["commands"], [])

    def test_new_scope_cannot_reach_through_history(self):
        self.command("a")
        self.resume()
        changed = self.requested + [{"check_id": "third", "scope": "new requirement"}]
        checkpoint.start(self.execution, "run-2", "review", self.basis, changed, "start-2")
        checkpoint.finish(self.execution, "run-2", "interrupted", "stop-2")
        self.assertEqual(checkpoint.resume_view(self.execution, "review", self.basis, self.requested)["commands"], [])

    def test_unknown_scope_stays_explicit_in_prompt(self):
        checkpoint.start(self.execution, "run-1", "review", self.basis, [], "start")
        # Reusing a run ID cannot change its originally bound scope.
        self.assertEqual(self.execution["runCheckpoints"]["review"]["requested"], self.requested)
        self.command("a")
        self.resume()
        prompt = checkpoint.resume_prompt(self.execution, "review", self.basis, self.requested)
        self.assertIn("不等于检查通过", prompt)
        self.assertIn('"remaining"', prompt)
        self.assertIn("run-1", prompt)

    def test_resume_prompt_is_bounded_and_does_not_drop_failure_silently(self):
        import json
        for index in range(28):
            self.command(str(index), command=f"python check_{index}.py",
                         code=1 if index == 0 else 0, output="evidence " * 600)
        self.resume()
        prompt = checkpoint.resume_prompt(self.execution, "review", self.basis, self.requested)
        payload = json.loads(prompt[prompt.index('{'):prompt.rindex('}') + 1])
        self.assertEqual(len(payload["commands"]), 24)
        self.assertEqual(payload["commands"][0]["exitCode"], 1)
        self.assertEqual(payload["omittedCommandCount"], 4)
        self.assertTrue(all(len(row["outputExcerpt"]) <= 1200 for row in payload["commands"]))
        self.assertEqual(len(self.execution["runCheckpoints"]["review"]["commands"]), 28)


if __name__ == "__main__":
    unittest.main()
