"""Public offline check-trace conformance without optional capture dependencies."""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kuma._trace_check import FIXES, MAX_BYTES, _analyze, _Check, _read_file
from kuma.cli import main


def events():
    """Declare a synthetic complete native call without executing a tool."""
    return {
        "task": "Measure A",
        "events": [
            {
                "event": "tool_call",
                "tool": "measure",
                "arguments": {},
                "tool_call_id": "c",
            },
            {
                "event": "tool_result",
                "tool": "measure",
                "arguments": {},
                "result": 0,
                "ok": True,
                "tool_call_id": "c",
            },
            {"event": "turn_finished", "terminal_state": "COMPLETED"},
        ],
    }


def atif():
    """Declare one synthetic user/reply conversation without requiring tools."""
    return {
        "schema_version": "ATIF-v1.8",
        "trajectory_id": "synthetic",
        "agent": {"name": "Declared", "version": "1"},
        "steps": [
            {"step_id": 1, "source": "user", "message": "Measure A"},
            {"step_id": 2, "source": "agent", "message": "Recorded reply"},
        ],
    }


class CheckTraceTests(unittest.TestCase):
    def codes(self, value):
        return {f["code"] for f in _analyze(value)["findings"]}

    def test_false_zero_empty_and_failure_are_not_missing(self):
        for result in (False, 0, "", [], {}):
            value = events()
            value["events"][1]["result"] = result
            self.assertEqual(_analyze(value)["exit_code"], 0)
        value = events()
        value["events"][1] = {
            "event": "tool_result",
            "tool": "measure",
            "ok": False,
            "tool_call_id": "c",
        }
        value["events"][-1]["terminal_state"] = "FAILED"
        self.assertEqual(_analyze(value)["status"], "pass")

    def test_gaps_association_and_types(self):
        variants = [
            ("result", None, "tool_result_null"),
            ("tool_call_id", "other", "tool_result_orphan"),
            ("tool", "other", "tool_identity_mismatch"),
            ("arguments", {"x": 1}, "tool_identity_mismatch"),
        ]
        for field, changed, code in variants:
            value = events()
            value["events"][1][field] = changed
            self.assertIn(code, self.codes(value))
        value = events()
        value["events"][1].pop("result")
        value["events"][1]["output_excerpt"] = "partial"
        self.assertIn("tool_result_partial", self.codes(value))
        value["events"][1].pop("ok")
        self.assertIn("tool_status_unknown", self.codes(value))
        value["events"][1]["ok"] = 1
        self.assertEqual(_analyze(value)["exit_code"], 2)

    def test_call_ids_and_terminal(self):
        value = events()
        value["events"].insert(1, copy.deepcopy(value["events"][0]))
        value["events"].insert(3, copy.deepcopy(value["events"][2]))
        self.assertIn("tool_id_duplicate", self.codes(value))
        value = events()
        value["events"][0].pop("arguments")
        value["events"][0].pop("tool_call_id")
        value["events"].pop()
        self.assertTrue(
            {"tool_arguments_missing", "tool_id_missing", "terminal_missing"}
            <= self.codes(value)
        )
        self.assertIn("task_missing", self.codes(events()["events"]))

    def test_envelopes_and_unknown(self):
        value = events()
        value["schema_version"] = "kuma.trajectory_review_bundle.v1"
        self.assertEqual(
            _analyze(
                {"schema_version": "kuma.trajectory_submission.v1", "bundle": value}
            )["exit_code"],
            0,
        )
        for invalid in (
            None,
            [],
            {"schema_version": "future"},
            {"task": "x", "events": [0]},
            {"events": {}},
            {"events": [{"event": "turn_finished", "terminal_state": "future"}]},
        ):
            self.assertEqual(_analyze(invalid)["exit_code"], 2)
        self.assertIn(
            "events_uninterpreted", self.codes({"events": [{"event": "custom"}]})
        )
        self.assertIn(
            "tool_call_unresolved",
            self.codes({"task": "x", "events": [events()["events"][0]]}),
        )

    def test_atif_conversation_and_independent_links(self):
        value = atif()
        original = copy.deepcopy(value)
        self.assertEqual(_analyze(value)["exit_code"], 0)
        self.assertEqual(value, original)
        value["steps"][-1]["tool_calls"] = [
            {"tool_call_id": "c", "function_name": "measure", "arguments": {}}
        ]
        self.assertIn("tool_call_unresolved", self.codes(value))
        value["steps"][-1]["observation"] = {
            "results": [{"source_call_id": "wrong", "content": False}]
        }
        self.assertIn("tool_result_orphan", self.codes(value))
        value["steps"][-1]["observation"]["results"] = [
            {"source_call_id": "c", "content": 0, "extra": {"ok": True}}
        ]
        self.assertEqual(_analyze(value)["exit_code"], 0)

    def test_no_values_or_arbitrary_fields_in_findings(self):
        secret = "synthetic-secret-value"
        value = {"task": secret, "events": [{"event": "custom", secret: secret}]}
        encoded = json.dumps(_analyze(value))
        self.assertNotIn(secret, encoded)
        self.assertTrue(all(f["code"] in FIXES for f in _analyze(value)["findings"]))
        checker = _Check()
        for _ in range(150):
            checker.add("task_missing", "/task")
        self.assertEqual(len(checker.findings), 100)
        self.assertEqual(checker.findings[-1]["code"], "findings_limit")

    def test_atif_status_arguments_and_legacy_container_controls(self):
        value = atif()
        step = value["steps"][-1]
        step["tool_calls"] = [
            {"tool_call_id": "c", "function_name": "measure", "arguments": {}}
        ]
        result = {"source_call_id": "c", "content": False, "extra": {"ok": False}}
        step["observation"] = {"results": [result]}
        self.assertEqual(_analyze(value)["exit_code"], 0)
        step["tool_calls"][0].pop("arguments")
        self.assertIn("tool_arguments_missing", self.codes(value))
        step["tool_calls"][0]["arguments"] = {}
        for extra in (
            {},
            {"ok": "false"},
            {"ok": True, "abb": {"tool_execution": {"ok": False}}},
        ):
            result["extra"] = extra
            self.assertIn("tool_status_unknown", self.codes(value))
        for extra in (
            {"abb": {"tool_execution": {"ok": False}}},
            {"kuma": {"source_span": {"status": "error"}}},
        ):
            result["extra"] = extra
            self.assertEqual(_analyze(value)["exit_code"], 0)
        step["message"] = json.dumps(
            [{"role": "assistant", "parts": [{"type": "text", "content": "synthetic"}]}]
        )
        original = copy.deepcopy(value)
        self.assertIn("reply_serialized_container", self.codes(value))
        self.assertEqual(value, original)
        step["message"] = '{"score":0}'
        self.assertNotIn("reply_serialized_container", self.codes(value))

    def test_native_arrays_and_prepared_atif_are_not_misrepresented(self):
        report = _analyze([{"event": "tool_call", "tool": "measure"}])
        self.assertTrue(any(f["location"] == "/0" for f in report["findings"]))
        self.assertFalse(
            any(f["location"].startswith("/events") for f in report["findings"])
        )
        self.assertEqual(
            _analyze(
                {
                    "task": "x",
                    "events": [{"event": "turn_finished", "terminal_state": "FAILED"}],
                }
            )["exit_code"],
            1,
        )
        wrapper = {
            "events": [
                {"event": "atif.step", "record": {"source": "user", "message": "x"}}
            ]
        }
        self.assertEqual(_analyze(wrapper)["exit_code"], 2)
        self.assertIn("atif_events_require_source", self.codes(wrapper))

    def invoke(self, path, json_mode=True):
        stream = io.StringIO()
        with (
            contextlib.redirect_stdout(stream),
            patch("socket.socket.connect", side_effect=AssertionError("No network")),
            patch("kuma.cli.KumaClient", side_effect=AssertionError("No client")),
            patch(
                "kuma.cli.check_for_updates", side_effect=AssertionError("No updates")
            ),
        ):
            code = main(["check-trace", str(path), *(["--json"] if json_mode else [])])
        return code, stream.getvalue()

    def test_cli_reads_only_and_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "trace.json"
            for value, expected in (
                (events(), 0),
                ({"events": [{"event": "custom"}]}, 1),
                ({"future": 1}, 2),
            ):
                data = json.dumps(value).encode()
                path.write_bytes(data)
                code, output = self.invoke(path)
                self.assertEqual(code, expected)
                self.assertEqual(json.loads(output)["exit_code"], expected)
                self.assertEqual(path.read_bytes(), data)
            self.assertEqual(self.invoke(path, False)[0], 2)
            path.write_text('{"events": [], "events": []}', encoding="utf-8")
            self.assertEqual(self.invoke(path)[0], 2)
            path.write_text('{"secret": NaN}', encoding="utf-8")
            self.assertEqual(self.invoke(path)[0], 2)
            self.assertEqual(
                self.invoke(path.with_name("synthetic-private-path"))[0], 2
            )
            self.assertNotIn(
                "synthetic-private-path",
                self.invoke(path.with_name("synthetic-private-path"))[1],
            )

    def test_actual_saved_capture_failure_is_not_collection_failure(self):
        from kuma import capture, tool

        @tool
        def fail():
            raise ValueError("synthetic-private-error")

        with (
            tempfile.TemporaryDirectory() as repo,
            tempfile.TemporaryDirectory() as storage,
        ):
            with (
                capture(
                    "Record the local synthetic failure.",
                    repo_path=Path(repo).resolve(),
                    storage_path=Path(storage).resolve(),
                    auto_upload=False,
                    persist="local",
                ) as recording,
                self.assertRaises(ValueError),
            ):
                fail()
            path = Path(storage).resolve() / "trace.json"
            path.write_text(json.dumps(recording.export()), encoding="utf-8")
            code, output = self.invoke(path)
            self.assertEqual(code, 0)
            self.assertNotIn("synthetic-private-error", output)

    def test_unsafe_and_oversized_file(self):
        self.assertEqual(self.invoke("//invalid-network/private.json")[0], 2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "large.json"
            with path.open("wb") as output:
                output.truncate(MAX_BYTES + 1)
            self.assertIn("input_limit", self.invoke(path)[1])
            self.assertEqual(self.invoke(directory)[0], 2)


class LocalReadTests(unittest.TestCase):
    invoke = CheckTraceTests.invoke

    def test_platform_and_growth_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "trace.json"
            path.write_text("{}", encoding="utf-8")
            if os.name == "nt":
                with (
                    patch("ctypes.windll.kernel32.GetDriveTypeW", return_value=4),
                    patch.object(Path, "lstat") as probe,
                ):
                    self.assertEqual(self.invoke(path)[0], 2)
                    probe.assert_not_called()
            original_open = os.open

            def grow_before_open(name, flags, *args, **kwargs):
                if str(name) == str(path):
                    with path.open("wb") as output:
                        output.truncate(MAX_BYTES + 1)
                return original_open(name, flags, *args, **kwargs)

            with patch("os.open", side_effect=grow_before_open):
                self.assertIn("input_limit", self.invoke(path)[1])

    def test_races_and_descriptor_cleanup(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "trace.json"
            path.write_text(json.dumps(events()), encoding="utf-8")
            inode, original = path.stat().st_ino, os.fstat

            def wrong_inode(descriptor):
                info = original(descriptor)
                if info.st_ino == inode:
                    return SimpleNamespace(
                        st_mode=info.st_mode, st_dev=info.st_dev, st_ino=inode + 1
                    )
                return info

            with patch("os.fstat", side_effect=wrong_inode):
                self.assertEqual(self.invoke(path)[0], 2)
            opened, original_open = [], os.open

            def track_open(name, flags, *args, **kwargs):
                descriptor = original_open(name, flags, *args, **kwargs)
                if str(name) == str(path):
                    opened.append(descriptor)
                return descriptor

            with (
                patch("os.open", side_effect=track_open),
                patch("os.read", side_effect=OSError("synthetic-private-error")),
                self.assertRaises(OSError),
            ):
                _read_file(path)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                os.fstat(opened[0])
            original_read = os.read

            def mutate(descriptor, size):
                data = original_read(descriptor, size)
                path.write_text("{}", encoding="utf-8")
                return data

            with patch("os.read", side_effect=mutate):
                self.assertEqual(self.invoke(path)[0], 2)

    def test_limits_and_malformed_controls(self):
        huge = {
            "task": "x",
            "events": [{"event": "custom", "data": "x" * (4 * 1024 * 1024)}],
        }
        self.assertEqual(_analyze(huge)["exit_code"], 2)
        value = events()
        value["task"] = "x" * 12001
        self.assertEqual(_analyze(value)["exit_code"], 2)
        value = events()
        value["events"][1]["output_excerpt"] = ""
        self.assertEqual(_analyze(value)["exit_code"], 2)
        value = events()
        value["events"][1].pop("result")
        self.assertIn("tool_result_missing", CheckTraceTests().codes(value))
        value["events"][0]["tool"] = ""
        self.assertEqual(_analyze(value)["exit_code"], 2)
        value = atif()
        value["steps"][-1]["source"] = "user"
        self.assertIn("reply_missing", CheckTraceTests().codes(value))
        value["steps"] = [atif()["steps"][-1]]
        self.assertIn("task_missing", CheckTraceTests().codes(value))
        value["steps"][0]["step_id"] = 1
        value["subagent_trajectories"] = [atif()]
        self.assertIn("task_missing", CheckTraceTests().codes(value))
        value = atif()
        step = value["steps"][-1]
        call = {"tool_call_id": "c", "function_name": "measure", "arguments": {}}
        step["tool_calls"] = [call, copy.deepcopy(call)]
        result = {"source_call_id": "c", "content": 0, "extra": {"ok": True}}
        step["observation"] = {"results": [result, copy.deepcopy(result)]}
        self.assertIn("tool_id_duplicate", CheckTraceTests().codes(value))


if __name__ == "__main__":
    unittest.main()
