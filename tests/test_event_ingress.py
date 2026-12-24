"""Use a local pipe and isolated controller fixtures, with no external model."""
import json
import os
import queue
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import event_ingress
import execution_checkpoint as checkpoint
import run_observation
import test_codex_execution_recovery as cli
import verification_results

server = cli.server


class IngressTests(unittest.TestCase):
    def test_real_cli_pipe_captures_reply_and_exit_before_controller_drains(self):
        events = [{"type": "turn.started"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "final"}},
                  {"type": "turn.completed"}]
        script = "import sys; print(sys.argv[1]); sys.exit(13)"
        process = subprocess.Popen([sys.executable, "-B", "-c", script, "\n".join(map(json.dumps, events))],
                                   stdout=subprocess.PIPE, text=True, start_new_session=True)
        with process, event_ingress.CliInput(process, lambda: None, server.stop_codex_process) as stream:
            self.assertTrue(stream.finished.wait(5))
            drain_started = time.monotonic_ns()
            rows = list(stream)
        self.assertEqual([row[0] for row in rows], events)
        self.assertEqual([row[3] for row in rows], [1, 2, 3])
        self.assertTrue(all(received <= queued <= stream.closed_ns for _, received, queued, _ in rows))
        self.assertLessEqual(stream.closed_ns, stream.exited_ns)
        self.assertLessEqual(stream.exited_ns, drain_started)
        self.assertEqual(stream.code, 13)
        self.assertFalse(stream.thread.is_alive())

    def test_bounded_queue_preserves_duplicates_and_earlier_failures_on_read_error(self):
        events = [{"type": "turn.failed", "index": i // 2} for i in range(32)]

        def lines():
            yield "not a JSON event"
            yield from map(json.dumps, events)
            raise OSError("pipe failed")

        process = mock.Mock(stdout=lines())
        stop = mock.Mock()
        observed = []
        with self.assertRaisesRegex(OSError, "pipe failed"):
            with event_ingress.CliInput(process, lambda: None, stop, capacity=1) as stream:
                for event, _, _, depth in stream:
                    self.assertEqual(depth, 1)
                    observed.append(event)
        self.assertEqual(observed, events)
        self.assertFalse(stream.thread.is_alive())
        stop.assert_called_once_with(process, force=True)

    def test_consumer_error_unblocks_full_queue_and_reaps_reader(self):
        full = threading.Event()

        def lines():
            yield "{}"
            full.set()
            yield "{}"

        process = mock.Mock(stdout=lines())
        stop = mock.Mock()
        with self.assertRaisesRegex(ValueError, "controller failed"):
            with event_ingress.CliInput(process, lambda: None, stop, capacity=1) as stream:
                self.assertTrue(full.wait(2))
                raise ValueError("controller failed")
        self.assertFalse(stream.thread.is_alive())
        stop.assert_called_once_with(process, force=True)
        process.wait.assert_called_once()

    def test_app_reader_timestamps_before_decode_and_keeps_plain_listeners(self):
        event = {"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn"}}}
        client = server.AppServerClient("/test/codex", connection_mode="api")
        client.process = mock.Mock(stdout=iter([json.dumps(event)]))
        timed, plain = run_observation.Notifications(), queue.Queue()
        client.add_listener("thread", timed)
        client.add_listener("thread", plain)
        decode = json.loads
        decoding = []

        def parse(line):
            decoding.append(time.monotonic_ns())
            return decode(line)

        with mock.patch.object(server.json, "loads", side_effect=parse):
            client._reader_loop()
        self.assertEqual(plain.get_nowait(), event)
        self.assertEqual(timed.get_nowait(), event)
        self.assertLessEqual(timed.received, decoding[0])
        self.assertLessEqual(decoding[0], timed.queued)
        self.assertEqual(timed.get_nowait()["method"], "app-server/closed")


