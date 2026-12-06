"""Real local capture preservation with no implicit credential or PII filtering."""

import copy
import json
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from mask_fixtures import content_mask
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from kuma import capture, capture_to_atif, observe
from kuma.capture_store import load_capture
from kuma.errors import ValidationError
from kuma.trajectory_atif import prepare_atif
from kuma.trajectory_capture import prepare_observation


class CaptureDefaultContentTests(unittest.TestCase):
    def test_default_roundtrip_and_selected_rules_without_builtin_scan(self):
        original = {"password": "short-synthetic", "message": "a@example.test retained"}
        provider = TracerProvider(resource=Resource({}))
        self.addCleanup(provider.shutdown)
        tracer = provider.get_tracer("synthetic")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo, storage = root / "repo", root / "captures"
            repo.mkdir()
            storage.mkdir()
            for policy in (None, content_mask(field="password")):
                with self.subTest(policy=policy), warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    with (
                        patch(
                            "socket.socket.connect",
                            side_effect=AssertionError("No network"),
                        ),
                        patch(
                            "kuma.capture_privacy.redact_capture_json",
                            side_effect=AssertionError("No old redactor"),
                        ),
                        patch(
                            "kuma.repository.privacy.scan_sensitive_json",
                            side_effect=AssertionError("No old scanner"),
                        ),
                    ):
                        with (
                            capture(
                                "Task for a@example.test",
                                tracer_provider=provider,
                                repo_path=repo,
                                storage_path=storage,
                                persist="local",
                                mask_spans=policy,
                            ) as session,
                            tracer.start_as_current_span(
                                "model",
                                attributes={
                                    "gen_ai.operation.name": "chat",
                                    "input.value": json.dumps(original),
                                    "output.value": json.dumps(original),
                                },
                            ),
                        ):
                            pass
                        document = session.export()
                        before = copy.deepcopy(document)
                        expected = dict(original)
                        if policy is not None:
                            expected["password"] = "[REDACTED]"
                        self.assertEqual(document["content_privacy"], "raw")
                        for direction in ("input", "output"):
                            self.assertEqual(
                                document["observation"]["spans"][0]["model_content"][
                                    direction
                                ]["value"],
                                expected,
                            )
                        loaded, _ = load_capture(
                            session.capture_id, repo_path=repo, storage_path=storage
                        )
                        self.assertEqual(loaded, document)
                        prepare_observation(
                            document["observation"], document["requirements"]
                        )
                        atif = capture_to_atif(
                            document, agent_name="Declared", agent_version="1"
                        )
                        prepare_atif("Task", atif)
                        self.assertEqual(document, before)
                        self.assertEqual(session.upload_status, "disabled")
                        with self.assertRaises(ValidationError):
                            session.export(redact_sensitive=True)
        self.assertEqual(original["password"], "short-synthetic")

    def test_removed_protection_request_rejected_before_collection(self):
        for factory, args in ((capture, ("Task",)), (observe, ())):
            for value in (True, 1, "false"):
                with (
                    self.subTest(factory=factory, value=value),
                    self.assertRaises(ValidationError),
                ):
                    factory(*args, redact_sensitive=value)
        with self.assertRaises(TypeError):
            capture("Task", privacy_policy=object())

    def test_local_policy_does_not_change_remote_default(self):
        from kuma.trajectory_privacy import (
            capture_atif_policy,
            checked_policy,
            local_capture_policy,
        )

        self.assertTrue(checked_policy(True))
        self.assertTrue(local_capture_policy({}, None))
        self.assertFalse(local_capture_policy({"content_privacy": "raw"}, None))
        with self.assertRaises(ValidationError):
            local_capture_policy({"content_privacy": "raw"}, True)
        with self.assertRaises(ValidationError):
            local_capture_policy({}, 1)
        for value in (
            None,
            {},
            {"extra": {}},
            {"extra": {"kuma_capture": {"schema_version": "kuma.capture_atif.v1"}}},
        ):
            self.assertTrue(capture_atif_policy(value, None))
