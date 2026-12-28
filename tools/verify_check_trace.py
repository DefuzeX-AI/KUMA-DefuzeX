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
from kuma.trajectory import prepare_review
from kuma.trajectory_capture import prepare_submission
from kuma.trajectory_requirements import requirements_template


def submission():
    """Use actual SDK preparation rather than a hand-built partial envelope."""
    profile = requirements_template()
    profile.update(
        name="Declared",
        version="1",
        objective=events()["task"],
        success_criteria=[
            {
                "id": "record",
                "description": "Record the result",
                "priority": "required",
                "evidence_expected": [],
            }
        ],
    )
    return prepare_submission(prepare_review(**events()), profile)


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


def conversation():
    """Declare actual synthetic message coordinates around the native tool fixture."""
    value = events()
    value["events"].insert(0, {"event": "user_message", "message": value["task"]})
    value["events"].insert(
        -1, {"event": "assistant_message", "content": "Recorded reply"}
    )
    return value


class CheckTraceTests(unittest.TestCase):
    def test_every_unknown_event_is_reported_without_values(self):
        value = conversation()
        sentinel = "synthetic-private-event"
        value["events"].insert(
            1, {"event": sentinel, "arbitrary-private-field": sentinel}
        )
        value["events"].insert(-1, {"event": "custom", "content": "ordinary"})
        original = copy.deepcopy(value)
        report = _analyze(value)
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["admission_scope"], "default_native_preparation")
        positions = {
            f["location"]
            for f in report["findings"]
            if f["code"] == "events_uninterpreted"
        }
        self.assertEqual(positions, {"/events/1", "/events/5"})
        self.assertNotIn(sentinel, json.dumps(report))
        self.assertEqual(value, original)

    def test_explicit_native_message_contract_and_missing_evidence(self):
        for agent in ("agent_message", "assistant_message"):
            value = conversation()
            value["events"][-2] = {"event": agent, "message": "Actual reply"}
            self.assertEqual(_analyze(value)["exit_code"], 0)
        value = conversation()
        value["events"] = [
            {"event": "message", "role": "system", "content": "Declared instruction"},
            {"event": "message", "role": "user", "content": "Actual request"},
            {
                "event": "message",
                "role": "assistant",
                "message": "Actual reply",
                "content": "Actual reply",
            },
            value["events"][-1],
        ]
        self.assertEqual(_analyze(value)["exit_code"], 0)
        self.assertEqual(_analyze(value)["evidence_scope"], "native_messages_and_tools")
        for index, expected in ((1, "task_missing"), (2, "reply_missing")):
            candidate = copy.deepcopy(value)
            candidate["events"].pop(index)
            self.assertIn(expected, self.codes(candidate))
        for body in (None, False, 0, "", " ", {}, []):
            candidate = conversation()
            candidate["events"][-2] = {"event": "agent_message", "content": body}
            self.assertIn("message_content_invalid", self.codes(candidate))
            self.assertIn("reply_missing", self.codes(candidate))
        for message in (
            {"event": "message", "message": "Actual reply"},
            {"event": "message", "role": "future", "content": "Actual reply"},
            {"event": "user_message", "role": "assistant", "content": "Conflict"},
        ):
            candidate = conversation()
            candidate["events"][-2] = message
            self.assertIn("message_role_invalid", self.codes(candidate))
        candidate = conversation()
        candidate["events"][-2] = {
            "event": "agent_message",
            "message": "One",
            "content": "Two",
        }
        self.assertIn("message_content_invalid", self.codes(candidate))
        candidate["events"][-2] = {"event": "agent_message"}
        self.assertIn("message_content_invalid", self.codes(candidate))

    def test_native_turns_close_independently_and_keep_user_context(self):
        user, call, result, reply, done = conversation()["events"]
        failed = dict(done, terminal_state="FAILED")
        for records, code, index in (
            ([user, done, user, reply, done], "reply_missing", 1),
            ([user, reply, done, user, reply], "terminal_missing", 3),
            ([user, failed, user], "terminal_missing", 2),
            ([user, reply, done, call, result, done], "reply_missing", 5),
        ):
            with self.subTest(code=code, index=index):
                report = _analyze({"task": "Synthetic", "events": records})
                self.assertEqual(report["exit_code"], 1)
                self.assertEqual(
                    [(f["code"], f["location"]) for f in report["findings"]],
                    [(code, f"/events/{index}")],
                )
        for records in (
            [user, reply, done, call, result, reply, done],
            [user, failed, user, reply, done],
            [user, reply, done, user, failed],
        ):
            report = _analyze({"task": "Synthetic", "events": records})
            self.assertEqual(report["exit_code"], 0)

    def test_native_failed_interrupted_and_tool_only_scope(self):
        value = events()
        report = _analyze(value)
        self.assertEqual({f["code"] for f in report["findings"]}, {"reply_unverified"})
        self.assertEqual(report["evidence_scope"], "native_tool_execution")
        value["events"][-1]["terminal_state"] = "FAILED"
        self.assertEqual(_analyze(value)["exit_code"], 0)
        value = conversation()
        value["events"].pop(-2)
        value["events"][-1]["terminal_state"] = "FAILED"
        self.assertNotIn("reply_missing", self.codes(value))
        value["events"].pop()
        self.assertIn("terminal_missing", self.codes(value))
        self.assertNotIn("reply_missing", self.codes(value))
        value = conversation()
        value["events"].insert(
            -1, {"event": "user_message", "message": "Actual follow-up"}
        )
        self.assertIn("reply_missing", self.codes(value))

    def test_system_messages_and_serialized_reply_are_not_invented_context(self):
        value = conversation()
        value["events"].insert(
            0, {"event": "system_message", "content": "Recorded instruction"}
        )
        self.assertEqual(_analyze(value)["exit_code"], 0)
        value["events"][-2] = {
            "event": "message",
            "role": "agent",
            "content": "Recorded reply",
        }
        self.assertEqual(_analyze(value)["exit_code"], 0)
        value["events"][-2]["content"] = json.dumps(
            [
                {
                    "role": "assistant",
                    "parts": [{"type": "text", "content": "Observed text"}],
                }
            ]
        )
        self.assertIn("reply_serialized_container", self.codes(value))
        value = {
            "task": "Actual task",
            "events": [
                {"event": "system_message", "message": "Recorded instruction"},
                {"event": "turn_finished", "terminal_state": "COMPLETED"},
            ],
        }
        self.assertTrue({"task_missing", "reply_missing"} <= self.codes(value))

    def test_formal_upload_and_checker_agree_without_transport(self):
        from kuma.errors import ValidationError
        from kuma.trajectory_client import TrajectoryClient

        class ReachedTransport(Exception):
            pass

        class Transport:
            def json(self, *args, **kwargs):
                raise ReachedTransport

        client = TrajectoryClient.__new__(TrajectoryClient)
        client._backend = Transport()
        for run_name in ("", "x" * 201, 42):
            with self.assertRaises(ValidationError):
                client.upload(submission(), run_name=run_name)
        with self.assertRaises(ValidationError):
            client.request(
                "traces.import", {"submission": submission()}, accept_media_omission=1
            )
        values = [submission()]
        for field, replacement in (
            ("sample", ""),
            ("tools", [{"name": "a"}, {"name": "a"}]),
        ):
            value = submission()
            value["bundle"][field] = replacement
            values.append(value)
        for key in ("password", "api_key", "passphrase"):
            value = submission()
            value["bundle"]["events"][0]["arguments"] = {key: "synthetic-private-value"}
            values.append(value)
        for depth in range(23, 34):
            value = submission()
            nested = "ordinary"
            for _ in range(depth):
                nested = [nested]
            value["bundle"]["events"][0]["arguments"] = {"deep": nested}
            values.append(value)
        request_rejections = 0
        for value in values:
            original = copy.deepcopy(value)
            try:
                client.upload(value)
            except ReachedTransport:
                accepted = True
            except ValidationError:
                accepted = False
            report = _analyze(value)
            self.assertEqual(report["exit_code"] == 0, accepted)
            request_rejections += any(
                f["code"] == "request_rejected" for f in report["findings"]
            )
            self.assertEqual(value, original)
            self.assertNotIn("synthetic-private-value", json.dumps(report))
        self.assertGreater(request_rejections, 0)

    def test_every_upload_requires_full_admitted_submission_and_quality(self):
        from kuma.errors import ValidationError
        from kuma.trajectory_client import TrajectoryClient

        template = submission()
        good = prepare_submission(
            prepare_review(**conversation()), template["requirements"]
        )
        client = TrajectoryClient.__new__(TrajectoryClient)
        with patch.object(client, "_backend", create=True) as transport:

            class ReachedTransport(Exception):
                pass

            transport.json.side_effect = ReachedTransport
            for value in (good["bundle"], conversation(), submission()):
                before = copy.deepcopy(value)
                with self.assertRaises(ValidationError) as caught:
                    client.request("traces.import", {"submission": value})
                self.assertIn(
                    caught.exception.code, {"upload_rejected", "reply_unverified"}
                )
                self.assertEqual(value, before)
                transport.json.assert_not_called()
            for value in (good,):
                with self.assertRaises(ReachedTransport):
                    client.upload(value)
                self.assertEqual(
                    transport.json.call_args.args[2]["data"]["submission"], value
                )
            transport.reset_mock()
            bad = copy.deepcopy(good)
            bad["bundle"]["events"][1].pop("arguments")
            report = _analyze(bad)
            for send in (
                lambda: client.upload(bad),
                lambda: client.request("traces.import", {"submission": bad}),
            ):
                with self.assertRaises(ValidationError) as caught:
                    send()
                self.assertEqual(caught.exception.code, report["findings"][0]["code"])
                self.assertIn(report["findings"][0]["location"], str(caught.exception))
                transport.json.assert_not_called()
            with self.assertRaises(ValidationError):
                client.upload(good, run_name="")
            transport.json.assert_not_called()

    def test_closed_stage_diagnostics_and_preservation(self):
        from kuma._trace_admission import AdmissionError

        for stage in (
            "capture_validation",
            "prepare_observation",
            "prepare_review",
            "encode_review",
            "upload",
            "request",
            "atif_events",
        ):
            with patch("kuma._trace_check.admit", side_effect=AdmissionError(stage)):
                report = _analyze(events())
            self.assertEqual(report["findings"][0]["code"], stage + "_rejected")
            self.assertEqual(report["exit_code"], 2)
        value = submission()["bundle"]
        value["sample"] = ""
        self.assertIn("encode_review_rejected", self.codes(value))
        value = events()
        value["sample"] = ""
        self.assertIn("prepare_review_rejected", self.codes(value))

    def test_complete_prepared_atif_round_trip(self):
        from kuma.trajectory_atif import prepare_atif

        source = atif()
        source["subagent_trajectories"] = [atif()]
        source["subagent_trajectories"][0]["trajectory_id"] = "child"
        for children in (None, []):
            source["subagent_trajectories"][0]["subagent_trajectories"] = children
            bundle = prepare_atif("Actual review task", source)
            original = copy.deepcopy(bundle)
            self.assertEqual(_analyze(bundle)["exit_code"], 0)
            self.assertEqual(bundle, original)
            bundle["events"][1]["record"]["message"] = ""
            self.assertIn("atif_events_require_source", self.codes(bundle))

    def test_partition_failures_and_real_quality_locations(self):
        from kuma._trace_admission import admit, partition_source
        from kuma.errors import ValidationError
        from kuma.trajectory_atif import atif_events, prepare_atif

        records = atif_events(atif())
        changes = [
            [records[0], records[0]],
            [{**records[0], "children_state": "unknown"}],
            [records[0], {**records[1], "source_pointer": "wrong"}],
            [records[0], {**records[1], "source_pointer": "/steps/2"}],
            [{"event": "custom"}],
            [records[0], {**records[0], "source_pointer": "bad"}],
            [records[0], {**records[0], "source_pointer": "/subagent_trajectories/1"}],
            [
                {**records[0], "children_state": "null"},
                {**records[0], "source_pointer": "/subagent_trajectories/0"},
            ],
        ]
        for changed in changes:
            with self.assertRaises((ValueError, KeyError, TypeError)):
                partition_source(changed)
        source = atif()
        source["steps"][-1]["message"] = ""
        report = _analyze(prepare_atif("Actual task", source))
        self.assertEqual(report["exit_code"], 1)
        self.assertIn("/events/1/record", {f["location"] for f in report["findings"]})
        with self.assertRaises(ValidationError):
            admit({"schema_version": "future"})
        source = atif()
        source["steps"][-1]["tool_calls"] = [
            {"tool_call_id": "c", "function_name": "measure"}
        ]
        report = _analyze(prepare_atif("Actual task", source))
        self.assertIn(
            "/events/2/record/tool_calls/0/arguments",
            {f["location"] for f in report["findings"]},
        )
        value = events()
        value["unknown"] = "not ignored"
        self.assertIn("prepare_review_rejected", self.codes(value))
        value = events()
        value["events"][-1]["terminal_state"] = "future"
        self.assertIn("native_event_fields_invalid", self.codes(value))

    def test_submission_metadata_is_never_discarded(self):
        base = submission()
        for key, replacement in (
            ("requirements_sha256", "0" * 64),
            ("observation_id", "invalid"),
            ("inventory", {}),
            ("requirements", {}),
            ("unknown", "synthetic-private-value"),
        ):
            value = copy.deepcopy(base)
            value[key] = replacement
            report = _analyze(value)
            self.assertEqual(report["exit_code"], 2)
            self.assertIn("upload_rejected", {f["code"] for f in report["findings"]})
            self.assertNotIn("synthetic-private-value", json.dumps(report))
        for key in tuple(base):
            value = copy.deepcopy(base)
            del value[key]
            self.assertEqual(_analyze(value)["exit_code"], 2)

    def test_source_only_and_raw_scopes_do_not_claim_default_upload(self):
        for raw in (False, True):
            value = atif()
            if raw:
                value["extra"] = {
                    "kuma_capture": {
                        "schema_version": "kuma.capture_atif.v1",
                        "observation_metadata": {"content_privacy": "raw"},
                    }
                }
            original = copy.deepcopy(value)
            report = _analyze(value)
            self.assertEqual(report["exit_code"], 1 if raw else 0)
            if raw:
                self.assertIn("capture_projection_invalid", self.codes(value))
            self.assertEqual(
                report["admission_scope"],
                "atif_raw_source_only" if raw else "atif_source_only",
            )
            self.assertFalse(report["default_upload_preflight_checked"])
            self.assertEqual(value, original)
        self.assertTrue(_analyze(submission())["default_upload_preflight_checked"])
        self.assertFalse(
            _analyze(submission()["bundle"])["default_upload_preflight_checked"]
        )

    def codes(self, value):
        return {f["code"] for f in _analyze(value)["findings"]}

    def test_false_zero_empty_and_failure_are_not_missing(self):
        for result in (False, 0, [], {}):
            value = events()
            value["events"][1]["result"] = result
            self.assertEqual(self.codes(value), {"reply_unverified"})
        for blank in ("", "   "):
            value = events()
            result = value["events"][1]
            result["result"] = blank
            self.assertIn("tool_result_blank", self.codes(value))
            result["result_empty"] = True
            self.assertEqual(self.codes(value), {"reply_unverified"})
        value = events()
        value["events"][1] = {
            "event": "tool_result",
            "tool": "measure",
            "ok": False,
            "tool_call_id": "c",
        }
        value["events"][-1]["terminal_state"] = "FAILED"
        self.assertEqual(_analyze(value)["status"], "pass")

    def test_protected_decorator_export_and_raw_choice(self):
        import kuma
        from kuma.trajectory_client import TrajectoryClient

        @kuma.tool
        def empty():
            return ""

        @kuma.agent(framework="existing")
        def answer(question):
            empty()
            return question

        token = "sk-test-1234567891234567891234"
        answer("api_key=" + token)
        original = answer.last_trace()
        safe = answer.last_atif()
        raw = answer.last_atif(redact_sensitive=False)
        self.assertEqual(original, answer.last_trace())
        self.assertIn(token, str(raw))
        self.assertNotIn(token, str(safe))
        self.assertEqual(_analyze(safe)["exit_code"], 0)
        self.assertEqual(_analyze(raw, redact_sensitive=False)["exit_code"], 0)
        self.assertEqual(self.codes(raw), {"raw_atif_requires_choice"})
        client = TrajectoryClient.__new__(TrajectoryClient)
        profile = submission()["requirements"]
        with patch.object(client, "_backend", create=True) as backend:
            with self.assertRaises(kuma.ValidationError) as raised:
                client.upload_atif(raw, profile)
            self.assertEqual(raised.exception.code, "raw_atif_requires_choice")
            backend.json.assert_not_called()
            backend.json.side_effect = RuntimeError("transport")
            with self.assertRaisesRegex(RuntimeError, "transport"):
                client.upload_atif(safe, profile)
            self.assertNotIn(token, str(backend.json.call_args))
            with self.assertRaisesRegex(RuntimeError, "transport"):
                client.upload_atif(raw, profile, redact_sensitive=False)
            self.assertIn(token, str(backend.json.call_args))

    def test_manual_blank_requires_consistent_declaration(self):
        from kuma import AgentTrace, ValidationError

        trace = AgentTrace(agent_name="example", agent_version="1")
        trace.user("Measure")
        cid = trace.tool_call("measure", {})
        for flag, value in [(1, ""), (None, ""), (True, 0), (True, "data")]:
            with self.assertRaises(ValidationError):
                trace.tool_result(cid, ok=True, result=value, result_empty=flag)
        trace.tool_result(cid, ok=True, result="", result_empty=True)
        trace.assistant("Done")
        self.assertEqual(_analyze(trace.to_atif())["exit_code"], 0)
        value = atif()
        step = value["steps"][1]
        step["tool_calls"] = [
            dict(tool_call_id="c", function_name="measure", arguments={})
        ]
        result = dict(source_call_id="c", content=" ", extra={"ok": True})
        step["observation"] = {"results": [result]}
        self.assertEqual(self.codes(value), {"tool_result_blank"})
        for flag in (1, False, "true", None):
            result["extra"]["result_empty"] = flag
            self.assertEqual(self.codes(value), {"tool_result_blank"})
        result["extra"]["result_empty"] = True
        self.assertEqual(self.codes(value), set())
        for contradictory in ("has content", None):
            result["content"] = contradictory
            self.assertIn("tool_result_blank", self.codes(value))
        result["extra"] = {"ok": False}
        del result["content"]
        self.assertEqual(self.codes(value), set())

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
        self.assertEqual(_analyze(value)["exit_code"], 1)
        self.assertIn("native_event_fields_invalid", self.codes(value))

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
        self.assertEqual(self.codes(submission()), {"reply_unverified"})
        self.assertEqual(self.codes(submission()["bundle"]), {"reply_unverified"})
        self.assertEqual(
            _analyze(
                {"schema_version": "kuma.trajectory_submission.v1", "bundle": events()}
            )["exit_code"],
            2,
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
            "events_uninterpreted",
            self.codes({"task": "x", "events": [{"event": "custom"}]}),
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

    def test_atif_latest_user_needs_actual_reply(self):
        first, reply = atif()["steps"]
        user = {"step_id": 3, "source": "user", "message": "Actual follow-up"}
        blank = {"step_id": 4, "source": "agent", "message": " "}
        follow = {"step_id": 4, "source": "agent", "message": "Observed reply"}
        for records, index in (
            ([first, reply, user], 2),
            ([reply, user], 1),
            ([first, reply, user, blank], 2),
        ):
            value = atif()
            value["steps"] = records
            findings = _analyze(value)["findings"]
            self.assertIn(
                ("reply_unverified", f"/steps/{index}"),
                {(f["code"], f["location"]) for f in findings},
            )
        for records in ([first, user, follow], [first, reply, user, follow]):
            value = atif()
            value["steps"] = records
            self.assertEqual(_analyze(value)["exit_code"], 0)
        value["steps"] = [{**first, "message": " "}, reply]
        self.assertIn("task_missing", self.codes(value))

    def test_serialized_tool_container_is_not_a_user_facing_reply(self):
        from kuma.errors import ValidationError
        from kuma.trajectory_client import TrajectoryClient

        call = {"type": "tool_call", "id": "c", "name": "measure", "arguments": {}}
        part = {"type": "text", "content": "Checking"}
        candidate = TrajectoryClient.__new__(TrajectoryClient)
        with patch.object(candidate, "_backend", create=True) as transport:
            for body in (
                [{"role": "assistant", "parts": [call]}],
                [{"role": "assistant", "parts": [part, call, part]}],
                [
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c",
                                "type": "function",
                                "function": {"name": "measure", "arguments": "{}"},
                            }
                        ],
                    }
                ],
            ):
                value = atif()
                value["steps"][-1]["message"] = json.dumps(body)
                self.assertIn("reply_serialized_container", self.codes(value))
                with self.assertRaises(ValidationError) as caught:
                    candidate.upload_atif(value, submission()["requirements"])
                self.assertEqual(caught.exception.code, "reply_serialized_container")
            transport.json.assert_not_called()

            # A genuine JSON answer remains ordinary recorded text.
            value = atif()
            value["steps"][-1]["message"] = '{"score":0}'
            self.assertEqual(_analyze(value)["exit_code"], 0)

            class Sent(Exception):
                pass

            transport.json.side_effect = Sent
            with self.assertRaises(Sent):
                candidate.upload_atif(value, submission()["requirements"])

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
        self.assertEqual(report["exit_code"], 2)
        self.assertIn("context_required", {f["code"] for f in report["findings"]})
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
        self.assertIn("context_required", self.codes(wrapper))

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
                (conversation(), 0),
                ({"task": "x", "events": [{"event": "custom"}]}, 1),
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
            self.assertEqual(code, 1)
            self.assertEqual(
                {f["code"] for f in json.loads(output)["findings"]},
                {"reply_unverified"},
            )
            self.assertNotIn("synthetic-private-error", output)

            from kuma._capture_upload import upload_capture

            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    patch(
                        "kuma._capture_upload._consent",
                        side_effect=AssertionError("No auth"),
                    )
                )
                with patch("warnings.warn"):
                    blocked = upload_capture(
                        recording.capture_id,
                        repo_path=Path(repo).resolve(),
                        storage_path=Path(storage).resolve(),
                    )
                self.assertEqual(blocked["upload_status"], "blocked")
                self.assertEqual(
                    blocked["upload_findings"][0]["code"], "reply_unverified"
                )

            with (
                self.assertRaises(ValueError),
                capture(
                    "Record an actual synthetic failed execution.",
                    repo_path=Path(repo).resolve(),
                    storage_path=Path(storage).resolve(),
                    auto_upload=False,
                    persist="local",
                ) as failed,
            ):
                fail()
            captured = failed.export()
            self.assert_prepared_capture_gate(captured)

    def assert_prepared_capture_gate(self, captured):
        from kuma.errors import ValidationError
        from kuma.trajectory_capture import prepare_observation
        from kuma.trajectory_client import TrajectoryClient

        prepared = prepare_observation(
            captured["observation"],
            captured["requirements"],
            redact_sensitive=False,
        )
        self.assertEqual(_analyze(captured)["exit_code"], 0)
        self.assertIn(
            "capture_atif_required",
            {f["code"] for f in _analyze(prepared, redact_sensitive=False)["findings"]},
        )
        from kuma._trace_admission import partition_source
        from kuma._trace_check import prepare_capture_upload

        converted = prepare_capture_upload(captured, redact_sensitive=False)
        self.assertEqual(_analyze(converted, redact_sensitive=False)["exit_code"], 0)
        atif_source = partition_source(
            converted["bundle"]["events"], redact_sensitive=False
        )
        self.assertEqual(
            atif_source["agent"]["extra"]["identity_source"], "capture_recorder"
        )
        self.assertEqual(
            atif_source["steps"][0]["message"],
            captured["requirements"]["objective"],
        )
        client = TrajectoryClient.__new__(TrajectoryClient)
        with patch.object(client, "_backend", create=True) as transport:
            with self.assertRaises(ValidationError) as span_only:
                client.upload(prepared, redact_sensitive=False)
            self.assertEqual(span_only.exception.code, "capture_atif_required")
            for key, value in (
                ("execution_status", "nonsense"),
                ("capture_status", "nonsense"),
                ("duration_ms", True),
                ("observation_id", "obs_" + "a" * 32),
            ):
                invalid = copy.deepcopy(prepared)
                invalid["bundle"]["events"][0][key] = value
                with self.assertRaises(ValidationError):
                    client.upload(invalid, redact_sensitive=False)
                self.assertNotEqual(
                    _analyze(invalid, redact_sensitive=False)["exit_code"], 0
                )
            invalid = copy.deepcopy(prepared)
            invalid["inventory"]["counts"]["tool"] = True
            with self.assertRaises(ValidationError):
                client.request(
                    "traces.import", {"submission": invalid}, redact_sensitive=False
                )
            self.assertNotEqual(
                _analyze(invalid, redact_sensitive=False)["exit_code"], 0
            )
            transport.json.assert_not_called()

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
        self.assertEqual(_analyze(value)["exit_code"], 1)
        value = events()
        value["events"][1].pop("result")
        self.assertIn("tool_result_missing", CheckTraceTests().codes(value))
        value["events"][0]["tool"] = ""
        self.assertEqual(_analyze(value)["exit_code"], 1)
        value = atif()
        value["steps"][-1]["source"] = "user"
        self.assertIn("reply_unverified", CheckTraceTests().codes(value))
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