class CheckpointTests(unittest.TestCase):
    def test_undecodable_git_name_round_trips_through_argv_without_opening_a_path(self):
        path = b"byte-\xfe"
        git = mock.Mock(return_value=b"a" * 40 + b"\n")
        content = {}
        # Single-path tail of a batch. Some filesystems cannot create this name.
        verification_results._dirty_batch(None, git, [(path, b"100644")], {}, content)
        self.assertEqual(git.call_args.args[:-1], ("hash-object", "--no-filters", "--"))
        self.assertEqual(os.fsencode(git.call_args.args[-1]), path)
        self.assertEqual(content, {path: (b"100644", b"a" * 40)})

    def test_independent_reads_overlap_but_every_edge_gets_a_new_observation(self):
        overlap = threading.Barrier(2, timeout=3)
        source = iter(("version-A", "version-B"))
        readers = []

        def observe(_cwd, *, batch_dirty):
            self.assertTrue(batch_dirty)
            readers.append(threading.current_thread())
            overlap.wait()
            return next(source)

        controller = mock.Mock()
        controller.git_status.side_effect = lambda cwd: overlap.wait()
        controller.check_dependencies.observe.return_value = {}
        with mock.patch.object(checkpoint.verification_results, "source_fingerprint", side_effect=observe), \
                mock.patch.object(checkpoint, "input_basis", side_effect=lambda *_: {"head": "version"}), \
                mock.patch.object(checkpoint.commit_business_recheck, "requirement_revision", return_value="input"):
            for revision in ("version-A", "version-B"):
                basis = checkpoint.controller_basis(controller, {}, "tree", command_edge=True)
                self.assertEqual(basis["source_revision"], revision)
                self.assertFalse(readers[-1].is_alive())

    def test_busy_reader_pool_uses_serial_path_and_failing_read_cannot_leave_a_worker(self):
        with mock.patch.object(event_ingress, "_READ_SLOTS", threading.BoundedSemaphore(0)):
            with event_ingress.alongside(threading.current_thread, enabled=True) as read:
                self.assertIs(read(), threading.current_thread())
        workers = []

        def fail():
            workers.append(threading.current_thread())
            raise ValueError("stale")

        with self.assertRaisesRegex(ValueError, "stale"):
            with event_ingress.alongside(fail, enabled=True) as read:
                read()
        self.assertFalse(workers[0].is_alive())


