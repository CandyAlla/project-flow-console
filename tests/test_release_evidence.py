"""Independent fixtures for the release register. No phones or external sources."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import device_acceptance
import release_evidence as release


class RegisterTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.runtime = self.root / "work"
        env = patch.dict(os.environ, PROJECT_FLOW_RECEIPT_ROOT=str(self.root / "provenance"))
        env.start()
        self.addCleanup(env.stop)
        self.candidate = {"branch": "release/v1", "head": "a" * 40, "commit": "b" * 40, "included": True,
                          "requirementId": "old", "version": "1", "ruleDigest": "rules"}
        self.task = {"id": "task", "git": {"committed": True, "commitId": "b" * 40},
                     "acceptanceMode": "device_after_commit", "acceptancePlatforms": ["android", "ios"],
                     "execution": {"result": {"manual_cases": [{"title": "重启"}, {"title": "领奖"}]}},
                     "deviceAcceptance": {"runs": []}}
        self.build = dict(source="ci/run", commit="a" * 40, buildId="ci7", appId="org.example",
                          version="1", buildNumber="7", artifactSha256="d" * 64, at="2026-01-01T01:00:00Z")
        self.install = dict(source="installation/8", runId="trial", artifactSha256="d" * 64, at="2026-01-01T01:01:00Z")
        self.release = dict(source="store/6", at="2026-01-01T08:00:00Z", published="yes", enabled="yes",
                            channel="A", rollout=50)
        self.metrics = dict(arm="test", source="report", at="2026-01-05T08:00:00Z", channel="A", group="A",
                            experiment="AB", metric="次留", denominator="新增", value=18, samples=50,
                            minimum=40, eligibility="全部新用户", exposure="启动", sampling="100%",
                            currency="N/A", unit="%", start="2026-01-02T00:00:00Z", end="2026-01-03T00:00:00Z",
                            timezone="Asia/Shanghai")

    def read(self):
        return release.view(self.runtime, "sample", self.task, self.candidate)

    def add(self, kind, data, platform="android", basis=None):
        return release.record(self.runtime, "sample", self.task, self.candidate, dict(
            basis=basis or self.read()["basis"], kind=kind, data=data, platform=platform))

    def current(self):
        return self.read()["platforms"][0]

    def test_database_copied_to_another_project_fails_closed_for_same_task_id(self):
        original = self.add("build", self.build)
        other = self.runtime / "another"
        other.mkdir()
        target = other / "release-evidence.sqlite3"
        target.write_bytes((self.runtime / "sample" / target.name).read_bytes())
        with self.assertRaisesRegex(ValueError, "历史"):
            release.view(self.runtime, "another", self.task, self.candidate)
        with self.assertRaisesRegex(ValueError, "历史"):
            release.record(self.runtime, "another", self.task, self.candidate,
                           dict(basis=original["basis"], kind="build", data=self.build, platform="android"))

    def observe(self):
        artifact = self.runtime / "sample/tasks/task/device-acceptance/trial"
        artifact.mkdir(parents=True, exist_ok=True)
        png = (b"\x89PNG\r\n\x1a\n" + bytes(4) + b"IHDR" + bytes.fromhex("0000000100000001") +
               bytes(22) + b"IEND" + bytes(4))
        (artifact / "screen.png").write_bytes(png)
        run = dict(id="trial", platform="android", deviceKind="real", status="passed", deviceId="phone-a",
                   appId="org.example", packageVersion="1 (7)", commitId="b" * 40, caseScope="all",
                   startedAt="2026-01-01T01:03:00Z", finishedAt="2026-01-01T01:04:00Z",
                   applicableCaseIndexes=[0, 1], selectedCaseIndexes=[0, 1], buildIdentitySource="device_observed",
                   installedApp=dict(deviceId="phone-a", platform="android", deviceKind="real", appId="org.example",
                                     version="1", build="7", observedAt="2026-01-01T01:02:00Z"),
                   caseDigest=device_acceptance.case_digest(self.task),
                   cases=[dict(index=i, status="passed", evidence=[dict(type="screenshot", path="screen.png")])
                          for i in range(2)])
        self.task["deviceAcceptance"]["runs"].append(run)
        return run

    def attest(self, run):
        directory = self.root / "provenance/sample/android"
        for kind, name, data in [("build", "ci7", self.build), ("install", "trial", self.install)]:
            (directory / kind).mkdir(parents=True, exist_ok=True)
            receipt = dict(schema=1, projectId="sample", platform="android", kind=kind, data=data)
            if kind == "install":
                receipt.update(taskId="task", caseDigest=run["caseDigest"], deviceSha256=sha256(b"phone-a").hexdigest(),
                               build=self.build, startedAt=run["startedAt"], finishedAt=run["finishedAt"])
            (directory / kind / (name + ".json")).write_text(json.dumps(receipt))

    def test_read_old_task_no_files_no_approval_changes(self):
        self.task = {"id": "task", "verification": {"approved": True}}
        before = deepcopy(self.task)
        value = self.read()
        self.assertFalse(self.runtime.exists())
        self.assertEqual(before, self.task)
        self.assertTrue(value["approved"])
        self.assertFalse(value["platforms"][0]["packageTested"])
        self.assertEqual(value["mode"], "manual_before_commit")

    def test_failed_first_write_does_not_corrupt(self):
        for bad in (dict(commit="c" * 40), dict(artifactSha256="short"), dict(verified=True),
                    dict(buildId="../bad"), dict(source="https://a/b?key=xyz"), dict(at="2026-02-03")):
            with self.assertRaises(ValueError):
                self.add("build", {**self.build, **bad})
            self.assertEqual(self.read()["history"], [])
        self.candidate["included"] = False
        with self.assertRaises(ValueError):
            self.add("build", self.build)
        self.candidate["included"] = True
        self.assertEqual(self.add("build", self.build)["history"][0]["kind"], "build")

    def test_duplicate_stale_and_reopen(self):
        old = self.read()["basis"]
        with ThreadPoolExecutor(2) as pool:
            views = list(pool.map(lambda _: self.add("build", self.build, basis=old), range(2)))
        self.assertEqual(views[0]["basis"], views[1]["basis"])
        self.assertEqual(self.add("build", self.build)["basis"], views[0]["basis"])
        self.assertEqual(len(self.read()["history"]), 1)
        with self.assertRaises(ValueError):
            self.add("build", dict(self.build, buildId="ci8"), basis=old)
        with self.assertRaises(ValueError):
            self.add("build", dict(self.build, buildId="old", at="2025-01-01T01:00:00Z"))
        self.assertEqual(self.read()["history"][0]["data"]["buildId"], "ci7")

    def test_unverified_vs_separately_attested_build_and_install(self):
        run = self.observe()
        before = deepcopy(self.task)
        self.add("build", self.build)
        self.add("install", self.install)
        manual = self.current()
        self.assertTrue(manual["device"]["passed"])
        self.assertTrue(manual["identityMatches"])
        self.assertFalse(manual["packageTested"])
        self.attest(run)
        current, other = self.read()["platforms"]
        self.assertTrue(current["packageTested"])
        self.assertFalse(other["packageTested"])
        self.assertFalse(self.read()["approved"])
        self.assertEqual(before, self.task)
        self.assertNotIn("phone-a", json.dumps(self.read()))
        run["installedApp"]["build"] = "wrong"
        self.assertFalse(self.current()["packageTested"])
        run["installedApp"]["build"] = "7"
        (self.runtime / "sample/tasks/task/device-acceptance/trial/screen.png").write_bytes(b"not an image")
        self.assertFalse(self.current()["packageTested"])

    def test_wrong_install_same_version_new_build_and_old_clock(self):
        run = self.observe()
        self.attest(run)
        self.add("build", self.build)
        for mismatch in (dict(artifactSha256="f" * 64), dict(runId="unknown"),
                         dict(at="2026-01-01T03:00:00Z")):
            with self.assertRaises(ValueError):
                self.add("install", dict(self.install, **mismatch))
        self.add("install", self.install)
        self.add("build", {**self.build, "buildId":"new", "artifactSha256":"e"*64})
        self.assertFalse(self.current()["packageTested"])
        self.assertIsNone(self.current()["install"])
        self.assertEqual(self.read()["history"][1]["state"], "关联记录已变更")
        self.candidate["head"] = "e" * 40
        self.assertIsNone(self.current()["build"])
        self.assertEqual(len(self.read()["history"]), 3)

    def test_subset_cannot_clear_unrelated_failure_or_inherit_evidence(self):
        run = self.observe()
        self.attest(run)
        self.add("build", self.build)
        self.add("install", self.install)
        run["status"] = "failed"
        run["cases"][0]["status"] = "failed"
        subset = deepcopy(run)
        subset.update(id="next", status="partial", caseScope="subset", selectedCaseIndexes=[1])
        subset["cases"][0]["status"] = "not_run"
        self.task["deviceAcceptance"]["runs"].append(subset)
        row = self.current()
        self.assertTrue(row["device"]["subset"])
        self.assertIn("重启", row["device"]["failures"])
        self.assertFalse(row["packageTested"])
        subset["deviceKind"] = "emulator"
        self.assertEqual(self.current()["device"]["runId"], "trial")
        self.assertFalse(self.current()["packageTested"])

    def test_old_platform_and_rule_and_cross_project(self):
        self.add("build", self.build)
        self.assertEqual(release.view(self.runtime, "other", self.task, self.candidate)["history"], [])
        self.candidate["ruleDigest"] = "changed"
        self.assertEqual(self.read()["history"][0]["state"], "依据变化")
        self.task["acceptancePlatforms"] = ["android"]
        with self.assertRaises(ValueError):
            self.add("build", self.build, "ios")
        with self.assertRaises(ValueError):
            release.view(self.runtime, "../other", self.task, self.candidate)

    def test_exclusions_and_upgrade_matrix(self):
        self.add("build", self.build)
        self.assertIs(self.current()["scenarioPending"], False)
        self.assertIn("验收人补覆盖升级范围或注明不适用", self.current()["issues"])
        data = dict(oldVersion="0.9", oldBuild="3", sample="save1", scenario="再启动", method="device",
                    expected="关号不变", actual="回到第一关", result="failed", source="capture", at=self.release["at"])
        self.add("upgrade", data)
        self.add("upgrade", {**data, "sample":"save2", "method":"simulation", "result":"passed"})
        self.assertEqual(len(self.current()["active"]), 3)
        self.assertIn("覆盖升级失败，需处理", self.current()["issues"])
        with self.assertRaises(ValueError):
            self.add("applicability", {"area":"upgrade", "reason":"无", "source":"PRD"})
        self.add("applicability", {"area":"backend", "reason":"无事件", "source":"PRD"})
        self.assertFalse(any("补事件记录" in i for i in self.current()["issues"]))
        self.add("upgrade", {**data, "result":"passed", "actual":"关号不变", "at":"2026-01-02T08:00:00Z"})
        self.assertTrue(self.current()["scenarioPending"], "The second sample still has only a simulation")
        self.add("upgrade", {**data, "sample":"save2", "result":"passed", "actual":"关号不变"})
        self.assertFalse(self.current()["scenarioPending"])

    def test_device_failure_survives_other_methods_and_inconclusive_retests_until_real_retest(self):
        self.add("build", self.build)
        for kind, label, identity in (("regression", "交叉回归", {}),
                                      ("upgrade", "覆盖升级", {"oldVersion":"0.9", "oldBuild":"3", "sample":"save1"})):
            with self.subTest(kind=kind):
                failed = dict(identity, scenario="重启", method="device", expected="保留进度",
                              actual="进度丢失", result="failed", source="device-1", at=self.release["at"])
                initial = self.add(kind, failed)["history"][-1]
                for method in ("simulation", "manual"):
                    self.add(kind, {**failed, "method":method, "source":method, "result":"passed",
                                    "actual":"保留进度", "at":"2026-01-02T09:00:00Z"})
                    panel = self.current()
                    self.assertIs(panel["scenarioPending"], True)
                    self.assertIn(label + "失败，需处理", panel["issues"])
                    self.assertIn(initial["id"], [row["id"] for row in panel["active"]])
                unresolved = self.add(kind, {**failed, "result":"unknown", "source":"device-2",
                                              "actual":"中断", "at":"2026-01-03T09:00:00Z"})["history"][-1]
                panel = self.current()
                self.assertTrue(panel["scenarioPending"])
                self.assertIn(label + "失败，需处理", panel["issues"])
                self.assertTrue(any(label + "待核实" in issue for issue in panel["issues"]))
                ids = {row["id"] for row in panel["active"]}
                self.assertTrue({initial["id"], unresolved["id"]} <= ids)
                self.assertFalse(self.read()["platforms"][1]["scenarioPending"])
                passed = {**failed, "result":"passed", "actual":"保留进度", "source":"device-3"}
                with self.assertRaisesRegex(ValueError, "较早"):
                    self.add(kind, {**passed, "at":"2026-01-02T10:00:00Z"})
                self.add(kind, {**passed, "at":"2026-01-04T09:00:00Z"})
                panel = self.current()
                self.assertFalse(panel["scenarioPending"])
                self.assertFalse(any(label in issue for issue in panel["issues"]))
                self.assertEqual({row["data"]["method"] for row in panel["active"] if row["kind"] == kind},
                                 {"simulation", "manual", "device"})
                self.assertEqual([row["state"] for row in self.read()["history"]
                                  if row["id"] in {initial["id"], unresolved["id"]}], ["已更新", "已更新"])

    def test_scenario_requires_its_own_device_pass_and_revocation_does_not_restore_a_pass(self):
        self.add("build", self.build)
        row = dict(scenario="重启", method="simulation", expected="保留进度", actual="保留进度",
                   result="passed", source="simulation", at=self.release["at"])
        self.add("regression", row)
        self.assertTrue(self.current()["scenarioPending"])
        device = {**row, "method":"device", "source":"capture"}
        self.add("regression", {**device, "scenario":"领奖"})
        self.assertTrue(self.current()["scenarioPending"])
        self.add("regression", device)
        self.assertFalse(self.current()["scenarioPending"])
        latest = self.add("regression", {**device, "result":"unknown", "at":"2026-01-03T08:00:00Z"})["history"][-1]
        self.assertTrue(self.current()["scenarioPending"])
        self.add("revoke", {"eventId":latest["id"], "reason":"错关联"})
        self.assertTrue(self.current()["scenarioPending"])
        self.add("build", {**self.build, "buildId":"ci8", "artifactSha256":"3"*64})
        self.assertFalse(self.current()["scenarioPending"])
        self.assertIn("验收人补交叉回归范围或注明不适用", self.current()["issues"])

    def test_client_is_not_server_and_revoke_release(self):
        self.add("build", self.build)
        event = dict(event="interstitial", side="client", result="observed", source="log", at=self.release["at"])
        self.add("backend", event)
        self.assertTrue(any("interstitial" in i for i in self.current()["issues"]))
        self.add("backend", dict(event, side="server", source="server-summary"))
        self.assertFalse(any("interstitial" in i for i in self.current()["issues"]))
        receipt = self.add("release", self.release)["history"][-1]
        self.add("observation", self.metrics)
        self.add("revoke", {"eventId":receipt["id"], "reason":"渠道有误"})
        self.assertEqual(self.current()["releases"], [])
        self.assertEqual(self.current()["comparisons"], [])
        self.assertEqual(self.read()["history"][-2]["state"], "关联记录已变更")
        self.assertEqual(self.read()["history"][-3]["state"], "已撤销")

    def test_comparison_requires_matching_scope_full_windows_and_samples(self):
        self.add("build", self.build)
        self.add("release", self.release)
        self.add("observation", self.metrics)
        self.assertIsNone(self.current()["comparisons"][0]["delta"])
        control = dict(self.metrics, arm="control", group="B", value=15)
        self.add("observation", control)
        self.assertEqual(self.current()["comparisons"][0]["delta"], 3)
        for key, val in [("group","A"), ("sampling","50%"), ("denominator","活跃"), ("timezone","UTC"),
                         ("end","2026-01-06T08:00:00Z"), ("start",""), ("unit","USD"), ("samples",30)]:
            self.add("observation", {**control, key:val})
            self.assertIsNone(self.current()["comparisons"][0]["delta"], key)
        for invalid in (dict(value=float("nan")), dict(samples=True), dict(timezone="not-valid")):
            with self.assertRaises(ValueError):
                self.add("observation", {**control, **invalid})

    def test_followup_original_knowledge_only_and_real_requirement(self):
        self.task["knowledge"] = {"candidates":[{"id":"memo","status":"pending"}]}
        self.add("build", self.build)
        receipt = self.add("release", self.release)["history"][-1]
        data = dict(parentId=receipt["id"], source="report", action="propose", note="配置核对")
        for wrong in (dict(knowledgeId="other"), dict(requirementId="new")):
            with self.assertRaises(ValueError):
                self.add("followup", {**data, **wrong})
        manager = self.runtime / "_personal/task-manager"
        manager.mkdir(parents=True)
        (manager / "settings.json").write_text('{"enabled":true}')
        with closing(sqlite3.connect(manager / "manager.sqlite3")) as db:
            db.execute("CREATE TABLE requirements (project_id,id,detached,source_state)")
            db.execute("INSERT INTO requirements VALUES ('sample','new',0,'current')")
            db.commit()
        result = self.add("followup", {**data, "knowledgeId":"memo", "requirementId":"new"})
        self.assertEqual(result["knowledge"][0]["status"], "pending")
        self.assertEqual(result["history"][-1]["data"]["requirementId"], "new")


if __name__ == "__main__":
    unittest.main()
