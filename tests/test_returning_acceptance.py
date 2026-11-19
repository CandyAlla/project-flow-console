import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock


SPEC = importlib.util.spec_from_file_location("returning_acceptance", Path(__file__).resolve().parents[1] / "scripts/returning_acceptance.py")
ra = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ra)


def make_tar(path, extra=None):
    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as archive:
        for directory in ("files", "files/mmkv"):
            member = tarfile.TarInfo(directory)
            member.type = tarfile.DIRTYPE
            member.mode = 0o700
            archive.addfile(member)
        for name, payload in (("files/mmkv/mmkv.default", b"original-puzzle-and-moves"),
                              ("files/mmkv/mmkv.default.crc", b"crc")):
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
        if extra:
            extra(archive)


def make_backup(directory, identity):
    directory.mkdir()
    path = directory / "internal.tar"
    make_tar(path)
    value = {"schemaVersion": 1, "tool": "returning-acceptance", "backupId": "backup_test",
             "complete": True, "identity": identity, "scopes": [
                 {"scope": "internal", "managedRoots": ["files", "shared_prefs"], "roots": ["files"],
                  "archive": "internal.tar", "sha256": ra.digest(path), "members": ra.validate_archive(path, ["files"])},
                 {"scope": "external", "managedRoots": ["files"], "roots": []}]}
    ra.write_json(directory / "manifest.json", value)
    return value


def state_pair():
    config = {"MaxRank": 5, "Rank": 5, "SelectionRank": 5, "SelectionSource": "main", "Size": 4,
              "Tier": "N", "SelectionTier": "N", "RegionMap": list(range(16)), "Solution": [0, 1, 2, 3]}
    original = {"SelectionId": "original", "SchemeId": "Legacy", "Level": 12, "Size": 4,
                "Transform": 1, "Board": [1, 2] + [0] * 14, "CacheLevelHasPlayerOperation": True,
                "LevelConfig": config, "TrueLevelId": 823, "EntryBankId": "original-bank"}
    clean = copy.deepcopy(original)
    clean.update(Board=[1] + [0] * 15, CacheLevelHasPlayerOperation=False)
    before = {"package": ra.PACKAGE, "backupId": "backup_test", "developmentBuild": True,
              "currentLevel": 12, "currentStrategy": 5, "enterCount": 2, "failCount": 1,
              "inventory": {"hintCount": 2, "locateCount": 3, "initialItemsReviveCount": 0},
              "raw": {"activeSnapshotJson": json.dumps(original), "linearStateJson": "",
                      "selectionCommitJson": "", "normalRankV5Json": "", "initialItemsV4Json": ""}}
    after = copy.deepcopy(before)
    after["enterCount"] = 3
    after["raw"]["activeSnapshotJson"] = json.dumps(clean)
    after["raw"]["resetIntentJson"] = json.dumps({"Generation": 8, "Group": 2, "AbsenceMs": 86400000,
        "SelectionId": "original", "TargetSelectionId": "original", "Delivered": True,
        "TargetEnterCount": 3, "CleanSnapshotJson": json.dumps(clean)})
    after["armed"] = {"id": "arm_test", "backupId": "backup_test", "group": 2, "absenceMs": 86400000,
                      "expectedSelectionId": "original", "clockConsumed": True,
                      "returnGeneration": 8, "observedAbsenceMs": 86400000}
    after["controller"] = {"present": True, "isPlaying": True, "isMainline": True,
                           "selectionId": "original", "board": clean["Board"],
                           "openingPrefilledOtters": [{"row": 0, "column": 0}]}
    context = {"device": "R58Y6152TMJ", "package": ra.PACKAGE, "backupId": "backup_test", "armId": "arm_test",
               "group": 2, "absenceMs": 86400000, "expectedSelectionId": "original",
               "capture": {"complete": True, "capture": {"serial": "R58Y6152TMJ", "appId": ra.PACKAGE},
                           "boundary": {"caseId": "b_exact"}}}
    return before, after, context