class ControllerIngressTests(unittest.TestCase):
    base = cli.CodexExecutionRecoveryTests
    setUp, tearDown = base.setUp, base.tearDown
    seed_execution_task, quick_result = base.seed_execution_task, base.quick_result
    run_result, payload = base.run_result, base.payload

    def test_live_command_basis_matches_serial_read_and_never_reuses_changed_tree(self):
        task = server.get_task_state_copy(self.seed_execution_task())
        previous = None
        for content in ("one", "two"):
            (self.repo / "README.md").write_text(content)
            serial = checkpoint.controller_basis(server, task, self.repo)
            current = checkpoint.controller_basis(server, task, self.repo, command_edge=True)
            self.assertEqual(serial, current)
            self.assertNotEqual(current["source_revision"], previous)
            previous = current["source_revision"]

    def test_batch_matches_serial_across_file_types_modes_exclusions_and_special_names(self):
        for i, name in enumerate(["--", "-", "--stdin", "换行\n名", "space and\ttab", "quote\"",
                                  *("dirty-" + str(i) for i in range(65))]):
            (self.repo / name).write_bytes(str(i).encode())
        (self.repo / "dirty-1").chmod(0o755)
        (self.repo / "large").write_bytes(b"x" * (512 * 1024 + 1))
        (self.repo / "README.md").unlink()
        (self.repo / "alias").symlink_to("dirty-1")
        (self.repo / "bin data").write_bytes(b"\x00\xfe\xff")
        expected = verification_results.source_fingerprint(self.repo, ["dirty-3"])
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as invoke:
            actual = verification_results.source_fingerprint(self.repo, ["dirty-3"], batch_dirty=True)
        self.assertEqual(actual, expected)
        commands = [call.args[0] for call in invoke.call_args_list if "hash-object" in call.args[0]]
        batches = [cmd[cmd.index("--") + 1:] for cmd in commands if "--" in cmd]
        self.assertEqual(sorted(map(len, batches)), [1, 7, 64])
        self.assertIn(["large"], batches)
        self.assertEqual(len([cmd for cmd in commands if "--" not in cmd]), 1)

    def test_batch_uses_serial_fallback_only_on_failed_invocation(self):
        for name in ("first", "second"):
            (self.repo / name).write_text(name)
        expected = verification_results.source_fingerprint(self.repo)
        original = subprocess.run
        calls = []

        def unsupported(command, **kwargs):
            if "hash-object" in command:
                names = command[command.index("--") + 1:]
                calls.append(names)
                if len(names) > 1:
                    return subprocess.CompletedProcess(command, 1, b"")
            return original(command, **kwargs)

        with mock.patch.object(subprocess, "run", side_effect=unsupported):
            self.assertEqual(verification_results.source_fingerprint(self.repo, batch_dirty=True), expected)
        self.assertEqual(calls, [["first", "second"], ["first"], ["second"]])

    def test_successful_but_inconsistent_batch_and_concurrent_edit_are_rejected(self):
        original = subprocess.run
        for defect in ("missing", "reversed", "wrong", "edited"):
            with self.subTest(defect=defect):
                for name in ("first", "second"):
                    (self.repo / name).write_text(name)

                def corrupt(command, **kwargs):
                    result = original(command, **kwargs)
                    if "hash-object" in command:
                        rows = result.stdout.splitlines(keepends=True)
                        self.assertEqual(len(rows), 2)
                        if defect == "missing":
                            result.stdout = rows[0]
                        elif defect == "reversed":
                            result.stdout = rows[1] + rows[0]
                        elif defect == "wrong":
                            result.stdout = b"a" * 40 + b"\n" + rows[1]
                        else:
                            (self.repo / "first").write_text("other")
                    return result

                with mock.patch.object(subprocess, "run", side_effect=corrupt), self.assertRaises(ValueError):
                    verification_results.source_fingerprint(self.repo, batch_dirty=True)

    def test_real_controller_charges_slow_consumption_to_queue_after_reply(self):
        task = self.seed_execution_task()
        input_type = event_ingress.CliInput
        streams = []

        def capture(*args, **kwargs):
            stream = input_type(*args, **kwargs)
            streams.append(stream)
            return stream

        original = server.knowledge_run_status

        def status(task_id, run_id, state, **kwargs):
            if state == "started":
                self.assertTrue(streams[0].finished.wait(3))
            return original(task_id, run_id, state, **kwargs)

        with mock.patch.object(event_ingress, "CliInput", side_effect=capture), \
                mock.patch.object(server, "knowledge_run_status", side_effect=status):
            self.run_result(task, items=[{"type": "turn.started"}, {"type": "item.completed", "item": {
                "type": "command_execution", "command": "git diff --check", "exit_code": 1}}])
        record = json.loads((server.task_dir(task) / "run-timing.jsonl").read_text().splitlines()[-1])
        points = record["points"]
        self.assertLessEqual(points["processSubmitting"], points["processSpawned"])
        self.assertLessEqual(points["turnStarted"], points["lastReplyReceived"])
        self.assertLessEqual(points["lastReplyReceived"], points["processExited"])
        self.assertLess(points["processExited"], points["replyProcessing"])
        self.assertGreater(record["replyQueueMs"], 0)
        self.assertEqual(record["peakQueueDepth"], record["events"])
        self.assertFalse(streams[0].thread.is_alive())
        self.assertNotIn(task, server.ACTIVE_PROCESSES)

    def test_controller_exception_cleans_registration_and_keeps_failed_status(self):
        task = self.seed_execution_task()
        with mock.patch.object(server, "consume_runner_event", side_effect=OSError("could not persist")):
            with self.assertRaisesRegex(OSError, "could not persist"):
                self.run_result(task)
        self.assertNotIn(task, server.ACTIVE_PROCESSES)
        self.assertEqual(server.TASKS[task]["knowledgeUsage"]["runs"][-1]["status"], "failed")

    def test_cli_early_eof_does_not_bypass_timeout_during_local_drain(self):
        task = self.seed_execution_task()
        timeout = threading.Event()
        call = server.run_codex_structured
        consume = server.consume_runner_event

        def slow(*args, **kwargs):
            self.assertTrue(timeout.wait(3))
            return consume(*args, **kwargs)

        with mock.patch.object(server, "run_codex_structured", side_effect=lambda *args: call(*args, timeout_seconds=.1)), \
                mock.patch.object(server, "consume_runner_event", side_effect=slow), \
                mock.patch.object(server, "stop_codex_process", side_effect=lambda _process: timeout.set()):
            with self.assertRaises(server.ExecutionServiceError) as failure:
                self.run_result(task)
        self.assertEqual(failure.exception.code, "timeout")
        self.assertNotIn(task, server.ACTIVE_PROCESSES)
