"""Opt-in local experiment recovery; server review identities remain authoritative."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

from ._experiment_files import ProgressFile
from .errors import KumaError, ProviderError, ValidationError
from .trajectory_wire import validate_response
from .transport.backend import _ERROR_CLASSES

SCHEMA = "kuma.experiment_progress.v1"
HASH = re.compile(r"[0-9a-f]{64}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}")
CODES = (
    frozenset(_ERROR_CLASSES)
    | frozenset(cls.default_code for cls in _ERROR_CLASSES.values())
    | {"invalid_response", "request_failed"}
)
FIELDS = {
    "schema_version",
    "binding_sha256",
    "dataset_sha256",
    "revision",
    "items",
    "experiment_id",
}
ITEM_FIELDS = {
    "trace_id",
    "initial_key",
    "request_key",
    "attempt_sha256",
    "request_sha256",
    "state",
    "review_id",
    "error_code",
}


def digest(value) -> str:
    """Hash a finite internal binding without retaining its possibly sensitive input."""
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def _invalid() -> ProviderError:
    """Return a safe closed-state error; never echo checkpoint content."""
    return ProviderError(
        "Invalid experiment progress checkpoint", code="experiment_progress_invalid"
    )


def _conflict() -> ProviderError:
    """Return an explicit identity/recovery conflict without revealing binding values."""
    return ProviderError(
        "Experiment progress does not match this operation",
        code="experiment_progress_conflict",
    )


def _identity(value, owner, kind) -> bool:
    """Check an owned public document coordinate without inferring server existence."""
    return (
        isinstance(value, str)
        and re.fullmatch(owner + r"\." + kind + r"\.[0-9a-f]{64}", value) is not None
    )


def _key(initial, attempt) -> str:
    """Keep the legacy key or derive a new explicitly selected attempt identity."""
    return (
        initial
        if attempt is None
        else "experiment-" + digest(["kuma.experiment_attempt.v1", initial, attempt])
    )


def _request_hash(plan, key) -> str:
    """Bind the exact per-trace request identity and selected key without saving its body."""
    return digest(["kuma.experiment_request.v1", plan["request_binding"], key])


class Checkpoint:
    """Validate and persist a closed metadata-only snapshot for one frozen dataset.

    Local hashes are integrity/binding checks, not authentication against a hostile
    filesystem owner. Every recovered report is read and validated from the server.
    """

    def __init__(self, store, binding, dataset_hash, owner, plans, callback):
        """Load/validate an exact snapshot or atomically prepare all original child keys."""
        self.store, self.callback = store, callback
        self.binding, self.dataset_hash, self.owner = binding, dataset_hash, owner
        self.plans = plans
        self.value = store.load()
        if self.value is None:
            self.value = {
                "schema_version": SCHEMA,
                "binding_sha256": binding,
                "dataset_sha256": dataset_hash,
                "revision": 0,
                "items": [self._new(plan) for plan in plans],
                "experiment_id": None,
            }
            self.validate(self.value)
            store.save(self.value, None)
            self.notify()
        else:
            self.validate(self.value)

    def _new(self, plan):
        """Prepare a metadata-only initial state with the unmodified legacy child key."""
        return {
            "trace_id": plan["trace_id"],
            "initial_key": plan["initial_key"],
            "request_key": plan["initial_key"],
            "attempt_sha256": None,
            "request_sha256": _request_hash(plan, plan["initial_key"]),
            "state": "pending",
            "review_id": None,
            "error_code": None,
        }

    def validate(self, value):
        """Reject unknown schema, unsafe identifiers and any inconsistent state/key binding."""
        if (
            not isinstance(value, dict)
            or set(value) != FIELDS
            or value["schema_version"] != SCHEMA
            or type(value["revision"]) is not int
            or not 0 <= value["revision"] < 2**53
            or not isinstance(value["items"], list)
            or len(value["items"]) != len(self.plans)
        ):
            raise _invalid()
        if (
            value["binding_sha256"] != self.binding
            or value["dataset_sha256"] != self.dataset_hash
        ):
            raise _conflict()
        if value["experiment_id"] is not None and not _identity(
            value["experiment_id"], self.owner, "experiments"
        ):
            raise _invalid()
        for item, plan in zip(value["items"], self.plans, strict=True):
            self._validate_item(item, plan)

    def _validate_item(self, item, plan):
        """Bind one persisted transition to its original request and safe result identity."""
        if not isinstance(item, dict) or set(item) != ITEM_FIELDS:
            raise _invalid()
        attempt = item["attempt_sha256"]
        if attempt is not None and (
            not isinstance(attempt, str) or HASH.fullmatch(attempt) is None
        ):
            raise _invalid()
        key = _key(plan["initial_key"], attempt)
        if (
            item["trace_id"] != plan["trace_id"]
            or item["initial_key"] != plan["initial_key"]
            or item["request_key"] != key
            or item["request_sha256"] != _request_hash(plan, key)
        ):
            raise _conflict()
        state = item["state"]
        if not isinstance(state, str) or state not in {
            "pending",
            "prepared",
            "completed",
            "stopped",
            "error",
        }:
            raise _invalid()
        recorded = state in {"completed", "stopped"}
        if (recorded and not _identity(item["review_id"], self.owner, "reviews")) or (
            not recorded and item["review_id"] is not None
        ):
            raise _invalid()
        if state == "error" or (state == "prepared" and item["error_code"] is not None):
            if (
                not isinstance(item["error_code"], str)
                or item["error_code"] not in CODES
            ):
                raise _invalid()
        elif item["error_code"] is not None:
            raise _invalid()

    def notify(self):
        """Invoke the caller only after durable publication, detached and outside file locks.

        Ordinary callback failures stop further work with a safe SDK error. Process
        cancellation propagates unchanged; the persisted revision remains recoverable.
        """
        if self.callback is None:
            return
        failed = False
        try:
            self.callback(copy.deepcopy(self.value))
        except Exception:
            failed = True
        if failed:
            raise ProviderError(
                "Progress callback failed; saved progress is retained",
                code="experiment_progress_callback_failed",
            )

    def update(self, index=None, **fields):
        """CAS-publish one transition before notifying; do not mutate the old snapshot on failure."""
        value = copy.deepcopy(self.value)
        target = value if index is None else value["items"][index]
        target.update(fields)
        if index is not None:
            value["experiment_id"] = None
        expected = self.value["revision"]
        value["revision"] = expected + 1
        self.validate(value)
        self.store.save(value, expected)
        self.value = value
        self.notify()

    def select_retries(self, selected):
        """Validate every selection before changing state or issuing any review request.

        Repeating the same token resumes that attempt, including a completed one.
        A different token is allowed only for a recorded failed/stopped item;
        prepared/unknown outcomes may never be silently changed to new paid work.
        """
        by_trace = {v["trace_id"]: i for i, v in enumerate(self.value["items"])}
        changes = []
        for trace, token in selected.items():
            if trace not in by_trace:
                raise _conflict()
            index = by_trace[trace]
            item = self.value["items"][index]
            attempt = digest(["kuma.experiment_attempt_token.v1", token])
            if item["attempt_sha256"] == attempt:
                continue
            if item["state"] not in {"error", "stopped"}:
                raise _conflict()
            key = _key(item["initial_key"], attempt)
            changes.append((index, attempt, key))
        for index, attempt, key in changes:
            self.update(
                index,
                attempt_sha256=attempt,
                request_key=key,
                request_sha256=_request_hash(self.plans[index], key),
                state="pending",
                review_id=None,
                error_code=None,
            )


def _read_review(client, item, *, limits, media, privacy):
    """Recover a saved review by GET with original policies and revalidate trace/hash/status.

    The existing get reader authenticates ownership and binds canonical payload to
    the returned ID/hash. Rebuilding its flattened run projection then uses the
    existing run validator rather than trusting local review IDs or body fields.
    """
    result = client.request(
        "reviews.get",
        {"id": item["review_id"]},
        accept_media_omission=media,
        redact_sensitive=privacy,
    )
    value = {key: val for key, val in result.items() if key != "payload"}
    value.update(result["payload"])
    validated = validate_response(
        {"schema_version": "kuma.trajectory_workspace.v1", "result": value},
        "reviews.run",
        {
            "trace_id": item["trace_id"],
            **({"limits": dict(limits)} if limits is not None else {}),
        },
        accept_media_omission=media,
        redact_sensitive=privacy,
    )
    if (
        validated["id"] != item["review_id"]
        or validated["review_status"] != item["state"]
    ):
        raise _conflict()
    return validated


def _run_items(client, checkpoint, *, limits, media, privacy):
    """Recover serial children; uncertain errors retain their original prepared key.

    A transport/provider error does not prove whether Judge executed. Explicit
    terminal rejection permits selecting a new attempt, but does not prove that
    no model call occurred: final artifact storage can reject after model execution.
    Cancellation escapes with the durable prepared record unchanged.
    """
    reviews, errors = [], []
    for index in range(len(checkpoint.plans)):
        item = checkpoint.value["items"][index]
        if item["state"] in {"completed", "stopped"}:
            reviews.append(
                _read_review(client, item, limits=limits, media=media, privacy=privacy)
            )
            continue
        if item["state"] == "error":
            errors.append({"trace_id": item["trace_id"], "code": item["error_code"]})
            continue
        review, failure = _execute_item(
            client, checkpoint, index, limits=limits, media=media, privacy=privacy
        )
        if failure is None:
            reviews.append(review)
        else:
            errors.append({"trace_id": item["trace_id"], "code": failure})
    return reviews, errors


def _execute_item(client, checkpoint, index, *, limits, media, privacy):
    """Persist before POST and after its outcome; never persist an exception or body."""
    item = checkpoint.value["items"][index]
    checkpoint.update(index, state="prepared", error_code=None)
    failure, state = None, "prepared"
    try:
        review = client.evaluate(
            item["trace_id"],
            idempotency_key=item["request_key"],
            limits=limits,
            accept_media_omission=media,
            redact_sensitive=privacy,
        )
    except KumaError as exc:
        failure = (
            exc.code
            if isinstance(exc.code, str) and exc.code in CODES
            else "request_failed"
        )
        # Explicit terminal rejection permits a caller-selected new attempt; a
        # final-put storage error may follow model work and does not imply zero cost.
        if failure in {
            "invalid_request",
            "invalid_api_key",
            "forbidden",
            "quota_exhausted",
            "workspace_storage_exceeded",
            "sensitive_data_blocked",
        }:
            state = "error"
    if failure is not None:
        checkpoint.update(index, state=state, error_code=failure)
        return None, failure
    checkpoint.update(index, state=review["review_status"], review_id=review["id"])
    return review, None


def run_progress(
    client,
    *,
    name,
    dataset_id,
    run_key,
    limits,
    media,
    privacy,
    path,
    callback,
    retries,
    safe,
    child_key,
    validate_review,
):
    """Coordinate opt-in durable serial recovery without changing legacy default calls.

    The checkpoint is preflighted before dataset I/O. All initial identities are
    persisted before any review POST, transitions before callbacks, and no local
    lock survives HTTP. Saved success/stopped IDs use GET only; unknown prepared
    operations reuse their original key. Bodies stay in memory, never checkpoint.
    """
    if callback is not None and not callable(callback):
        raise ValidationError(
            "on_progress must be callable", code="experiment_progress_invalid"
        )
    if retries is None:
        retries = {}
    if (
        not isinstance(retries, Mapping)
        or len(retries) > 100
        or any(
            not isinstance(k, str)
            or not isinstance(v, str)
            or TOKEN.fullmatch(v) is None
            for k, v in retries.items()
        )
    ):
        raise ValidationError(
            "Invalid explicit retry selection", code="experiment_progress_invalid"
        )
    store = ProgressFile(path)
    # Read before any HTTP so malformed/local I/O failures cannot start remote work.
    existing = store.load()
    if existing is not None and (
        set(existing) != FIELDS or existing.get("schema_version") != SCHEMA
    ):
        raise _invalid()
    dataset = client.request(
        "datasets.get", {"id": dataset_id}, redact_sensitive=privacy
    )
    traces = dataset.get("payload", {}).get("trace_ids")
    owner = dataset_id.split(".")[0]
    if (
        not isinstance(traces, list)
        or not 1 <= len(traces) <= 100
        or any(not _identity(t, owner, "traces") for t in traces)
        or len(set(traces)) != len(traces)
    ):
        raise ProviderError(
            "Invalid trajectory dataset response", code="invalid_response"
        )
    if limits is not None and not isinstance(limits, Mapping):
        raise ValidationError("Invalid trajectory review budget")
    validate_review(
        {
            "trace_id": traces[0],
            **({"limits": dict(limits)} if limits is not None else {}),
        }
    )
    normalized = safe(
        {
            "name": name,
            "dataset_id": dataset_id,
            "key": run_key,
            "limits": None if limits is None else dict(limits),
        },
        redact_sensitive=privacy,
    )
    url = urlsplit(client._backend.base_url)
    origin = urlunsplit(
        (url.scheme.lower(), url.netloc.lower(), url.path.rstrip("/"), "", "")
    )
    binding = digest(
        [
            "kuma.experiment_progress.v1",
            origin,
            hashlib.sha256(client._backend._api_key.encode()).hexdigest(),
            normalized,
            media,
            privacy,
            traces,
            dataset["content_sha256"],
        ]
    )
    plans = []
    for trace in traces:
        initial = child_key(name, dataset_id, trace, run_key, limits, media, privacy)
        plans.append(
            {
                "trace_id": trace,
                "initial_key": initial,
                "request_binding": digest(
                    [trace, normalized["limits"], media, privacy]
                ),
            }
        )
    checkpoint = Checkpoint(
        store, binding, dataset["content_sha256"], owner, plans, callback
    )
    checkpoint.select_retries(retries)
    reviews, errors = _run_items(
        client, checkpoint, limits=limits, media=media, privacy=privacy
    )
    experiment = None
    if reviews:
        experiment = client.request(
            "experiments.create",
            {
                "name": name,
                "dataset_id": dataset_id,
                "review_ids": [r["id"] for r in reviews],
            },
            accept_media_omission=media,
            redact_sensitive=privacy,
        )
        checkpoint.update(experiment_id=experiment["id"])
    return {"experiment": experiment, "reviews": reviews, "errors": errors}
