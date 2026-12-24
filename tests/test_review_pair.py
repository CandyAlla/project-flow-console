import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import review_pair as pair


class PairTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(scope="P", source={"file.cs": "one\ntwo"})
        self.answer = dict(scope="P", input=pair.sha(pair.encode(self.packet)), start=10, end=12,
                           limits=["static"], findings=[
                               dict(id="1", grade="P1", trigger="t", expected="eligible", actual="missing",
                                    anchors=[["file.cs", 2]], control="c")])
        self.arms = {k: {"findings": []} for k in pair.ARMS}
        self.arms["P"] = self.answer
        self.arms["all"] = copy.deepcopy(self.answer)
        self.arms["all"]["findings"][0]["grade"] = "P2"
        self.case = {"focus": ["P"], "case": "exposure", "state": "supported",
                     "refs": ["P/1", "all/1"], "reason": "same consequence"}

    def test_revision_answer_and_anchors(self):
        raw = pair.encode(self.answer)
        self.assertEqual(pair.read_answer(self.packet, raw), self.answer)
        for key, value in [("scope", "all"), ("input", "foreign"), ("end", 5)]:
            with self.assertRaises(ValueError):
                pair.read_answer(self.packet, pair.encode(dict(self.answer, **{key: value})))
        for anchors in ([["other.cs", 2]], [["file.cs", 3]], [], [["file.cs", True]]):
            self.answer["findings"][0]["anchors"] = anchors
            with self.assertRaises(ValueError):
                pair.read_answer(self.packet, pair.encode(self.answer))

    def test_held_out_review_is_not_a_miss(self):
        for lost in pair.ARMS:
            with self.assertRaisesRegex(ValueError, "missing independent review"):
                pair.compare({k: v for k, v in self.arms.items() if k != lost}, [self.case])

    def test_deprioritization_is_not_a_miss(self):
        result, = pair.compare(self.arms, [self.case])
        self.assertEqual(result["bucket"], "both")
        self.assertTrue(result["dayHigh"])
        self.assertFalse(result["nightHigh"])

    def test_outside_scope_duplicate_or_unsupported_finding(self):
        for bad in (dict(focus=["C"]), dict(refs=["P/1", "P/1"]), dict(refs=["P/100"]),
                    dict(refs=["P/1"]), dict(partial=["P/1"])):
            with self.assertRaises(ValueError):
                pair.compare(self.arms, [dict(self.case, **bad)])
        with self.assertRaises(ValueError):
            pair.compare(self.arms, [self.case, self.case])
        self.assertEqual(pair.compare(self.arms, [dict(self.case, state="conditional")])[0]["bucket"], "unscored")

    def test_night_addition_and_partial_coverage(self):
        self.arms["all"]["findings"].append({"id": "2", "grade": "P1"})
        extra = dict(self.case, case="count", refs=["all/2"])
        cases = pair.compare(self.arms, [self.case, extra])
        self.assertEqual(cases[1]["bucket"], "night_only")
        cases = pair.compare(self.arms, [self.case, dict(extra, partial=["P/1"])])
        self.assertEqual(cases[1]["bucket"], "day_partial")

    def test_frozen_inputs_and_no_overwrite(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "source.json"
            path.write_bytes(pair.encode({"source": {"a": "x"}, "plans": {k: k for k in pair.ARMS[:-1]}}))
            folder = Path(temp) / "private"
            with patch.object(pair, "SOURCE", path), patch.object(pair, "PIN", pair.sha(path.read_bytes())), \
                    patch("builtins.print"):
                pair.prepare(folder)
                with self.assertRaises(FileExistsError):
                    pair.prepare(folder)
                inputs = [json.loads((folder / (k + ".json")).read_bytes()) for k in pair.ARMS]
                self.assertEqual(len({pair.sha(pair.encode(p["source"])) for p in inputs}), 1)
                self.assertEqual([len(p["plans"]) for p in inputs], [1, 1, 1, 1, 4])
                path.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    pair.packets()
