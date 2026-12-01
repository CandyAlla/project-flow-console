"""Regression coverage for the C210 observer's historical identity and scanner inputs."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import baseline_c210_compound_checks as baseline


class C210ObservationFreshnessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".gitignore").write_text("Doc/\n")
        self.logs = self.root / "Doc" / "logs"
        self.logs.mkdir(parents=True)
        self.entry = self.logs.parent / "log.md"
        self.entry.write_text("fixed log entry")
        self.log = self.logs / "existing.md"
        self.log.write_text("existing log")
        self.archive = self.logs.parent / "log-archive-before-2026.md"
        self.archive.write_text("archive")

    def observation(self):
        return {
            "log_inputs_revision": baseline._log_inputs_revision(self.root),
            "files": {str(self.entry): [baseline._sha(self.entry.read_bytes()), self.entry.stat().st_mode]},
            "refs": {}, "source_exclusions": [],
            "source_revision": {"source_revision": baseline._fresh_source(self.root, [])},
        }

    def test_ignored_additions_edits_and_removals_expire_saved_evidence(self):
        for label, path in (("new nested log", self.logs / "sub" / "added.md"),
                            ("new archive", self.archive.with_name("log-archive-before-next.md")),
                            ("edited log", self.log), ("edited archive", self.archive),
                            ("edited entry", self.entry)):
            with self.subTest(label=label):
                before = self.observation()
                self.assertTrue(baseline._inputs_match(before, self.root))
                path.parent.mkdir(exist_ok=True)
                original = path.read_bytes() if path.exists() else None
                path.write_text("new scanner input")
                self.assertEqual(baseline._fresh_source(self.root, []), before["source_revision"]["source_revision"])
                self.assertFalse(baseline._inputs_match(before, self.root))
                added = self.observation()
                path.unlink()
                self.assertFalse(baseline._inputs_match(added, self.root))
                if original is not None:
                    path.write_bytes(original)

    def test_old_observations_and_linked_scanner_inputs_are_ineligible(self):
        before = self.observation()
        legacy = {key: value for key, value in before.items() if key != "log_inputs_revision"}
        self.assertFalse(baseline._inputs_match(legacy, self.root))
        (self.logs / "linked.md").symlink_to(self.entry)
        self.assertFalse(baseline._inputs_match(before, self.root))

    def test_new_error_during_initial_classification_cannot_receive_older_scan(self):
        check = {"check_id": baseline.CHECK_ID, "scope": baseline.SCOPE, "command": baseline.SCAN + "\n" + baseline.COMPANION,
                 "status": "failed", "evidence": "original failed row"}
        result = {"verification": [check]}
        task = {"id": baseline.TASK_ID, "worktree": {"path": str(self.root)}, "execution": {"result": result}}
        basis = {"worktree": str(self.root), "head": baseline.START, "code_digest": "same", "plan_digest": "same"}

        def compare_companion(*_):
            # Log scan already returned. A scanner-visible input changes while
            # the controller is checking the independent companion evidence.
            (self.logs / "new-failure.md").write_text("missing required metadata")
            return self.observation()

        with ExitStack() as overrides:
            overrides.enter_context(patch.object(baseline, "REVIEWED_ROW_SHA256", baseline.logs._signature(check)))
            overrides.enter_context(patch.object(baseline, "scope_requires_compound", return_value=False))
            overrides.enter_context(patch.object(baseline, "_git", return_value=subprocess.CompletedProcess([], 0, baseline.START.encode())))
            overrides.enter_context(patch.object(baseline, "_task_signature", return_value="original"))
            overrides.enter_context(patch.object(baseline, "_business_receipts", return_value={"rows": []}))
            overrides.enter_context(patch.object(baseline.logs, "classify", return_value={"affected_paths": ["other.md"]}))
            companion = overrides.enter_context(patch.object(baseline, "_observer", side_effect=compare_companion))
            self.assertIsNone(baseline.classify(task, result, basis, evidence_context=lambda task, root, context: {}))
            companion.assert_called_once()

    def test_same_command_from_a_different_run_is_not_the_historical_row(self):
        original = {"check_id": baseline.CHECK_ID, "scope": baseline.SCOPE, "status": "failed",
                    "command": baseline.SCAN + "\n" + baseline.COMPANION, "evidence": "ledger evidence",
                    "verification_context": {"run_id": "original-run"}}
        with patch.object(baseline, "REVIEWED_ROW_SHA256", baseline.logs._signature(original)):
            self.assertTrue(baseline._candidate(original))
            for update in ({"verification_context": {"run_id": "later-run"}}, {"evidence": "new failure"}):
                candidate = {**original, **update}
                with self.subTest(update=update), patch.object(baseline, "scope_requires_compound") as scope:
                    self.assertFalse(baseline._candidate(candidate))
                    self.assertIsNone(baseline.classify({"id": baseline.TASK_ID}, {"verification": [candidate]}, {},
                                                        evidence_context=lambda task, root, context: {}))
                    scope.assert_not_called()


if __name__ == "__main__":
    unittest.main()
