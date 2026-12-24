from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import candidate_snapshot as snapshots
import task_rules


class CandidateSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.task = self.parent / "task"
        self.store = self.task / snapshots.STORE
        self.root = self.parent / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "nobody@example.invalid")
        self.git("config", "user.name", "Test")
        self.git("config", "core.hooksPath", "/dev/null")
        (self.root / ".gitignore").write_text("*.ignored\n")
        for name in ("stay", "edit", "remove", "move"):
            (self.root / name).write_text("original " + name)
        self.git("add", ".")
        self.git("commit", "-qm", "test baseline")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True,
                              check=True).stdout.strip().decode()

    @staticmethod
    def approved(paths):
        task = {}
        task_rules.update_from_discussion(task, {"rule_contract": {
            "rules": [{"id": "R1", "statement": "preserve inputs", "applies_to": ["tests"],
                       "excludes": [], "expected_behavior": "preserved", "source": "test"}],
            "checks": [{"check_id": "check", "rule_ids": ["R1"], "scope": "test input",
                        "phase": "implementation", "required": True, "pass_criteria": "preserved",
                        "input_dependencies": {"complete": True, "paths": paths}}]}}, "now")
        task["plan"] = {"ruleContractDigest": task_rules.current_digest(task)}
        task_rules.confirm(task, "approved")
        return task

    def capture(self, **kwargs):
        result = snapshots.capture(self.task, self.root, run_id="run-1", **kwargs)
        self.assertEqual(result["status"], "captured", result)
        return result

    def test_restore_pinned_base_and_exact_candidate_after_checkout_moves(self):
        self.git("mv", "move", "挪 到这里")
        (self.root / "edit").write_text("staged")
        self.git("add", "edit")
        (self.root / "edit").write_text("working")
        (self.root / "remove").unlink()
        (self.root / "runner").write_bytes(b"\x00binary\xff\n")
        (self.root / "runner").chmod(0o755)
        before = self.git("status", "--porcelain")
        snapshot = self.capture(stage="execution")
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual(self.git("show", ":edit"), "staged")
        self.assertEqual(snapshot["base"], self.git("rev-parse", "HEAD"))
        (self.root / "stay").write_text("new base")
        (self.root / "edit").write_text("later change")
        self.git("add", "-A")
        self.git("commit", "-qm", "moved")
        args = (self.task, self.root, snapshot["snapshot_id"])
        self.assertEqual(snapshots.verify(*args)["status"], "verified")
        target = self.parent / "copy"
        target.mkdir()
        self.assertEqual(snapshots.restore(*args, target)["status"], "restored")
        self.assertEqual({p.name: p.read_bytes() for p in target.iterdir()}, {
            ".gitignore": b"*.ignored\n", "stay": b"original stay", "edit": b"working",
            "挪 到这里": b"original move", "runner": b"\x00binary\xff\n"})
        self.assertTrue((target / "runner").stat().st_mode & 0o100)
        self.assertEqual(snapshots.read_file(*args, "stay"), b"original stay")
        self.assertEqual(snapshots.read_file(*args, "edit"), b"working")
        with self.assertRaises(ValueError):
            snapshots.read_file(*args, "remove")
        selected = self.parent / "subset"
        self.assertEqual(snapshots.restore(*args, selected, paths=["edit", "stay"])["file_count"], 2)

    def test_private_deduplicated_objects_with_traceable_run_stage_receipts(self):
        (self.root / "edit").write_text("same")
        (self.root / "new").write_text("same")
        first = self.capture(stage="execution:start")
        second = self.capture(stage="execution:end")
        self.assertEqual(first["content_id"], second["content_id"])
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertEqual(len(list((self.store / "objects").iterdir())), 1)
        receipts = [json.loads(p.read_bytes()) for p in (self.store / "runs").glob("*/*.json")]
        self.assertEqual({r["snapshot_id"] for r in receipts}, {first["snapshot_id"], second["snapshot_id"]})
        for r in receipts:
            manifest = json.loads((self.store / "manifests" / (r["snapshot_id"] + ".json")).read_bytes())
            self.assertEqual((manifest["run_id"], manifest["stage"]), ("run-1", r["stage"]))
        for path in (self.store, *self.store.rglob("*")):
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_partial_diagnostics_preserve_absent_inputs_without_falling_back_to_current_tree(self):
        (self.root / "remove").unlink()
        snap = self.capture()
        (self.root / "remove").write_text("newer")
        (self.root / "new").write_text("later")
        args = (self.task, self.root, snap["snapshot_id"], self.parent / "selected")
        paths = ["new", "remove", "stay"]
        self.assertEqual(snapshots.restore(*args, paths=paths)["status"], "unknown")
        self.assertFalse(args[-1].exists())
        partial = snapshots.restore(*args, paths=paths, allow_missing=True)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(set(partial["missing"]), {"new", "remove"})
        self.assertEqual([f.name for f in args[-1].iterdir()], ["stay"])

    def test_only_approved_ignored_dependencies_and_empty_directories(self):
        folder = self.root / "deps"
        (folder / "empty").mkdir(parents=True)
        (folder / "script.ignored").write_text("expected")
        (self.root / "local.ignored").write_text("not approved")
        task = self.approved(["deps"])
        first = self.capture(task=task)
        (folder / "script.ignored").write_text("different")
        second = self.capture(task=task)
        self.assertNotEqual(first["content_id"], second["content_id"])
        target = self.parent / "copy"
        result = snapshots.restore(self.task, self.root, first["snapshot_id"], target)
        self.assertEqual(result["status"], "restored", result)
        self.assertEqual((target / "deps/script.ignored").read_text(), "expected")
        self.assertTrue((target / "deps/empty").is_dir())
        self.assertFalse((target / "local.ignored").exists())
        self.assertEqual(snapshots.capture(self.task, self.root, task=self.approved(["missing"]))["status"],
                         "unknown")
        task["plan"]["ruleContractDigest"] = "changed"
        self.assertEqual(snapshots.capture(self.task, self.root, task=task)["status"], "unknown")

    def test_unchanged_declared_files_use_git_objects_and_remain_readable(self):
        snapshot = self.capture(task=self.approved(["stay", "edit"]))
        self.assertEqual(snapshot["pinned_count"], 2)
        self.assertEqual(list((self.store / "objects").iterdir()), [])
        (self.root / "stay").write_text("changed during later work")
        args = (self.task, self.root, snapshot["snapshot_id"])
        self.assertEqual(snapshots.verify(*args)["status"], "verified")
        self.assertEqual(snapshots.read_file(*args, "stay"), b"original stay")

    def test_ignored_child_appearing_after_dependency_scan_invalidates_capture(self):
        folder = self.root / "inputs"
        folder.mkdir()
        manifest = snapshots.check_dependencies.manifest

        def add_ignored(root, paths):
            result = manifest(root, paths)
            (folder / "late.ignored").write_text("new input")
            return result

        with mock.patch.object(snapshots.check_dependencies, "manifest", side_effect=add_ignored):
            result = snapshots.capture(self.task, self.root, task=self.approved(["inputs"]))
        self.assertEqual(result["reason"], "candidate_changed")

    def test_unrelated_symlink_is_pinned_but_never_followed_or_materialized(self):
        link = self.root / "link"
        link.symlink_to("../outside")
        self.git("add", "link")
        self.git("commit", "-qm", "test symlink")
        result = self.capture()
        self.assertEqual(result["pointer_count"], 1)
        args = (self.task, self.root, result["snapshot_id"])
        self.assertEqual(snapshots.read_file(*args, "stay"), b"original stay")
        self.assertEqual(snapshots.restore(*args, self.parent / "all")["status"], "unknown")
        self.assertEqual(snapshots.capture(self.task, self.root, task=self.approved(["link"]))["reason"],
                         "unsupported_dependency_pointer")
        link.unlink()
        link.symlink_to("stay")
        self.assertEqual(snapshots.capture(self.task, self.root)["reason"], "dirty_pointer")
        self.git("add", "link")
        self.assertEqual(snapshots.capture(self.task, self.root)["reason"], "dirty_pointer")

    def test_dirty_submodule_is_unknown_even_when_only_untracked_files_changed(self):
        nested = self.root / "module"
        nested.mkdir()
        self.git("-C", "module", "init", "-q")
        self.git("-C", "module", "config", "core.hooksPath", "/dev/null")
        (nested / "src").write_text("baseline")
        self.git("-C", "module", "add", "src")
        self.git("-C", "module", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "test module")
        self.git("add", "module")
        self.git("commit", "-qm", "test gitlink")
        self.assertEqual(self.capture()["pointer_count"], 1)
        self.assertEqual(snapshots.capture(self.task, self.root, task=self.approved(["module/src"]))["reason"],
                         "unsupported_dependency_pointer")
        (nested / "untracked").write_text("change")
        self.assertEqual(snapshots.capture(self.task, self.root)["reason"], "dirty_pointer")

    def test_workspace_drift_and_partial_reads_never_publish_a_snapshot(self):
        source = self.root / "edit"
        source.write_text("first")
        read = snapshots._read

        def edit_after_read(directory, relative):
            data = read(directory, relative)
            if directory == self.root and relative == "edit":
                source.write_text("second")
            return data

        with mock.patch.object(snapshots, "_read", side_effect=edit_after_read):
            result = snapshots.capture(self.task, self.root)
        self.assertEqual(result["reason"], "candidate_changed")
        with mock.patch.object(snapshots, "MAX_BYTES", 3):
            self.assertEqual(snapshots.capture(self.task, self.root)["status"], "unknown")
        self.git("update-index", "--assume-unchanged", "edit")
        self.assertEqual(snapshots.capture(self.task, self.root)["status"], "unknown")
        self.assertFalse((self.store / "manifests").exists())

    def test_tampering_and_conflicting_storage_do_not_fall_back_to_live_files(self):
        (self.root / "edit").write_text("changed")
        snapshot = self.capture()
        args = (self.task, self.root, snapshot["snapshot_id"])
        obj = self.store / "objects" / hashlib.sha256(b"changed").hexdigest()
        obj.write_text("substituted")
        target = self.parent / "target"
        self.assertEqual(snapshots.verify(*args)["status"], "unknown")
        self.assertEqual(snapshots.restore(*args, target)["status"], "unknown")
        self.assertFalse(target.exists())
        self.assertEqual(snapshots.capture(self.task, self.root)["status"], "unknown")
        self.assertEqual(obj.read_text(), "substituted")
        manifest = self.store / "manifests" / (snapshot["snapshot_id"] + ".json")
        manifest.write_text("{}")
        self.assertEqual(snapshots.verify(*args)["reason"], "corrupt_manifest")

    def test_no_secret_material_or_symlink_escape(self):
        for name, text in ((".env.local", "example-only"), ("upload.keystore", "example-only"),
                           ("settings.json", '{"api_key":"example-only"}'),
                           ("flags.ini", "token=example-only"),
                           ("Demo.cs", 'var token = @"example-only";'),
                           ("helper.py", "access_token = 'example-only'"),
                           ("script.js", 'const other = "Bearer example-only"')):
            path = self.root / name
            path.write_text(text)
            result = snapshots.capture(self.task, self.root)
            self.assertEqual(result["status"], "unknown", result)
            path.unlink()
        external = self.parent / "outside"
        external.write_text("example-only")
        (self.root / "new").symlink_to(external)
        self.assertEqual(snapshots.capture(self.task, self.root)["status"], "unknown")
        for path in self.store.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"example-only", path.read_bytes())
        self.assertEqual(snapshots.capture(self.root / "task", self.root)["status"], "unknown")

    def test_token_expressions_are_not_credentials_but_literals_are_blocked_in_git_too(self):
        (self.root / "Game.cs").write_text("token = ReleaseTicket();\ntoken = incident.Token;\n")
        (self.root / "audit.py").write_text("token = tokens[index]\ntoken = token.upper()\n")
        self.capture()
        (self.root / "config.py").write_text("token = 'example-only'\n")
        self.git("add", ".")
        self.git("commit", "-qm", "test source expressions")
        args = (self.task, self.root, self.capture()["snapshot_id"])
        restored = self.parent / "selected"
        result = snapshots.restore(*args, restored, paths=["Game.cs", "audit.py"])
        self.assertEqual(result["status"], "restored", result)
        for name in ("Game.cs", "audit.py"):
            self.assertEqual((restored / name).read_bytes(), (self.root / name).read_bytes())
        self.assertEqual(snapshots.restore(*args, self.parent / "all")["status"], "unknown")
        with self.assertRaises(ValueError):
            snapshots.read_file(*args, "config.py")

    def test_recovery_never_overwrites_files_or_reads_outside_the_manifest(self):
        args = (self.task, self.root, self.capture()["snapshot_id"])
        target = self.parent / "occupied"
        target.mkdir()
        (target / "keep").write_text("original")
        for destination in (target, self.root / "new", self.task / "new"):
            self.assertEqual(snapshots.restore(*args, destination)["status"], "unknown")
        self.assertEqual((target / "keep").read_text(), "original")
        for name in ("../outside", ".git/config", "/absolute", "not-present"):
            with self.assertRaises(ValueError):
                snapshots.read_file(*args, name)
        self.assertEqual(snapshots.verify(self.task, self.root, "../file")["status"], "unknown")