class ArchiveTests(unittest.TestCase):
    def test_real_file_bytes_and_crc_are_hashed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "backup"
            value = make_backup(root, {"device": "phone"})
            self.assertEqual(value, ra.load_backup(root, {"device": "phone"}))
            files = value["scopes"][0]["members"]
            self.assertTrue(all("sha256" in row for row in files if row["type"] == "file"))

    def test_archive_rejects_traversal_absolute_links_devices_duplicate_and_missing_root(self):
        cases = [("../escape", tarfile.REGTYPE), ("/files/absolute", tarfile.REGTYPE),
                 ("files/../escape", tarfile.REGTYPE), ("files/link", tarfile.SYMTYPE),
                 ("files/hardlink", tarfile.LNKTYPE), ("files/device", tarfile.CHRTYPE),
                 ("files/mmkv/mmkv.default", tarfile.REGTYPE), ("shared_prefs/no", tarfile.REGTYPE)]
        with tempfile.TemporaryDirectory() as temp:
            for name, kind in cases:
                with self.subTest(name=name):
                    path = Path(temp) / "bad.tar"
                    def extra(archive):
                        member = tarfile.TarInfo(name)
                        member.type = kind
                        member.linkname = "../../outside"
                        archive.addfile(member)
                    make_tar(path, extra)
                    with self.assertRaises(ra.AcceptanceError):
                        ra.validate_archive(path, ["files"])
            path = Path(temp) / "no-root.tar"
            with tarfile.open(path, "w") as archive:
                archive.addfile(tarfile.TarInfo("files/data"))
            with self.assertRaises(ra.AcceptanceError):
                ra.validate_archive(path, ["files"])

    def test_truncated_archive_cannot_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "truncated.tar"
            make_tar(path)
            path.write_bytes(path.read_bytes()[:-511])
            with self.assertRaises(ra.AcceptanceError):
                ra.validate_archive(path, ["files"])

    def test_identity_mismatch_rejects_before_preserve_or_force_stop(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "backup"
            make_backup(root, {"device": "original-phone"})
            phone = mock.Mock()
            phone.require_probe.return_value = {"device": "different-phone"}
            with mock.patch.object(ra, "create_backup") as preserve:
                with self.assertRaises(ra.AcceptanceError):
                    ra.restore_backup(phone, root, Path(temp) / "preserve")
                preserve.assert_not_called()
                phone.stop.assert_not_called()
                phone.app.assert_not_called()

    def test_tampered_archive_and_missing_mmkv_cannot_enable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "backup"
            manifest = make_backup(root, {"device": "phone"})
            path = root / "internal.tar"
            data = path.read_bytes().replace(b"original-puzzle-and-moves", b"modified-puzzle-and-move")
            path.write_bytes(data)
            phone = mock.Mock()
            phone.require_probe.return_value = {"device": "phone"}
            with self.assertRaises(ra.AcceptanceError):
                ra.enable(phone, root)
            phone.protocol_write.assert_not_called()
            manifest["scopes"][0]["members"] = []
            with self.assertRaises(ra.AcceptanceError):
                ra.validate_mmkv(manifest)

    def test_manifest_write_is_private_and_never_follows_predictable_temp_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            other = root / "untouched"
            other.write_text("original")
            (root / "manifest.json.tmp").symlink_to(other)
            ra.write_json(root / "manifest.json", {"fixtureToken": "secret"})
            self.assertEqual(other.read_text(), "original")
            self.assertEqual((root / "manifest.json").stat().st_mode & 0o777, 0o600)


class LocalPhone:
    """Run only whitelisted filesystem operations inside a temporary sandbox."""
    package = ra.PACKAGE
    def __init__(self, root):
        self.internal, self.external = root / "internal", root / "external"
        self.internal.mkdir()
        self.external.mkdir()
        self.identity = {"device": "local-fake"}
        self.calls = []
        self.fail_install_once = False

    def require_probe(self):
        return self.identity

    def stop(self):
        self.calls.append(("force-stop",))

    def path(self, value):
        base = ra.SCOPES["external"][0]
        if value == base or value.startswith(base + "/"):
            return str(self.external) + value[len(base):]
        return value

    def app(self, *args, **kwargs):
        self.calls.append(args)
        assert args[0] in {"test", "mkdir", "mv"}
        if self.fail_install_once and args[0] == "mv" and "_stage/files" in args[1]:
            self.fail_install_once = False
            raise ra.AcceptanceError("injected rename failure")
        result = subprocess.run([self.path(arg) for arg in args], cwd=self.internal,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if kwargs.get("check", True) and result.returncode:
            raise ra.AcceptanceError("local fake filesystem failure")
        return result

    def call(self, args, **kwargs):
        command = shlex.split(args[1])
        assert command[:3] == ["run-as", ra.PACKAGE, "tar"]
        tar_args = [self.path(arg) for arg in command[2:]]
        if "-cf" in command:
            tar_args.insert(1, "--format=ustar")  # Model Android's plain tar, without macOS xattrs/PAX.
        return subprocess.run(tar_args, cwd=self.internal, env={**os.environ, "COPYFILE_DISABLE": "1"},
                              stdin=kwargs.get("stdin"), stdout=kwargs.get("stdout", subprocess.PIPE),
                              stderr=subprocess.PIPE, check=True)


class RestoreExecutionTests(unittest.TestCase):
    def prepare(self, temp):
        root = Path(temp)
        phone = LocalPhone(root)
        original = root / "original"
        make_backup(original, phone.identity)
        store = phone.internal / "files/mmkv"
        store.mkdir(parents=True)
        (store / "mmkv.default").write_bytes(b"current-game")
        (store / "mmkv.default.crc").write_bytes(b"current-crc")
        (phone.internal / "files/new-test-state").write_text("must not survive original restore")
        (phone.internal / "shared_prefs").mkdir()
        (phone.internal / "shared_prefs/new.xml").write_text("created after original backup")
        (phone.external / "files").mkdir()
        (phone.external / "files/trial").write_text("later external state")
        return phone, original, root / "preserved"

    def test_restore_replaces_directories_preserves_current_and_does_not_merge(self):
        with tempfile.TemporaryDirectory() as temp:
            phone, original, preserved = self.prepare(temp)
            result = ra.restore_backup(phone, original, preserved)
            self.assertTrue(result["complete"])
            self.assertEqual((phone.internal / "files/mmkv/mmkv.default").read_bytes(), b"original-puzzle-and-moves")
            self.assertFalse((phone.internal / "files/new-test-state").exists())
            self.assertFalse((phone.internal / "shared_prefs").exists())
            self.assertFalse((phone.external / "files").exists())
            current = ra.load_backup(preserved, phone.identity)
            self.assertIn("files/new-test-state", [row["path"] for row in current["scopes"][0]["members"]])
            self.assertTrue(list(phone.internal.glob(".*_previous/files/new-test-state")))
            self.assertTrue(list(phone.external.glob(".*_previous/files/trial")))
            self.assertEqual((original / "internal.tar").exists(), True)
            self.assertFalse(any(call[0] in {"rm", "am", "launch"} for call in phone.calls))

    def test_extracted_hash_failure_happens_before_first_directory_move(self):
        with tempfile.TemporaryDirectory() as temp:
            phone, original, preserved = self.prepare(temp)
            with mock.patch.object(ra, "verify_device_tree", side_effect=ra.AcceptanceError("extraction hash mismatch")):
                with self.assertRaisesRegex(ra.AcceptanceError, "hash mismatch"):
                    ra.restore_backup(phone, original, preserved)
            self.assertFalse(any(call[0] == "mv" for call in phone.calls))
            self.assertEqual((phone.internal / "files/mmkv/mmkv.default").read_bytes(), b"current-game")
            self.assertTrue(ra.load_backup(preserved, phone.identity)["complete"])

    def test_failed_install_rolls_back_current_scope_and_keeps_both_host_backups(self):
        with tempfile.TemporaryDirectory() as temp:
            phone, original, preserved = self.prepare(temp)
            phone.fail_install_once = True
            with self.assertRaisesRegex(ra.AcceptanceError, "remains stopped"):
                ra.restore_backup(phone, original, preserved)
            self.assertEqual((phone.internal / "files/mmkv/mmkv.default").read_bytes(), b"current-game")
            self.assertTrue((phone.internal / "shared_prefs/new.xml").exists())
            self.assertTrue(ra.load_backup(preserved, phone.identity)["complete"])
            self.assertTrue(ra.load_backup(original, phone.identity)["complete"])


class DeviceBoundaryTests(unittest.TestCase):
    def test_release_apk_probe_has_specific_error_and_no_mutations(self):
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            joined = " ".join(command)
            if "get-state" in joined:
                return subprocess.CompletedProcess(command, 0, b"device\n", b"")
            if "run-as" in joined:
                return subprocess.CompletedProcess(command, 1, b"", b"run-as: package not debuggable")
            return subprocess.CompletedProcess(command, 0, b"samsung\n", b"")
        with mock.patch.object(ra.subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(ra.AcceptanceError, "Debug-Dev"):
                ra.Android("R58Y6152TMJ").probe()
        joined = "\n".join(" ".join(command) for command in commands)
        for forbidden in ("force-stop", "keyevent", "mkdir", "rm ", "am start", "cat >"):
            self.assertNotIn(forbidden, joined)

    def test_emulator_rejected_before_run_as(self):
        phone = ra.Android("emulator-5554")
        with mock.patch.object(phone, "call", return_value=subprocess.CompletedProcess([], 0, b"device\n", b"")), \
                mock.patch.object(phone, "shell", return_value=subprocess.CompletedProcess([], 0, b"1\n", b"")), \
                mock.patch.object(phone, "app") as app:
            with self.assertRaisesRegex(ra.AcceptanceError, "physical"):
                phone.probe()
            app.assert_not_called()

    def test_checkpoint_requires_dead_exact_pid_not_only_marker(self):
        phone = mock.Mock()
        phone.protocol_read.return_value = {"schemaVersion": 1, "id": "arm_test", "backupId": "backup_test",
            "controlledTime": True, "mmkvSync": True, "state": {}, "processId": 4321, "checkpointRequest": True}
        phone.pids.return_value = {4321}
        with self.assertRaisesRegex(ra.AcceptanceError, "still alive"):
            ra.checkpoint(phone, {"backupId": "backup_test"}, "arm_test")
        phone.stop.assert_not_called()
        phone.pids.return_value = set()
        self.assertTrue(ra.checkpoint(phone, {"backupId": "backup_test"}, "arm_test")["oldProcessExited"])
        with self.assertRaises(ra.AcceptanceError):
            ra.checkpoint(phone, {"backupId": "backup_other"}, "arm_test")

    def test_adb_disconnect_is_not_proof_of_process_exit(self):
        phone = ra.Android("R58Y6152TMJ")
        with mock.patch.object(phone, "shell", return_value=subprocess.CompletedProcess([], 1, b"", b"device offline")):
            with self.assertRaisesRegex(ra.AcceptanceError, "not proven"):
                phone.pids()
        with mock.patch.object(phone, "shell", return_value=subprocess.CompletedProcess([], 1, b"", b"")):
            self.assertEqual(phone.pids(), set())

    def test_no_hook_response_is_incomplete_and_does_not_trigger_home_or_kill(self):
        phone = mock.Mock()
        phone.protocol_read.return_value = None
        manifest = {"backupId": "backup_test", "fixtureToken": "a" * 32}
        with self.assertRaisesRegex(ra.AcceptanceError, "Debug-Dev hook"):
            ra.request(phone, manifest, "inspect", timeout=0.001)
        payload = phone.protocol_write.call_args.args[1]
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["token"], "a" * 32)
        phone.shell.assert_not_called()
        phone.stop.assert_not_called()


class VerdictTests(unittest.TestCase):
    def test_no_context_no_clock_or_wrong_device_logs_cannot_pass(self):
        before, after, context = state_pair()
        self.assertEqual(ra.verify_states(before, after, "b_reset")["status"], "incomplete")
        after["armed"]["clockConsumed"] = False
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "incomplete")
        after["armed"]["clockConsumed"] = True
        context["capture"]["capture"]["serial"] = "other-phone"
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "incomplete")

    def test_b_reset_keeps_puzzle_and_prefill_but_removes_player_marks(self):
        before, after, context = state_pair()
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "passed")
        changed = json.loads(after["raw"]["activeSnapshotJson"])
        changed["Board"][1] = 2
        after["raw"]["activeSnapshotJson"] = json.dumps(changed)
        after["controller"]["board"] = changed["Board"]
        result = ra.verify_states(before, after, "b_reset", context=context)
        self.assertEqual(result["status"], "failed")
        self.assertIn("player marks remain or prefills differ", result["failures"])

    def test_false_operation_flag_and_changed_original_cannot_pass(self):
        before, after, context = state_pair()
        changed = json.loads(before["raw"]["activeSnapshotJson"])
        changed["CacheLevelHasPlayerOperation"] = False
        before["raw"]["activeSnapshotJson"] = json.dumps(changed)
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "failed")
        before, after, context = state_pair()
        changed = json.loads(after["raw"]["activeSnapshotJson"])
        changed["LevelConfig"]["Solution"] = [3, 2, 1, 0]
        after["raw"]["activeSnapshotJson"] = json.dumps(changed)
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "failed")

    def test_exact_threshold_requires_actual_elapsed_equal_to_request(self):
        before, after, context = state_pair()
        after["armed"]["observedAbsenceMs"] += 1
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "incomplete")
        after["armed"]["observedAbsenceMs"] -= 1
        intent = json.loads(after["raw"]["resetIntentJson"])
        intent["AbsenceMs"] += 1
        after["raw"]["resetIntentJson"] = json.dumps(intent)
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "failed")

    def test_preserved_requires_consumed_below_threshold_trial(self):
        before, after, context = state_pair()
        after["raw"]["activeSnapshotJson"] = before["raw"]["activeSnapshotJson"]
        after["controller"]["board"] = json.loads(before["raw"]["activeSnapshotJson"])["Board"]
        for obj in (context, after["armed"]):
            obj["absenceMs"] = 86399999
        after["armed"]["observedAbsenceMs"] = 86399999
        after["enterCount"] = before["enterCount"]
        after["raw"]["resetIntentJson"] = ""
        after["raw"]["absenceJson"] = json.dumps({"PendingGeneration": 0})
        self.assertEqual(ra.verify_states(before, after, "preserved", context=context)["status"], "passed")
        after["armed"]["clockConsumed"] = False
        self.assertEqual(ra.verify_states(before, after, "preserved", context=context)["status"], "incomplete")

    def test_recovery_rejects_duplicate_enter_count(self):
        _, delivered, context = state_pair()
        second = copy.deepcopy(delivered)
        context["checkpoint"] = {"id": "arm_test", "backupId": "backup_test", "checkpointRequest": True,
                                 "mmkvSync": True, "oldProcessExited": True, "processId": 4321, "state": copy.deepcopy(delivered)}
        context["recoveryProcesses"] = {"armId": "arm_test", "backupId": "backup_test", "firstExited": True,
                                       "interruptedPid": 4321, "firstPid": 4322, "secondPid": 4323}
        self.assertEqual(ra.verify_states(delivered, second, "recovered", context=context)["status"], "passed")
        second["enterCount"] += 1
        self.assertEqual(ra.verify_states(delivered, second, "recovered", context=context)["status"], "failed")
        second["enterCount"] -= 1
        context["recoveryProcesses"]["secondPid"] = 4322
        self.assertEqual(ra.verify_states(delivered, second, "recovered", context=context)["status"], "incomplete")

    def test_identical_inspections_without_actual_interruption_are_incomplete(self):
        _, delivered, context = state_pair()
        self.assertEqual(ra.verify_states(delivered, copy.deepcopy(delivered), "recovered", context=context)["status"], "incomplete")

    def test_b_linear_sidecar_uses_real_scheme_case_and_requires_full_original(self):
        before, after, context = state_pair()
        for state in (before, after):
            snapshot = json.loads(state["raw"]["activeSnapshotJson"])
            snapshot["SchemeId"] = "Linear"
            snapshot["LevelConfig"] = None
            state["raw"]["activeSnapshotJson"] = json.dumps(snapshot)
            state["raw"]["linearConfigJson"] = json.dumps({"SelectionId": "original", "Entry": {"id": 823, "r": 5, "size": 4,
                "regionMap": [[0] * 4 for _ in range(4)], "solution": [0, 1, 2, 3]},
                "Transform": 1, "EntryBankId": "original-bank", "TrueLevelId": 823})
        modified = json.loads(after["raw"]["linearConfigJson"])
        modified["Entry"]["id"] = 999
        after["raw"]["linearConfigJson"] = json.dumps(modified)
        self.assertEqual(ra.verify_states(before, after, "b_reset", context=context)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
