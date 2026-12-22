"""Credential-free regression checks for the 2026-12 code review fixes.

Each test pins one defect that previously reached users: a raw socket error
escaping the transport, a wrong error class, a lost trace, silently lost log
bytes, noisy or invisible file changes, missed credential names, broken nested
decorators, a stuck logout and similar. No network, model or real vault is used.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import os
import tempfile
import unittest
from pathlib import Path
from types import MappingProxyType
from unittest.mock import Mock, patch

from kuma import capture
from kuma._login_store import MissingSecret
from kuma._runtime_filesystem import ensure_repo_runtime_directory
from kuma.capture_store import list_captures
from kuma.contracts import _require_schema_version
from kuma.errors import (
    AuthenticationError,
    ConfigurationError,
    KumaTimeoutError,
    LimitExceededError,
    PermissionDeniedError,
    ProviderError,
    ServiceError,
    ValidationError,
)
from kuma.evidence.observation_capture import ObservationBuffer
from kuma.evidence.trace import _topology_closed
from kuma.evidence.trace_mapping import json_size
from kuma.evidence.tracking.diff import _changed
from kuma.evidence.tracking.logs import LogState, LogTracker
from kuma.evidence.tracking.snapshot import SnapshotEntry, Snapshotter
from kuma.exceptions import KumaPermissionError, KumaRateLimitError
from kuma.providers import official_judge
from kuma.repository.agent_profiles import _load_schema_file
from kuma.repository.json_schema import (
    validate_schema,
    validate_structured_input,
)
from kuma.repository.privacy import _credential_value
from kuma.repository.tool_capability_io import _read_json_file
from kuma.transport.backend import (
    BackendClient,
    _mapped_remote_error,
    _read_response,
    _RemoteError,
)


class Clock:
    """Advance fake monotonic time without real sleeps."""

    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class _Body:
    """HTTP response stub whose body read fails like a dropped connection."""

    headers = None

    def __init__(self, error):
        self.error = error

    def read(self, _size):
        raise self.error


class TransportFixes(unittest.TestCase):
    def test_integer_conversion_failure_and_truncated_retry_hint(self):
        from urllib.error import HTTPError

        from kuma.transport import backend

        response = Mock(headers={})
        response.read.return_value = b"{}"
        with (
            patch.object(
                backend.json, "loads", side_effect=ValueError("integer limit")
            ),
            self.assertRaises(_RemoteError) as caught,
        ):
            _read_response(response, 200)
        self.assertIsInstance(_mapped_remote_error(caught.exception), ServiceError)
        for status in (429, 503):
            clock = Clock()
            stream = Mock()
            stream.read.side_effect = ConnectionResetError()
            failure = HTTPError(
                "https://example.invalid", status, "busy", {"Retry-After": "5"}, stream
            )
            with (
                patch.object(
                    backend, "urlopen", side_effect=[failure, failure]
                ) as send,
                patch("time.monotonic", clock.monotonic),
                patch("time.sleep", clock.sleep),
                self.assertRaises(ServiceError),
            ):
                BackendClient(api_key="dfx_test", max_retries=1).json(
                    "GET", "/sdk/entitlements/"
                )
            self.assertEqual((clock.value, send.call_count), (5, 2))

    def test_connection_reset_while_reading_is_a_retryable_network_error(self):
        for error in (ConnectionResetError(), OSError("tls")):
            with self.assertRaises(ServiceError) as caught:
                _read_response(_Body(error), 200)
            self.assertEqual(caught.exception.code, "network_error")
            self.assertTrue(caught.exception.retryable)

    def test_timeout_while_reading_is_a_kuma_timeout(self):
        with self.assertRaises(KumaTimeoutError) as caught:
            _read_response(_Body(TimeoutError()), 503)
        self.assertEqual(caught.exception.code, "network_timeout")

    def test_malformed_success_body_is_not_reported_as_invalid_request(self):
        error = _mapped_remote_error(
            _RemoteError(
                200, {"error": {"code": "invalid_response", "retryable": False}}
            )
        )
        self.assertNotIsInstance(error, ValidationError)
        self.assertIsInstance(error, ServiceError)

    def test_rate_limit_retry_waits_for_retry_after(self):
        clock = Clock()
        transport = Mock(
            side_effect=[
                _RemoteError(
                    429,
                    {"error": {"code": "rate_limited", "retryable": True}},
                    retry_after=5,
                ),
                {"ok": True},
            ]
        )
        client = BackendClient(api_key="dfx_test", max_retries=1, transport=transport)
        with patch("time.monotonic", clock.monotonic), patch("time.sleep", clock.sleep):
            self.assertEqual(client.json("GET", "/sdk/entitlements/"), {"ok": True})
        self.assertEqual(clock.value, 5)


class EvidenceFixes(unittest.TestCase):
    def test_span_with_out_of_window_parent_keeps_its_subtree(self):
        spans = [
            {"trace_id": "t", "span_id": "a", "parent_span_id": "outer"},
            {"trace_id": "t", "span_id": "b", "parent_span_id": "a"},
            {"trace_id": "t", "span_id": "c", "parent_span_id": None},
        ]
        kept, orphans = _topology_closed(spans)
        self.assertEqual(kept, spans)
        self.assertEqual(orphans, 1)

    def test_log_rewritten_in_place_and_grown_starts_a_new_segment(self):
        tracker = LogTracker.__new__(LogTracker)
        old = b"x" * 1000
        tracker._states = {
            "app.log": LogState(
                device=1,
                inode=2,
                offset=1000,
                last_size=1000,
                prefix_sha256=hashlib.sha256(old).hexdigest(),
                segment_no=0,
            )
        }
        appended = (old + b"tail")[:4096]
        self.assertEqual(
            tracker._segment_position(
                "app.log", device=1, inode=2, size=1004, prefix=appended
            ),
            (0, 1000),
        )
        rewritten = (b"y" * 5000)[:4096]
        self.assertEqual(
            tracker._segment_position(
                "app.log", device=1, inode=2, size=5000, prefix=rewritten
            ),
            (1, 0),
        )

    def test_timestamp_only_changes_are_not_file_changes(self):
        def entry(kind, mtime, digest="d"):
            return SnapshotEntry(
                path="p",
                file_type=kind,
                mode=0o644,
                size=1,
                mtime_ns=mtime,
                device=1,
                inode=1,
                sha256=None if kind == "directory" else digest,
                hash_complete=kind != "directory",
            )

        self.assertFalse(_changed(entry("directory", 1), entry("directory", 2)))
        self.assertFalse(_changed(entry("file", 1), entry("file", 2)))
        self.assertTrue(_changed(entry("file", 1), entry("file", 2, digest="e")))

    def test_regular_file_named_like_an_excluded_directory_is_observed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "build").write_text("artifact", encoding="utf-8")
            (root / "dist").mkdir()
            (root / "dist" / "bundle.js").write_text("x", encoding="utf-8")
            names = {Path(p).name for p in Snapshotter(root).capture().entries}
        self.assertIn("build", names)
        self.assertNotIn("bundle.js", names)

    def test_observation_size_cache_tracks_removals(self):
        from kuma.evidence.trace import TraceEvidenceLimits

        buffer = ObservationBuffer(limits=TraceEvidenceLimits())
        for index in range(4):
            span = {
                "trace_id": "a" * 32,
                "span_id": f"{index:016x}",
                "parent_span_id": None if index == 0 else "0" * 16,
                "status": "ok",
                "kind": "internal",
                "duration_nano": index,
                "attributes": {"text": "é" * index},
                "name": "n",
            }
            buffer.spans.append(span)
            buffer._sizes[buffer._identity(span)] = json_size(span)
            buffer._span_bytes += json_size(span)
        buffer._remove_low_priority()
        self.assertEqual(buffer._content_size(), json_size(buffer.spans))

    def test_gitignore_line_endings_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".gitignore").write_bytes(b"node_modules/\r\n*.log\r\n")
            ensure_repo_runtime_directory(root)
            self.assertEqual(
                (root / ".gitignore").read_bytes(),
                b"node_modules/\r\n*.log\r\n/.kuma/\r\n",
            )


class PrivacyFixes(unittest.TestCase):
    def test_camel_diff_and_keyword_references(self):
        from kuma.repository.privacy import redact_sensitive_text, scan_sensitive_text

        for key in ("myDbPassword", "privateKey", "awsSecretAccessKey"):
            for template in ("+{}=exampleValue123", '+  "{}": "exampleValue123"'):
                text = template.format(key)
                self.assertTrue(scan_sensitive_text(text, location="file_diff"))
                self.assertNotIn("exampleValue123", redact_sensitive_text(text))
        for ref in ("settings.user", "hunter2", "not_secret"):
            self.assertTrue(scan_sensitive_text("password=" + ref + ",", location="t"))
        self.assertFalse(scan_sensitive_text("password=cfg.apiKey,", location="t"))

    def test_common_credential_key_spellings_are_recognized(self):
        for key in (
            "clientSecret",
            "dbPassword",
            "privateKey",
            "idToken",
            "secret_key",
            "SECRET_KEY",
            "passphrase",
        ):
            self.assertTrue(_credential_value(key, "value"), key)

    def test_ordinary_keys_are_not_credentials(self):
        for key in ("tokenCount", "max_tokens", "input_tokens", "author", "keyboard"):
            self.assertFalse(_credential_value(key, "value"), key)


class CaptureFixes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.repo, self.saved = self.root / "repo", self.root / "saved"
        self.repo.mkdir()
        self.saved.mkdir()
        # Create the event loop first: on Windows it opens a local socket pair.
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.addCleanup(patch.stopall)
        patch("socket.socket.connect", side_effect=AssertionError("No network")).start()

    def scope(self):
        return capture(
            "Synthetic task",
            repo_path=self.repo,
            storage_path=self.saved,
            auto_upload=False,
        )

    def test_owned_anthropic_hook_ignores_builtin_client_spans(self):
        from types import SimpleNamespace

        capture_module = importlib.import_module("kuma.capture")
        from kuma.capture_backend import ANTHROPIC_NATIVE_SCOPE

        owned = (None, {"framework": "anthropic", "status": "kuma_enabled"})
        with (
            patch.object(capture_module, "capture_instrumentation", return_value=owned),
            self.scope() as session,
        ):
            observation = session._observation
            native = SimpleNamespace(
                instrumentation_scope=SimpleNamespace(name=ANTHROPIC_NATIVE_SCOPE)
            )
            observation._start(native)
            self.assertEqual(observation._pending, set())
        self.assertEqual(observation._duplicate_scopes, {ANTHROPIC_NATIVE_SCOPE})
        with self.scope() as plain:
            self.assertEqual(plain._observation._duplicate_scopes, frozenset())

    def test_compatible_nested_capture_preserves_outer_upload_choice(self):
        with patch.dict(os.environ, {"KUMA_CAPTURE_PERSIST": "upload_or_local"}):

            @capture("inner")
            def inner():
                return 42

            with self.scope() as outer:
                self.assertEqual(inner(), 42)
                self.assertIs(outer._auto_upload, False)

    def test_nested_policy_precedes_execution(self):
        reached = []

        @capture("private", mask_spans=Mock())
        def masked():
            reached.append(True)

        @capture("private", persist="local")
        async def local():
            reached.append(False)

        with capture(
            "outer", repo_path=self.repo, storage_path=self.saved, auto_upload=True
        ) as outer:
            with self.assertRaises(ConfigurationError):
                masked()
            self.loop.run_until_complete(local())
            self.assertIs(outer._auto_upload, False)
        self.assertEqual(reached, [False])

    def test_nested_and_recursive_decorated_calls_join_the_outer_capture(self):
        template = self.scope()

        @template
        def countdown(value):
            return 0 if value == 0 else countdown(value - 1) + 1

        self.assertEqual(countdown(3), 3)
        rows = list_captures(repo_path=self.repo, storage_path=self.saved)
        self.assertEqual(len(rows), 1)

    def test_nested_async_decorated_calls_join_the_outer_capture(self):
        template = self.scope()

        @template
        async def countdown(value):
            return 0 if value == 0 else await countdown(value - 1) + 1

        self.assertEqual(self.loop.run_until_complete(countdown(2)), 2)
        rows = list_captures(repo_path=self.repo, storage_path=self.saved)
        self.assertEqual(len(rows), 1)

    def test_local_veto_set_after_decoration_is_honored(self):
        template = capture(
            "Synthetic task",
            repo_path=self.repo,
            storage_path=self.saved,
            auto_upload=True,
        )
        with patch.dict(os.environ, {"KUMA_CAPTURE_PERSIST": "local"}):
            session = template._fresh(redact_sensitive=False)
        self.assertFalse(session._auto_upload)

    def test_one_corrupt_capture_does_not_hide_the_others(self):
        template = self.scope()

        @template
        def run():
            return "ok"

        run()
        (saved,) = self.saved.rglob("cap_*.json")
        (saved.parent / ("cap_" + "0" * 32 + ".json")).write_text("{", encoding="utf-8")
        rows = list_captures(repo_path=self.repo, storage_path=self.saved)
        statuses = sorted(row["capture_status"] for row in rows)
        self.assertEqual(len(rows), 2)
        self.assertIn("unreadable", statuses)


class ContractFixes(unittest.TestCase):
    def test_frozen_schema_and_input_are_valid_json_schema(self):
        schema = MappingProxyType(
            {
                "type": "object",
                "required": ("q",),
                "properties": MappingProxyType(
                    {"q": MappingProxyType({"type": "string"})}
                ),
            }
        )
        validate_schema(schema)
        validate_structured_input(MappingProxyType({"q": "x"}), schema)
        with self.assertRaises(ValidationError):
            validate_structured_input({"q": 1}, schema)

    def test_non_string_schema_version_is_a_validation_error(self):
        for value in (1, None, "defuzex.report.v²"):
            with self.assertRaises(ValidationError):
                _require_schema_version(value, "report")

    def test_deeply_nested_json_file_is_a_validation_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tools.json"
            path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
            with self.assertRaises(ValidationError):
                _read_json_file(path)

    def test_file_readers_enforce_container_limit_before_recursive_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "schema.json"
            for reader, code in (
                (_read_json_file, "tool_capabilities_invalid"),
                (_load_schema_file, "schema_invalid"),
            ):
                for depth in (256, 257):
                    path.write_text(
                        '{"x":' * depth + "0" + "}" * depth, encoding="utf-8"
                    )
                    if depth == 256:
                        reader(path)
                    else:
                        with self.assertRaises(ValidationError) as error:
                            reader(path)
                        self.assertEqual(error.exception.code, code)

    def test_legacy_client_errors_keep_stable_code_and_class(self):
        quota = LimitExceededError("Quota.", code="quota_exhausted", retryable=False)
        legacy = KumaRateLimitError.wrapping(429, quota)
        self.assertIsInstance(legacy, LimitExceededError)
        self.assertEqual(legacy.code, "quota_exhausted")
        self.assertFalse(legacy.retryable)
        denied = KumaPermissionError.wrapping(403, PermissionDeniedError("No."))
        self.assertIsInstance(denied, PermissionDeniedError)


class _Upload:
    def __init__(self, run_id, key):
        self.run_id = run_id
        self.idempotency_key = key
        self.metadata = {}


class JudgeBatchFixes(unittest.TestCase):
    def test_one_malformed_item_does_not_discard_the_batch(self):
        upload = _Upload("run-1", "k1")
        result = official_judge._isolated_batch_result(
            upload, {"client_item_id": "run-1", "ok": True}
        )
        self.assertIsNone(result.report)
        self.assertIsInstance(result.error, ProviderError)

    def test_uncorrelated_item_still_fails_the_batch(self):
        with self.assertRaises(ProviderError):
            official_judge._isolated_batch_result(
                _Upload("run-1", "k1"), {"client_item_id": "other", "ok": True}
            )

    def test_batch_key_is_stable_for_the_same_items(self):
        first = [_Upload("a", "k1"), _Upload("b", "k2")]
        again = [_Upload("a", "k1"), _Upload("b", "k2")]
        other = [_Upload("a", "k1"), _Upload("b", "k3")]
        key = official_judge._batch_idempotency_key(first)
        self.assertEqual(key, official_judge._batch_idempotency_key(again))
        self.assertNotEqual(key, official_judge._batch_idempotency_key(other))
        self.assertLessEqual(len(key), 255)


class ExperimentFixes(unittest.TestCase):
    def _client(self, evaluate):
        from kuma.trajectory_client import TrajectoryClient

        client = TrajectoryClient.__new__(TrajectoryClient)
        owner = "a" * 64
        traces = [f"{owner}.traces.{index:064x}" for index in range(5)]
        dataset = {"payload": {"trace_ids": traces}}
        client.request = Mock(return_value=dataset)
        client.evaluate = evaluate
        return client

    def test_invalid_budget_raises_before_any_review(self):
        evaluate = Mock()
        client = self._client(evaluate)
        with self.assertRaises(ValidationError):
            client.run_experiment(
                "exp",
                "ds_1",
                idempotency_key="experiment-key",
                limits={"decisions": 99},
            )
        evaluate.assert_not_called()

    def test_partial_success_survives_account_failure(self):
        first = {"id": "first"}
        for failure in (
            AuthenticationError("bad"),
            LimitExceededError("empty", code="quota_exhausted"),
        ):
            client = self._client(Mock(side_effect=[first, failure]))
            result = client.run_experiment(
                "exp", "ds_1", idempotency_key="experiment-key"
            )
            self.assertEqual(client.evaluate.call_count, 2)
            self.assertEqual(client.request.call_count, 1)
            self.assertIsNone(result["experiment"])
            self.assertEqual(result["reviews"], [first])
            self.assertEqual(len(result["errors"]), 4)

    def test_account_failure_stops_further_requests(self):
        evaluate = Mock(side_effect=AuthenticationError("bad", code="invalid_api_key"))
        client = self._client(evaluate)
        result = client.run_experiment("exp", "ds_1", idempotency_key="experiment-key")
        self.assertEqual(evaluate.call_count, 1)
        self.assertEqual(len(result["errors"]), 5)
        self.assertIsNone(result["experiment"])


class _FakeStore:
    def __init__(self, profile, secret):
        self.profile = profile
        self._secret = secret
        self.removed = []

    def load(self):
        return self.profile

    def save(self, value, _previous):
        self.profile = value
        return value

    def secret(self, _grant):
        if self._secret is None:
            raise MissingSecret("missing", code="login_storage_unavailable")
        return self._secret

    def remove_secret(self, grant):
        self.removed.append(grant)


class LoginFixes(unittest.TestCase):
    def _logout(self, store, request):
        import importlib

        login = importlib.import_module("kuma.login")

        with (
            patch.object(
                login, "LoginStore", side_effect=[store, _FakeStore(None, None)]
            ),
            patch.object(login.wire, "request", request),
        ):
            return login.logout()

    def test_missing_entry_and_vault_outage_are_distinct(self):
        from kuma import _login_store as storage

        vault = Mock()
        vault.get_password.return_value = None
        vault.delete_password.side_effect = RuntimeError("missing")
        actual = storage.LoginStore.__new__(storage.LoginStore)
        store = _FakeStore(
            {"state": "active", "grant_id": "00000000-0000-4000-8000-000000000001"},
            None,
        )
        store.secret = actual.secret
        store.remove_secret = actual.remove_secret
        with patch.object(storage, "vault", return_value=vault):
            self.assertEqual(
                self._logout(store, Mock()),
                {"status": "removed", "server_revoked": False},
            )
            store.profile["state"] = "active"
            vault.get_password.side_effect = OSError("unavailable")
            with self.assertRaises(ConfigurationError):
                self._logout(store, Mock())
            self.assertEqual(store.profile["state"], "disabled")
            vault.delete_password.assert_not_called()

    def test_replacement_keeps_old_secret_on_unknown_outcome(self):
        login = importlib.import_module("kuma.login")
        store = _FakeStore(None, {"api_key": "old"})
        with (
            patch.object(
                login.wire, "request", side_effect=ProviderError("unavailable")
            ),
            self.assertRaises(ProviderError),
        ):
            login._release_replaced_key(store, "old")
        self.assertFalse(store.removed)

    def test_logout_with_expired_key_still_removes_it_locally(self):
        store = _FakeStore(
            {"state": "active", "grant_id": "g1"}, {"verifier": None, "api_key": "k"}
        )
        request = Mock(side_effect=AuthenticationError("401", code="unauthorized"))
        result = self._logout(store, request)
        self.assertEqual(result, {"status": "removed", "server_revoked": False})
        self.assertEqual(store.removed, ["g1"])
        self.assertEqual(store.profile["state"], "removed")

    def test_logout_with_missing_vault_entry_still_removes_locally(self):
        store = _FakeStore({"state": "active", "grant_id": "g1"}, None)
        request = Mock()
        result = self._logout(store, request)
        request.assert_not_called()
        self.assertEqual(result["status"], "removed")

    def test_logout_keeps_failing_on_network_errors(self):
        store = _FakeStore(
            {"state": "active", "grant_id": "g1"}, {"verifier": None, "api_key": "k"}
        )
        request = Mock(side_effect=ProviderError("down", code="login_unavailable"))
        with self.assertRaises(ProviderError):
            self._logout(store, request)
        self.assertEqual(store.removed, [])
        self.assertEqual(store.profile["state"], "disabled")

    def test_replacement_resumes_without_issuing_a_second_key(self):
        login = importlib.import_module("kuma.login")
        old = _FakeStore(
            dict(grant_id="old", state="active", enabled=True), dict(api_key="old-key")
        )
        profile = dict(
            grant_id="new",
            state="active",
            credential_sha256=login.fingerprint("new-key"),
        )
        pending = _FakeStore(profile, dict(api_key="new-key"))
        pending.put_secret = Mock()
        with (
            patch.object(login, "LoginStore", return_value=old),
            patch.object(login, "_public_status", return_value={}),
            patch.object(
                login.wire,
                "request",
                side_effect=[
                    ProviderError("unavailable"),
                    (200, {"status": "revoked"}),
                ],
            ) as request,
        ):
            with self.assertRaises(ProviderError):
                login._activate(pending, profile)
            self.assertEqual(old.profile["state"], "disabled")
            self.assertFalse(old.removed)
            self.assertEqual(pending.profile["state"], "active")
            login._activate(pending, profile)
            self.assertEqual(old.profile["grant_id"], "new")
            self.assertEqual(old.removed, ["old"])
            self.assertEqual(pending.profile["state"], "removed")
            self.assertEqual(
                [call.args[0] for call in request.call_args_list], ["logout", "logout"]
            )

    def test_renewal_releases_the_replaced_key(self):
        import importlib

        login = importlib.import_module("kuma.login")

        store = _FakeStore(None, {"verifier": None, "api_key": "old"})
        request = Mock(return_value=(200, {"status": "revoked"}))
        with patch.object(login.wire, "request", request):
            login._release_replaced_key(store, "old-grant")
        request.assert_called_once_with("logout", {}, api_key="old")
        self.assertEqual(store.removed, ["old-grant"])


class _FakeWorkspace:
    """Record review starts and fail the wait like a stored failed operation."""

    def __init__(self, fail: bool = True):
        self.keys: list[str] = []
        self.fail = fail

    def start_review(self, trace_id, *, idempotency_key, **_options):
        self.keys.append(idempotency_key)
        return {"operation_id": "00000000-0000-4000-8000-000000000001"}

    def wait_review(self, identity, **_options):
        error = ProviderError("The review failed", code="judge_failed")
        error._operation_failed = True
        raise error


class _FakeClient:
    timeout = 5

    def __init__(self, workspace):
        self.workspace = workspace

    def trajectory(self, timeout):
        return self.workspace


def _review_options(**overrides):
    options = {
        "requirements": None,
        "idempotency_key": None,
        "limits": None,
        "wait_timeout": 5,
        "accept_media_omission": True,
        "redact_sensitive": True,
        "repo_path": ".",
        "storage_path": None,
        "expected_trace_id": None,
        "retry": False,
    }
    options.update(overrides)
    return options


class FollowUpFixes(unittest.TestCase):
    """Second round: items first listed as not fixed in the review."""

    def test_file_evidence_uses_repository_relative_paths(self):
        from kuma.evidence.tracking.diff import compare_snapshots

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("x=1\n", encoding="utf-8")
            before = Snapshotter(root).capture()
            (root / "src" / "a.py").write_text("x=2\n", encoding="utf-8")
            after = Snapshotter(root).capture()
            self.assertEqual(sorted(after.entries), ["src", "src/a.py"])
            result = compare_snapshots(before, after, scope="local", upload_diff=True)
        paths = [change.path for change in result.evidence.changes]
        self.assertEqual(paths, ["src/a.py"])
        self.assertNotIn(directory, repr(result.evidence))
        self.assertTrue(result.local_diffs["src/a.py"].startswith("--- src/a.py"))

    def test_snapshot_reasons_drop_host_and_sensitive_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshotter = Snapshotter(Path(directory))
            root = str(Path(directory).resolve())
            self.assertEqual(
                snapshotter._relative_reason(
                    f"read_failed:{root}{os.sep}src{os.sep}a.py"
                ),
                "read_failed:src/a.py",
            )
            self.assertEqual(
                snapshotter._relative_reason(f"read_failed:{root}{os.sep}.env"),
                "read_failed",
            )
            self.assertEqual(
                snapshotter._relative_reason("read_failed:/elsewhere/x"), "read_failed"
            )

    def test_nested_details_and_serialization_are_detached(self):
        import pickle

        from kuma.errors import KumaError

        data = {"nested": [{"a": 1}]}
        value = KumaError("demo", details=data).details
        original = hash(value)
        data["nested"].clear()
        value.__reduce__()[1][0].clear()
        self.assertEqual(value["nested"][0]["a"], 1)
        with self.assertRaises(TypeError):
            value["nested"][0]["a"] = 3
        self.assertEqual(hash(pickle.loads(pickle.dumps(value))), original)

    def test_frozen_public_values_hash_copy_and_pickle(self):
        import copy
        import dataclasses
        import pickle

        from kuma.contracts import TestReport

        report = TestReport(
            "rep_1",
            "run_1",
            "issue",
            issues=({"severity": "high", "tags": ["a"]},),
            extensions={"k": {"n": [1, 2]}},
        )
        self.assertEqual(hash(report), hash(copy.deepcopy(report)))
        self.assertEqual(pickle.loads(pickle.dumps(report)), report)
        self.assertEqual(len({report, copy.deepcopy(report)}), 1)
        self.assertEqual(report.extensions, {"k": {"n": (1, 2)}})
        dataclasses.asdict(report)
        with self.assertRaises(TypeError):
            report.extensions["z"] = 1
        error = pickle.loads(
            pickle.dumps(ProviderError("x", code="c", details={"a": 1}))
        )
        self.assertEqual((error.code, dict(error.details)), ("c", {"a": 1}))

    def test_privacy_rules_are_general_not_test_specific(self):
        from kuma.repository.privacy import scan_sensitive_text

        allowed = [
            "password=db_password,",
            "    token = settings.api_token,",
            'key_file = Path(base_dir) / "keys" / "server.pem"',
            "tokenCount=12",
            "maxTokens: 4096",
            'pem = ("-----BEGIN RSA PRIVATE KEY-----\\n" + "\\n".join(body)'
            ' + "\\n-----END RSA PRIVATE KEY-----\\n")',
        ]
        flagged = [
            "password = hunter2,",
            "tampered_token = 'abcdEFGH1234zzzz'",
            "dbPassword=s3cr3tValue",
        ]
        for text in allowed:
            self.assertEqual(scan_sensitive_text(text, location="t"), (), text)
        for text in flagged:
            self.assertTrue(scan_sensitive_text(text, location="t"), text)

    def test_retry_after_lost_acceptance_reuses_the_same_identity(self):
        from kuma._review import perform_review

        workspace = _FakeWorkspace()
        client = _FakeClient(workspace)
        trace = f"{'a' * 64}.traces.{1:064x}"
        accepted = set()

        def lost(trace_id, *, idempotency_key, **kwargs):
            accepted.add(idempotency_key)
            raise KumaTimeoutError("response lost")

        workspace.start_review = lost
        for retry in (True, True):
            with self.assertRaises(KumaTimeoutError):
                perform_review(client, trace, **_review_options(retry=retry))
        self.assertEqual(len(accepted), 1)

    def test_review_retry_uses_a_new_key_only_when_asked(self):
        from kuma._review import perform_review

        trace = f"{'a' * 64}.traces.{1:064x}"
        workspace = _FakeWorkspace()
        client = _FakeClient(workspace)
        for retry in (False, False, True, True):
            with self.assertRaises(ProviderError) as caught:
                perform_review(client, trace, **_review_options(retry=retry))
            self.assertEqual(caught.exception.details["retry_available"], not retry)
        self.assertEqual(workspace.keys[0], workspace.keys[1])
        self.assertNotEqual(workspace.keys[0], workspace.keys[2])
        self.assertIn("--retry", str(caught.exception))
        self.assertEqual(workspace.keys[2], workspace.keys[3])
        self.assertFalse(caught.exception.details["retry_available"])
        with self.assertRaises(ValidationError):
            perform_review(
                client,
                trace,
                **_review_options(retry=True, idempotency_key="manual-key-1"),
            )
        with self.assertRaises(ValidationError):
            perform_review(client, trace, **_review_options(retry="yes"))

    def test_mask_callback_interrupt_propagates(self):
        from kuma import mask

        def interrupt(*, params):
            raise KeyboardInterrupt

        def broken(*, params):
            raise ValueError("bad")

        with patch.object(mask, "_snapshots", return_value=object()):
            with self.assertRaises(KeyboardInterrupt):
                mask.run_mask_spans({}, interrupt, None)
            with self.assertRaises(ConfigurationError):
                mask.run_mask_spans({}, broken, None)

    def test_pass_that_contradicts_itself_is_flagged(self):
        import warnings

        from kuma.providers._official_judgment import normalize_official_judgment

        response = {
            "judgment_id": "j1",
            "status": "pass",
            "issues": [{"issue_id": "i1", "severity": "high", "message": "broken"}],
            "step_results": [{"step_id": "s1", "verdict": "issue", "issues": []}],
        }
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = normalize_official_judgment(response)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(
            result["extensions"]["verdict_conflicts"], ["issues_reported", "step_issue"]
        )
        self.assertTrue(any(w.category is RuntimeWarning for w in caught))
        clean = normalize_official_judgment(
            {"judgment_id": "j2", "status": "pass", "issues": [], "step_results": []}
        )
        self.assertNotIn("verdict_conflicts", clean["extensions"])


try:
    import opentelemetry.proto.collector.trace.v1.trace_service_pb2  # noqa: F401

    _HAS_OTLP = True
except ImportError:
    _HAS_OTLP = False


@unittest.skipUnless(_HAS_OTLP, "requires kuma-defuzex[otlp]")
class OtlpReceiverFixes(unittest.TestCase):
    def test_busy_port_is_a_configuration_error(self):
        from kuma.otlp import OtlpTraceReceiver

        with OtlpTraceReceiver() as first:
            port = first._server.server_port
            with self.assertRaises(ConfigurationError) as caught:
                OtlpTraceReceiver(port=port).__enter__()
        self.assertEqual(caught.exception.code, "otlp_port_unavailable")

    def test_idle_connections_do_not_block_requests(self):
        import http.client
        import socket
        import time

        from kuma.otlp import OtlpTraceReceiver

        with OtlpTraceReceiver() as receiver:
            port = receiver._server.server_port
            idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(4)]
            try:
                started = time.monotonic()
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                connection.request("POST", "/v1/traces", body=b"")
                status = connection.getresponse().status
                elapsed = time.monotonic() - started
                connection.close()
            finally:
                for sock in idle:
                    sock.close()
        self.assertEqual(status, 401)
        self.assertLess(elapsed, 1.5)


class ObservationBudgetTests(unittest.TestCase):
    """Public local regressions for observation-only budget prioritization."""

    def capture(self, *, budget=4096, body=160, state=9000):
        """Run real ended spans with a late root and deterministic local bodies."""
        if os.environ.get("KUMA_RUN_INSTRUMENTATION_TESTS") != "1":
            self.skipTest(
                "set KUMA_RUN_INSTRUMENTATION_TESTS=1 for optional OTel capture"
            )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider

        from kuma import observe
        from kuma.evidence.trace import TraceEvidenceLimits

        provider = TracerProvider(resource=Resource({}), shutdown_on_exit=False)
        try:
            tracer = provider.get_tracer("budget-regression")
            with (
                observe(
                    tracer_provider=provider,
                    limits=TraceEvidenceLimits(max_total_bytes=budget),
                ) as session,
                tracer.start_as_current_span(
                    "root", attributes={"input.value": "x" * state}
                ),
                tracer.start_as_current_span(
                    "model",
                    attributes={
                        "gen_ai.operation.name": "chat",
                        "gen_ai.request.model": "synthetic",
                        "input.value": "a" * body,
                        "output.value": "b" * body,
                    },
                ),
            ):
                pass
            return session.export()
        finally:
            provider.shutdown()

    def test_late_root_preserves_messages(self):
        doc = self.capture()
        model = next(s for s in doc["spans"] if "model_content" in s)
        self.assertEqual(model["model_content"]["input"]["status"], "present")
        self.assertEqual(model["model_content"]["output"]["status"], "present")
        self.assertIn("trace_attribute_filtered", doc["reasons"])

    def test_full_raw_envelope_bound(self):
        from kuma.evidence.trace_mapping import json_size

        for budget in (2048, 4096, 8192):
            with self.subTest(budget=budget):
                doc = self.capture(budget=budget, body=1500)
                self.assertEqual(doc["content_privacy"], "raw")
                self.assertLessEqual(json_size(doc), budget)

    def test_small_unchanged(self):
        doc = self.capture(state=10)
        self.assertEqual(doc["capture_status"], "complete")
        self.assertEqual(doc["reasons"], [])

    def test_warning_error_does_not_replace_execution(self):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            doc = self.capture(body=2000)
        self.assertIn("trace_model_content_size_limit", doc["reasons"])

    def test_tool_loss_warns_without_payload(self):
        import warnings

        from kuma import observe, tool
        from kuma.evidence.trace import TraceEvidenceLimits

        @tool
        def lookup():
            return "private-synthetic" * 1000

        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter("always")
            with observe(limits=TraceEvidenceLimits(max_total_bytes=2048)) as session:
                lookup()
        doc = session.export()
        self.assertEqual(len(doc["spans"]), 1)
        self.assertEqual(doc["spans"][0]["tool_content_status"]["result"], "size_limit")
        self.assertIn("trace_tool_content_size_limit", doc["reasons"])
        messages = [
            str(item.message) for item in notices if item.category is RuntimeWarning
        ]
        self.assertEqual(len(messages), 1)
        self.assertNotIn("private-synthetic", messages[0])

    def test_legacy_redactor_stays_local(self):
        from kuma.evidence.observation_capture import _redact_observed_span

        for attrs in ({}, {"gen_ai.tool.call.arguments": {"email": "a@example.test"}}):
            span = {
                "attributes": attrs,
                "model_content": {
                    "input": {"status": "present", "value": "a@example.test"}
                },
                "tool_content_status": {"arguments": "present"},
            }
            safe, reasons = _redact_observed_span(span)
            self.assertIn("trace_model_content_redacted", reasons)
            self.assertNotIn("a@example.test", str(safe))
            self.assertIn("a@example.test", str(span))
        safe = {"attributes": {}, "name": "ordinary"}
        self.assertEqual(_redact_observed_span(safe), (safe, set()))

    def test_alias_omission_and_cached_bytes(self):
        from kuma.evidence.observation_capture import ObservationBuffer
        from kuma.evidence.trace import TraceEvidenceLimits
        from kuma.evidence.trace_mapping import json_size

        doc = self.capture(state=10)
        span = next(s for s in doc["spans"] if "model_content" in s)
        # Exercise a source alias on a detached normalized boundary, not user OTel data.
        span["attributes"]["input.value"] = span["model_content"]["input"]["value"]
        buffer = ObservationBuffer(TraceEvidenceLimits(), redact_sensitive=False)
        buffer.spans.append(span)
        buffer._sizes[buffer._identity(span)] = json_size(span)
        buffer._span_bytes = json_size(span)
        buffer._omit(next(c for c in buffer._candidates() if c[2] == "model"))
        self.assertNotIn("input.value", span["attributes"])
        self.assertEqual(buffer._content_size(), json_size(buffer.spans))
        self.assertIn("trace_attribute_filtered", buffer.reasons)

    def test_many_local_tools_and_exact_counts(self):
        from kuma import observe, tool
        from kuma.evidence.trace import TraceEvidenceLimits
        from kuma.evidence.trace_mapping import json_size

        @tool
        def lookup(index):
            return index

        with observe(limits=TraceEvidenceLimits(max_total_bytes=8192)) as session:
            for index in range(100):
                lookup(index)
        doc = session.export()
        self.assertEqual(doc["capture_summary"]["observed_spans"], 100)
        self.assertEqual(doc["capture_summary"]["retained_spans"], len(doc["spans"]))
        self.assertLessEqual(json_size(doc), 8192)

    def test_tool_alias_candidate_is_not_counted_twice(self):
        from kuma import observe, tool
        from kuma.evidence.observation_capture import ObservationBuffer
        from kuma.evidence.trace import TraceEvidenceLimits
        from kuma.evidence.trace_mapping import json_size

        @tool
        def lookup():
            return "result"

        with observe() as session:
            lookup()
        span = session.export()["spans"][0]
        span["attributes"]["output.value"] = "result"
        buffer = ObservationBuffer(TraceEvidenceLimits(), redact_sensitive=False)
        buffer.spans.append(span)
        buffer._sizes[buffer._identity(span)] = json_size(span)
        buffer._span_bytes = json_size(span)
        candidates = buffer._candidates()
        buffer._omit(next(c for c in candidates if c[2:] == ("tool", "result")))
        fields = buffer.fields
        buffer._omit(next(c for c in candidates if c[2:] == ("state", "output.value")))
        self.assertEqual(buffer.fields, fields)
        self.assertEqual(buffer._content_size(), json_size(buffer.spans))

    def test_review_preparation_headroom(self):
        from kuma.trajectory_capture import prepare_observation
        from kuma.trajectory_requirements import requirements_template

        rules = requirements_template()
        rules.update(
            name="Local graph", version="1", objective="Inspect recorded calls."
        )
        rules["success_criteria"] = [
            {
                "id": "calls",
                "description": "Inspect the recorded calls.",
                "priority": "required",
                "evidence_expected": ["Recorded model input and output"],
            }
        ]
        doc = self.capture(budget=3 * 1024 * 1024, state=910000)
        prepared = prepare_observation(doc, rules)
        self.assertTrue(prepared["bundle"]["events"])

    @unittest.skipUnless(
        os.environ.get("KUMA_RUN_INSTRUMENTATION_TESTS") == "1",
        "requires optional capture instrumentation",
    )
    def test_pressure_work_is_bounded_and_keeps_small_boundaries(self):
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider

        from kuma import observe
        from kuma.evidence import observation_capture as buffers
        from kuma.evidence.trace import TraceEvidenceLimits

        provider = TracerProvider(resource=Resource({}), shutdown_on_exit=False)
        self.addCleanup(provider.shutdown)
        tracer = provider.get_tracer("pressure")
        with observe(
            tracer_provider=provider, limits=TraceEvidenceLimits(max_total_bytes=128000)
        ) as session:
            for _ in range(32):
                with tracer.start_as_current_span(
                    "node", attributes={f"f_{i}": "m" * 68 for i in range(32)}
                ):
                    pass
            with tracer.start_as_current_span(
                "chat",
                attributes={
                    "gen_ai.operation.name": "chat",
                    "input.value": "small input",
                    "output.value": "small output",
                },
            ):
                pass
            with patch.object(
                buffers, "json_size", wraps=buffers.json_size
            ) as measured:
                for i in range(2):
                    with tracer.start_as_current_span(
                        "lookup",
                        attributes={
                            "gen_ai.operation.name": "execute_tool",
                            "gen_ai.tool.name": "lookup",
                            "gen_ai.tool.call.id": str(i),
                            "gen_ai.tool.call.arguments": '{"i": 1}',
                            "gen_ai.tool.call.result": "result" * 16000,
                        },
                    ):
                        pass
            self.assertLess(measured.call_count, 32 * 32 * 15)
        doc = session.export()
        tools = [s for s in doc["spans"] if "tool_content_status" in s]
        models = [s for s in doc["spans"] if "model_content" in s]
        self.assertEqual(len(tools), 2)
        self.assertEqual(len(models), 1)
        self.assertTrue(
            all(s["tool_content_status"]["arguments"] == "present" for s in tools)
        )
        self.assertEqual(
            sorted(s["tool_content_status"]["result"] for s in tools),
            ["present", "size_limit"],
        )
        self.assertEqual(models[0]["model_content"]["input"]["status"], "present")


_trace_spec = importlib.util.spec_from_file_location(
    "check_trace_conformance", Path(__file__).with_name("verify_check_trace.py")
)
_trace_checks = importlib.util.module_from_spec(_trace_spec)
_trace_spec.loader.exec_module(_trace_checks)
CheckTraceTests = _trace_checks.CheckTraceTests
LocalReadTests = _trace_checks.LocalReadTests


if __name__ == "__main__":
    unittest.main()
