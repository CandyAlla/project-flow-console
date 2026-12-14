from __future__ import annotations

import copy
import unittest

import task_usage


class TaskUsageTests(unittest.TestCase):
    def setUp(self):
        self.task = {"knowledgeUsage": {"runs": []}}

    def run_row(self, run_id, transport="cli", stage="execution", **fields):
        row = {"id": run_id, "transport": transport, "stage": stage, **fields}
        self.task["knowledgeUsage"]["runs"].append(row)
        return row

    def cli(self, run_id, inputs, outputs, cached=0):
        return task_usage.record_event(self.task, run_id, {"type": "turn.completed", "usage": {
            "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": outputs}})

    def app(self, run_id, inputs, outputs, *, cached=0, thread="thread", turn="turn", last=None):
        return task_usage.record_event(self.task, run_id, {"method": "thread/tokenUsage/updated", "params": {
            "threadId": thread, "turnId": turn, "tokenUsage": {
                "total": {"inputTokens": inputs, "outputTokens": outputs, "cachedInputTokens": cached},
                "last": last or {"inputTokens": 5, "outputTokens": 2, "cachedInputTokens": 1}}}})

    def test_cli_duplicate_completion_and_cached_input_are_not_double_counted(self):
        self.run_row("one")
        self.assertTrue(self.cli("one", 100, 20, 70))
        self.assertFalse(self.cli("one", 100, 20, 70))
        self.run_row("two", stage="review")
        self.cli("two", 40, 10, 20)
        value = task_usage.view(self.task)
        self.assertEqual((value["input_tokens"], value["cached_input_tokens"], value["output_tokens"], value["totalTokens"]), (140, 90, 30, 170))
        self.assertEqual({row["stage"]: row["totalTokens"] for row in value["stages"]}, {"execution": 120, "review": 50})

    def test_new_app_thread_sums_request_deltas_and_deduplicates_notifications(self):
        self.run_row("one", "app-server", turnId="turn")
        task_usage.bind_run(self.task, "one", "thread", new_thread=True)
        self.app("one", 100, 20, cached=70)
        self.app("one", 150, 40, cached=100)
        self.assertFalse(self.app("one", 150, 40, cached=100))
        self.assertEqual(task_usage.view(self.task)["totalTokens"], 190)
        self.assertEqual(task_usage.view(self.task)["coverage"], "complete")
        self.run_row("two", "app-server", turnId="second")
        task_usage.bind_run(self.task, "two", "thread")
        self.app("two", 180, 50, cached=110, turn="second")
        self.assertEqual(task_usage.view(self.task)["totalTokens"], 230)
        self.assertEqual(self.task["knowledgeUsage"]["runs"][1]["reportedTokens"]["input_tokens"], 30)

    def test_resumed_app_thread_does_not_charge_its_unobserved_history(self):
        self.run_row("one", "app-server", threadId="thread", turnId="turn")
        self.app("one", 10000, 2000, cached=7000)
        value = task_usage.view(self.task)
        self.assertEqual(value["totalTokens"], 7)
        self.assertEqual(value["coverage"], "partial")
        self.app("one", 10020, 2008, cached=7010)
        self.assertEqual(task_usage.view(self.task)["totalTokens"], 35)

    def test_foreign_or_unbound_app_events_are_ignored(self):
        row = self.run_row("one", "app-server", threadId="thread", turnId="turn")
        for fields in ({"thread": "other"}, {"turn": "other"}):
            self.assertFalse(self.app("one", 50, 2, **fields))
        del row["turnId"]
        self.assertFalse(self.app("one", 50, 2))
        self.assertNotIn("reportedTokens", row)

    def test_lower_app_counter_is_not_counted_again_when_higher_event_reappears(self):
        self.run_row("one", "app-server", turnId="turn")
        task_usage.bind_run(self.task, "one", "thread", new_thread=True)
        self.app("one", 100, 20, cached=70)
        self.app("one", 20, 3, cached=10)
        self.app("one", 100, 20, cached=70)
        self.assertEqual(task_usage.view(self.task)["totalTokens"], 120)
        self.assertEqual(task_usage.view(self.task)["partialRuns"], 1)
        self.app("one", 30, 5, cached=15)
        self.assertEqual(task_usage.view(self.task)["totalTokens"], 132)

    def test_unknown_and_partial_usage_remain_visible_across_failed_runs(self):
        self.run_row("old", reportedTokens={"input_tokens": 20, "output_tokens": 5})
        self.run_row("failed", status="failed")
        self.run_row("partial", reportedTokens={"output_tokens": 9})
        before = copy.deepcopy(self.task)
        value = task_usage.view(self.task)
        self.assertEqual(self.task, before)
        self.assertEqual((value["totalTokens"], value["missingRuns"], value["partialRuns"], value["cachedUnknownRuns"]), (34, 1, 1, 3))
        self.assertEqual(value["coverage"], "partial")

    def test_budget_stops_next_run_at_limit_and_can_be_raised(self):
        self.run_row("one")
        self.cli("one", 80, 20, 70)
        task_usage.set_budget(self.task, 100)
        with self.assertRaises(task_usage.BudgetExceeded):
            task_usage.require_budget(self.task)
        task_usage.set_budget(self.task, 101)
        task_usage.require_budget(self.task)
        self.assertEqual(task_usage.view(self.task)["remainingTokens"], 1)
        task_usage.set_budget(self.task, 99)
        self.assertTrue(task_usage.view(self.task)["exceeded"])
        for value in (0, None):
            task_usage.set_budget(self.task, value)
            task_usage.require_budget(self.task)

    def test_budget_rejects_invalid_types_and_usage_cannot_inject_cost_fields(self):
        for value in (True, False, -1, 1.5, "500", {}, 2**53):
            with self.subTest(value=value), self.assertRaises(ValueError):
                task_usage.set_budget(self.task, value)
        self.run_row("one")
        task_usage.record_event(self.task, "one", {"type": "turn.completed", "usage": {
            "input_tokens": 100, "cached_input_tokens": 120, "output_tokens": True, "total_tokens": 99999}})
        value = task_usage.view(self.task)
        self.assertEqual(value["totalTokens"], 100)
        self.assertEqual(value["cached_input_tokens"], 0)
        self.assertEqual(value["partialRuns"], 1)


if __name__ == "__main__":
    unittest.main()
