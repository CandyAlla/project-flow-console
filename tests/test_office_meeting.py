"""Exercise real meeting threads and storage, with no projects or Codex connections."""
import fcntl
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import office_meeting as meeting


def snapshot(runtime, project, version):
    return {
        "version": version,
        "counts": dict(total=2, done=0, running=0, queued=0, waiting=0, blocked=1, other=1),
        "facts": [
            dict(id="F1", title="升级", status="blocked", task="t1", requirement="r1",
                 detail=f"{project['id']} {version} 尚无候选包"),
            dict(id="F2", title="奖励", status="other", task="", requirement="r2", detail="未关联"),
        ],
        "coverage": dict(requirements=2, standalone=0, unbound=1, unassigned=0, unreadable=0),
        "warnings": ["奖励尚未关联"],
    }


class OfficeMeetingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = {"id": "alpha", "name": "A"}
        self.other = {"id": "beta", "name": "B"}
        self.calls = []
        self.pause = self.fault = None
        self.entered, self.resume = threading.Event(), threading.Event()
        self.slots = (None, 1)
        self.model = self.replace(meeting, "Model", return_value=self.reply)
        self.replace(meeting.codex_connections, "background_connection", return_value={"label": "本地测试"})
        self.snapshot = self.replace(meeting.office_facts, "snapshot", side_effect=snapshot)
        self.replace(meeting.office_facts, "versions", return_value=[{"version": "1.0", "total": 2}])
        self.addCleanup(self.stop_jobs)

    def replace(self, module, name, **kw):
        p = patch.object(module, name, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def stop_jobs(self):
        with meeting._LOCK:
            jobs = [job for folder, job in meeting._ACTIVE.items() if self.root in folder.parents]
            for job in jobs:
                job.cancel.set()
        self.resume.set()
        for job in jobs:
            job.thread.join(5)
            self.assertFalse(job.thread.is_alive())

    def reply(self, prompt, schema, cancel):
        # Inspect actual inputs instead of inferring isolation from the transcript.
        materials = json.loads(prompt.split("\n会议材料 JSON\n", 1)[1])
        who = next(i for i, name in enumerate(meeting.ROLES) if name in prompt.splitlines()[0])
        phase = 3 if "verdict" in schema["properties"] else 2 if "发言" in materials else 1
        self.calls.append((phase, who, materials, prompt))
        if phase == self.pause:
            self.entered.set()
            while not self.resume.wait(.01):
                if cancel.is_set():
                    raise meeting.ModelError("已取消")
        if phase == 2 and self.fault == "exception":
            raise RuntimeError("sensitive-internal-text")
        if phase != 3:
            refs = ["F999"] if phase == 2 and self.fault == "speech" else ["F1"]
            return dict(speech="进展", body=f"第{phase}阶段角色{who}的意见", refs=refs)

        choices = materials["待决及本轮选择"]
        decision = choices[0]["choice"] if choices else "待定"
        return {
            "verdict": "等待候选包", "summary": "本轮范围" + decision, "refs": ["F1"],
            "risks": [dict(priority="P0", title="升级", detail="结果缺失", fix="覆盖安装", refs=["F1"])],
            "actions": [dict(when="出包后", owner="测试", action="复测" + decision,
                             requires="有新包", acceptance="升级正常",
                             refs=["OTHER"] if self.fault == "action" else ["F1"])],
            "decisions": [] if choices else [dict(title="奖励范围", options=["保留", "延期"],
                                                recommendation="延期", refs=["F2"])],
            "agreements": ["先确认升级结果"], "followUp": "等待记录",
        }

    def api(self, action, project=None, **data):
        method = "GET" if action in ("list", "get", "snapshot") else "POST"
        result = meeting.request(self.root, project or self.project, method, action, data, self.slots)
        return result.get("meeting", result)

    def finish(self, doc, status="completed", project=None):
        project = project or self.project
        folder = self.root / project["id"] / "office-meetings"
        with meeting._LOCK:
            job = meeting._ACTIVE.get(folder)
        if job:
            job.thread.join(5)
            self.assertFalse(job.thread.is_alive())
        final = self.api("get", project, id=doc["id"])
        self.assertEqual(final["status"], status, final.get("error"))
        self.assertEqual(json.loads((folder / (doc["id"] + ".json")).read_text()), final)
        return final

    def test_independent_views_cross_examination_and_live_question_use_one_snapshot(self):
        self.pause = 1
        doc = self.api("start", version="1.0", topic=" 能否提审？ ")
        self.assertTrue(self.entered.wait(3))
        self.assertEqual(doc["topic"], "能否提审？")
        self.assertEqual(doc["status"], "running")
        self.assertIn("1 项未关联执行任务", doc["turns"][0]["body"])
        doc["snapshot"]["facts"].clear()
        question = "缺少 Android 结果能通过吗？"
        self.api("question", id=doc["id"], question=question)
        saved = self.api("get", id=doc["id"])
        self.assertEqual(saved["questions"], [{"text": question, "answered": False}])
        self.assertIsNone(saved["minutes"])
        self.resume.set()
        done = self.finish(doc)

        solo = [who for phase, who, _, _ in self.calls if phase == 1]
        self.assertCountEqual(solo, [0, 1, 2, 3])
        self.snapshot.assert_called_once_with(self.root, self.project, "1.0")
        for phase, _, materials, _ in self.calls:
            self.assertEqual(materials["snapshot"]["counts"], done["snapshot"]["counts"])
            for fact, original in zip(materials["snapshot"]["facts"], done["snapshot"]["facts"]):
                self.assertEqual(fact, {k: original[k] for k in ("id", "title", "status", "detail")})
            self.assertEqual(len(materials["snapshot"]["facts"]), 2)
            if phase == 1:
                self.assertNotIn("发言", materials)
                self.assertNotIn("待决及本轮选择", materials)
        review, response, interjection, minutes = self.calls[4:]
        self.assertEqual([(p, w) for p, w, _, _ in self.calls[4:]], [(2, 2), (2, 1), (2, 4), (3, 4)])
        self.assertCountEqual([t["who"] for t in review[2]["发言"] if t["phase"] == 1], range(4))
        self.assertEqual(response[2]["发言"][-1]["body"], "第2阶段角色2的意见")
        self.assertIn(question, interjection[3])
        self.assertEqual(minutes[2]["发言"][-1]["question"], question)
        self.assertEqual(done["questions"], [{"text": question, "answered": True}])
        self.assertEqual(done["turns"][-1]["body"], done["minutes"]["summary"])
        self.assertEqual(done["minutes"]["decisions"][0]["id"], "D1")
        listing = self.api("list")
        self.assertEqual(listing["connection"], "本地测试")
        summary, = listing["history"]
        self.assertEqual(summary["turnCount"], len(done["turns"]))
        self.assertEqual(summary["verdict"], "等待候选包")

    def test_revision_and_withdrawal_keep_original_snapshot_and_prior_minutes(self):
        original = self.finish(self.api("start", version="1.0"))
        for decision, option in (("D9", "保留"), ("D1", "自行改写")):
            with self.assertRaises(ValueError):
                self.api("revise", id=original["id"], decision=decision, option=option)
        self.calls.clear()
        revised = self.finish(self.api("revise", id=original["id"], decision="D1", option="保留"))
        self.assertEqual([p for p, *_ in self.calls], [2, 3])
        self.assertNotEqual(revised["id"], original["id"])
        self.assertEqual(revised["revisionOf"], original["id"])
        self.assertEqual(revised["snapshot"], original["snapshot"])
        self.assertEqual(revised["choices"], {"D1": "保留"})
        self.assertEqual(revised["minutes"]["actions"][0]["action"], "复测保留")
        self.assertEqual(revised["minutes"]["decisions"], original["minutes"]["decisions"])
        self.assertEqual(self.api("get", id=original["id"]), original)
        undone = self.finish(self.api("revise", id=revised["id"], decision="D1", option=""))
        self.assertEqual(undone["choices"], {})
        self.assertEqual(undone["minutes"]["actions"][0]["action"], "复测待定")
        self.assertEqual(self.api("get", id=revised["id"]), revised)
        self.assertEqual(self.snapshot.call_count, 1)

    def test_scope_of_previous_actions_and_history_is_project_and_version(self):
        first = self.finish(self.api("start", version="1.0"))
        other = self.finish(self.api("start", self.other, version="1.0"), project=self.other)
        self.assertIsNone(other["previous"])
        self.assertIsNone(self.finish(self.api("start", version="2.0"))["previous"])
        for action in ("get", "revise"):
            with self.assertRaises(ValueError):
                self.api(action, self.other, id=first["id"], question="跨项目读取")
        with self.assertRaises(ValueError):
            self.api("get", id="../beta/" + other["id"])
        self.assertEqual([row["id"] for row in self.api("list", self.other)["history"]], [other["id"]])
        again = self.finish(self.api("start", version="1.0"))
        self.assertEqual(again["previous"]["id"], first["id"])
        self.assertEqual(again["previous"]["actions"][0]["acceptance"], "升级正常")
        self.assertIn("上次", again["turns"][0]["body"])

    def test_stop_keeps_spoken_turns_and_releases_the_project(self):
        self.pause = 2
        doc = self.api("start", version="1.0")
        self.assertTrue(self.entered.wait(3))
        for action in ("question", "cancel"):
            with self.assertRaises(ValueError):
                self.api(action, self.other, id=doc["id"], question="其他项目")
        with self.assertRaises(ValueError):
            self.api("start", version="2.0")
        spoken = self.api("get", id=doc["id"])["turns"]
        self.api("cancel", id=doc["id"])
        cancelled = self.finish(doc, "cancelled")
        self.assertEqual(cancelled["turns"], spoken)
        self.assertIsNone(cancelled["minutes"])
        with self.assertRaises(ValueError):
            self.api("revise", id=doc["id"], question="改写")
        self.resume.set()
        self.assertIsNone(self.finish(self.api("start", version="1.0"))["previous"])

    def test_stop_while_waiting_for_shared_model_slot_does_not_start_a_turn(self):
        self.pause = 1
        self.slots = (self.root, 1)
        with (self.root / "slot-1.lock").open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            doc = self.api("start", version="1.0")
            self.assertFalse(self.entered.wait(.1))
            self.api("cancel", id=doc["id"])
            self.finish(doc, "cancelled")
        self.assertEqual(self.calls, [])

    def test_interrupted_meeting_is_failed_only_after_host_releases_lock(self):
        folder = self.root / "alpha" / "office-meetings"
        folder.mkdir(parents=True)
        key = "b" * 32
        record = folder / (key + ".json")
        partial = dict(id=key, project="alpha", version="1.0", topic="旧记录", status="running",
                       turns=[{"body": "已保存的发言"}], phase=2, startedAt="earlier", minutes=None)
        record.write_text(json.dumps(partial))
        with (folder / ".active").open("a+") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.assertEqual(self.api("get", id=key), partial)
            with self.assertRaises(ValueError):
                self.api("start", version="1.0")
        recovered = self.api("get", id=key)
        self.assertEqual(recovered["status"], "failed")
        self.assertEqual(recovered["turns"], partial["turns"])
        self.assertIsNone(recovered["minutes"])
        self.assertEqual(json.loads(record.read_text()), recovered)
        self.model.assert_not_called()

    def test_invalid_refs_or_provider_exception_never_publish_minutes(self):
        for fault in ("speech", "action", "exception"):
            with self.subTest(fault=fault):
                self.fault = fault
                done = self.finish(self.api("start", version="1.0"), "failed")
                self.assertTrue(done["error"])
                self.assertIsNone(done["minutes"])
                self.assertIsNone(done["previous"])
                self.assertNotIn("sensitive-internal-text", json.dumps(done))
                self.assertNotIn("F999", json.dumps(done))

    def test_no_model_or_fake_minutes_for_empty_snapshot_invalid_questions_or_late_interjections(self):
        self.assertEqual(self.api("list")["history"], [])
        self.assertEqual(self.api("snapshot", version="1.0")["snapshot"]["counts"]["blocked"], 1)
        with patch.object(meeting.office_facts, "snapshot", return_value={"facts": []}):
            with self.assertRaises(ValueError):
                self.api("start", version="1.0")
        with self.assertRaises(ValueError):
            self.api("start", version="")
        self.model.assert_not_called()
        self.pause = 3
        doc = self.api("start", version="1.0")
        self.assertTrue(self.entered.wait(3))
        with self.assertRaises(ValueError):
            self.api("question", id=doc["id"], question="来得太晚")
        self.resume.set()
        done = self.finish(doc)
        for invalid in (" ", None, "a" * 501):
            with self.assertRaises(ValueError):
                self.api("revise", id=doc["id"], question=invalid)
        self.assertEqual(self.api("get", id=doc["id"]), done)
