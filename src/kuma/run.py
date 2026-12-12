"""The single strict-handshake Run state machine shared by all Providers."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from ._json_values import FrozenMap, detach_json
from .contracts import (
    CaptureStatus,
    Case,
    HistoryItem,
    KumaInput,
    Submission,
    TestReport,
)
from .correlation import RUN_CONTEXT_SCHEMA, external_identifier
from .errors import (
    ConfigurationError,
    EvidenceCaptureError,
    InputProtocolError,
    KumaError,
    ProviderError,
    ValidationError,
)
from .evidence.assessment_contract import build_assessment_evidence
from .evidence.runtime import runtime_submission_id
from .evidence.runtime_actors import (
    invalid_agent_output_actor,
    invalid_runtime_actor,
    validate_agent_output_actor,
    validate_attributed_output,
    validate_runtime_actors,
)
from .evidence.tracking.evidence import EvidenceCollector, PreparedEvidence
from .providers.base import JudgeContext, JudgeProvider
from .providers.normalization import normalize_report
from .providers.official_judge import OfficialJudgeProvider
from .repository.case_artifact_io import save_case_artifact
from .repository.case_artifacts import artifact_from_case
from .repository.privacy import enforce_sensitive_policy, scan_sensitive_json
from .runtime import RuntimeSession
from .serialization import to_json
from .timeline import StageTimeline, elapsed_ms

RunState = Literal[
    "ready",
    "input_delivered",
    "submitting",
    "completed",
    "judging",
    "report_ready",
    "cancelled",
    "failed",
]
_OUTPUT_UNSET = object()


def _plain_json(value: Any) -> Any:
    """Return one detached bounded JSON graph for internal Run callers.

    Args:
        value: Candidate Input or Submission value.

    Returns:
        A mutable built-in JSON graph detached from caller-owned containers.

    Raises:
        JsonStructureError: Through :func:`detach_json` when the graph is
            unsupported, cyclic, non-finite, or deeper than 256 containers.

    Postconditions:
        Success is safe for later immutable contract construction.

    Side Effects:
        Traverses custom Mapping values locally and performs no external I/O.
    """
    return detach_json(value)


def _validate_json(value: Any, description: str) -> Any:
    """Validate Agent output before Evidence, persistence, Judge, or billing.

    Args:
        value: Explicit or OTel-derived Agent result to detach. Cyclic graphs and
            values deeper than 256 nested containers are invalid.
        description: Safe field label used in the stable public error message;
            callers pass a constant rather than user-controlled text.

    Returns:
        A detached finite JSON value made of built-in dictionaries/lists and
        scalars. Shared aliases are copied and remain valid.

    Raises:
        ValidationError: If traversal, a custom Mapping, or JSON encoding fails.
            The stable code is ``output_invalid`` and the original exception or
            caller value is never included in display text.

    Preconditions:
        Run state has not entered Evidence preparation or submission commit.

    Postconditions:
        Success is safe to freeze into Submission history. Failure leaves the
        current Input delivered and performs no persistence or network action.

    Side Effects:
        Iterates custom Mapping output locally; performs no external I/O.

    Security/Privacy:
        Arbitrary Mapping errors, recursion details, keys, values, and object
        representations are replaced with one stable SDK message.
    """
    try:
        return _plain_json(value)
    except Exception:
        raise ValidationError(
            f"{description} must be JSON serializable", code="output_invalid"
        ) from None


def _validate_log_paths(
    logs: Sequence[str | os.PathLike[str]] | None,
) -> tuple[str, ...] | None:
    """Validate explicit log-path syntax before Run state or Evidence I/O.

    Args:
        logs: ``None`` or an ordered sequence whose elements are text or
            ``os.PathLike`` values resolving to text. A bare string and all
            bytes-like containers are values, not path sequences, and are
            rejected.

    Returns:
        ``None`` when capture was not requested; otherwise an immutable tuple
        of detached path spellings for repository-root resolution.

    Raises:
        ValidationError: If the top-level value is not an ordered sequence or
            any element is not a text path-like value.

    Preconditions:
        None. Validation deliberately runs before checking Run state so invalid
        path containers cannot reach Evidence preparation or Judge transport.

    Postconditions:
        Success has not read a path, changed Run state, or performed network I/O.

    Security/Privacy:
        Conversion failures use one stable message and never include the
        supplied object, path spelling, or underlying exception text.
    """
    if logs is None:
        return None
    if isinstance(logs, (str, bytes, bytearray)) or not isinstance(logs, Sequence):
        raise ValidationError(
            "logs must be None or an ordered sequence of text paths",
            code="logs_invalid",
        )
    normalized: list[str] = []
    for item in logs:
        if isinstance(item, (bytes, bytearray)) or not isinstance(
            item, (str, os.PathLike)
        ):
            raise ValidationError(
                "logs must be None or an ordered sequence of text paths",
                code="logs_invalid",
            )
        try:
            value = os.fspath(item)
        except Exception:
            raise ValidationError(
                "logs must be None or an ordered sequence of text paths",
                code="logs_invalid",
            ) from None
        if not isinstance(value, str):
            raise ValidationError(
                "logs must be None or an ordered sequence of text paths",
                code="logs_invalid",
            )
        normalized.append(value)
    return tuple(normalized)


def _unexpected_judge_failure(provider: JudgeProvider) -> ProviderError:
    """Classify an unexpected Judge exception without exposing its contents.

    Args:
        provider: Configured Judge object that raised a non-``KumaError``.

    Returns:
        A stable ``provider_failed`` error whose message identifies whether the
        SDK's concrete official Provider or caller-supplied custom code failed.

    Preconditions:
        The provider call failed with an exception outside the public KUMA
        hierarchy. The caller retains that exception only as the Python cause.

    Postconditions:
        The returned message and details contain no provider class name,
        exception text, traceback, request data, or host information.

    Side Effects:
        None. This helper performs only an in-process type classification.

    Security/Privacy:
        Only the SDK-owned ``OfficialJudgeProvider`` type is classified as
        official; arbitrary protocol implementations remain custom.
    """
    if isinstance(provider, OfficialJudgeProvider):
        return ProviderError("The official Judge Provider failed")
    return ProviderError("The custom Judge Provider failed")


class Run:
    """Coordinate the synchronous Input → Submission → Judge lifecycle.

    A Run is created by :func:`kuma.create_run`; callers do not instantiate it
    directly. It owns exactly one immutable Case, one active runtime lease, the
    ordered committed history, transactional Evidence state, and at most one
    final report. Public methods are protected by a re-entrant lock so concurrent
    calls cannot commit the same input twice.

    Attributes:
        run_id: Public identifier for this execution.
        case_id: Public Case identifier used by official Judge requests.
        strategy: Requested/selected public Case strategy identifier.
        max_steps: Actual number of inputs in this validated Case. This is not
            the configured upper bound when the provider returned fewer steps.
        tool_capabilities_path: Absolute local path of the capability document
            linked by the Agent Profile, or ``None``. The path is never uploaded.
        tool_capabilities_provenance: ``scanner_generated``, ``user_declared``,
            or ``None`` when no capability document is linked.
    """

    def __init__(
        self,
        *,
        run_id: str,
        case: Case,
        runtime: RuntimeSession,
        judge_provider: JudgeProvider | None,
        judge_enabled: bool,
        on_failure: str,
        strategy: str,
        evidence: EvidenceCollector | None = None,
        tool_capabilities_path: Path | None = None,
        tool_capabilities_provenance: str | None = None,
        external_run_id: str | None = None,
        case_generation_elapsed_ms: int | None = None,
    ) -> None:
        """Initialize one validated Run and take ownership of its runtime lease.

        Args:
            run_id: Newly generated public Run identifier.
            case: Fully normalized immutable Case owned by this Run.
            runtime: Open runtime session whose lock/resources this Run closes.
            judge_provider: Configured Judge provider, or ``None`` when judging
                is disabled or deliberately unavailable.
            judge_enabled: Whether the last Submission should invoke Judge.
            on_failure: ``continue`` or ``stop`` behavior after a non-completed
                Submission.
            strategy: Public Case strategy recorded for introspection.
            evidence: Step Evidence collector, or ``None`` when capture is not
                configured.
            tool_capabilities_path: Local reviewed capability file linked by the
                Agent Profile, or ``None``. Run retains the association only.
            tool_capabilities_provenance: Low-sensitivity origin label for the
                linked file, or ``None``.
            external_run_id: Optional validated external execution label. Enables
                correlation, never changes Case or semantic Judge cache identity.
            case_generation_elapsed_ms: Client-measured provider call duration,
                including request/poll wait, or None if unavailable. Not queue or
                model compute time; supplied by create_run, not sent to Judge.

        Preconditions:
            ``case`` has at least one correlated input and ``runtime`` is open
            with the active-Run lease already acquired.

        Postconditions:
            The Run is ``ready`` at input index zero and owns the supplied
            runtime and Evidence lifecycle until completion or cancellation.

        Side Effects:
            None beyond taking ownership of already-created objects.
        """
        self.run_id = run_id
        self.case_id = case.case_id or ""
        self.strategy = strategy
        self.max_steps = len(case.inputs)
        self.tool_capabilities_path = tool_capabilities_path
        self.tool_capabilities_provenance = tool_capabilities_provenance
        self._case = case
        self._runtime = runtime
        self._judge_provider = judge_provider
        self._judge_enabled = judge_enabled
        self._on_failure = on_failure
        self._state: RunState = "ready"
        self._index = 0
        self._current: KumaInput | None = None
        self._history: list[HistoryItem] = []
        self._report: TestReport | None = None
        self._stopped_early = False
        self._evidence = evidence
        self._mutex = threading.RLock()
        self._external_run_id = external_identifier(external_run_id)
        self._step_contexts: list[dict[str, Any]] = []
        self._step_started: float | None = None
        self._timeline = StageTimeline()
        self._evaluation_status = "not_performed"
        self._timeline.record(
            "case_generation_request_wait",
            case_generation_elapsed_ms,
            status="unknown" if case_generation_elapsed_ms is None else "completed",
        )

    @property
    def timeline(self) -> Mapping[str, Any]:
        """Return detached execution/capture/evaluation states and client timings.

        Intervals can overlap and must not be summed. Input-to-submit includes
        user delays; upload request includes server acknowledgment; whole Judge
        request/wait includes both. Remote queue/model compute are always unknown
        unless a future explicit server contract supplies them. After recovery,
        unavailable client measurements stay unknown, never invented zeros.
        """
        with self._mutex:
            snapshot = self._timeline.snapshot()
            if isinstance(self._judge_provider, OfficialJudgeProvider):
                remote = self._judge_provider.timeline(self.run_id)
                snapshot["stages"].extend(remote["stages"])
                snapshot["dropped_stages"] += remote["dropped_stages"]
            snapshot["stages"].extend(
                {
                    "stage": stage,
                    "elapsed_ms": None,
                    "status": "unknown",
                    "source": "unavailable",
                    "input_id": None,
                }
                for stage in ("server_queue", "model_compute")
            )
            return {
                "schema_version": "kuma.run_timeline.v1",
                "run_id": self.run_id,
                "case_id": self.case_id,
                "run_state": self._state,
                "execution_steps": _plain_json(self._step_contexts),
                "capture_steps": [
                    {
                        "input_id": item.submission.input_id,
                        "capture_status": to_json(item.submission.capture_status),
                        "dropped_count": item.submission.dropped_count,
                        "missing": list(item.submission.missing),
                    }
                    for item in self._history
                ],
                "evaluation_status": self._evaluation_status,
                "run_receipt": None
                if self._report is None
                else _plain_json(self._report.extensions.get("run_receipt")),
                **snapshot,
            }

    @property
    def case_origin(self) -> Literal["official", "custom"]:
        """Return the explicit Case origin, not a guess based on its identifier."""
        return "official" if "official_case" in self._case.extensions else "custom"

    def save_case(self, path: str | os.PathLike[str]) -> Path:
        """Save the complete reusable public Case without execution data.

        Args:
            path: Explicit destination within this Run's storage_path, or repo_path
                when storage_path was omitted. Relative paths use that root,
                never the process cwd. Parent must exist; an
                existing file is never overwritten, including concurrent saves.
        Returns:
            Absolute Path to the new UTF-8 kuma.case_artifact.v1 document.
        Raises:
            ValidationError: Malformed/changed official content or artifact limits.
            SensitiveDataError: Private or sensitive content, without overrides.
            ConfigurationError: Unsafe path, existing target, or file I/O failure.
        Preconditions:
            This Run owns a complete Case; official Cases retain the raw original.
        Postconditions:
            State/history/input position are unchanged. No Run ID, Evidence,
            Agent output, rubric or credentials are exported. Checksums are not
            authenticity proofs; official Judge still checks the server original.
        Side Effects:
            Atomically writes one bounded file, without network or tool execution.
        Security/Privacy:
            The complete file is limited to 5 MiB; links and mount escapes are
            rejected. allow_sensitive never bypasses artifact privacy checks.
        """
        with self._mutex:
            artifact = artifact_from_case(self._case)
            root = (
                self._runtime.workspace.storage_root
                or self._runtime.workspace.repo_path
            )
            return save_case_artifact(root, path, artifact)

    @property
    def state(self) -> RunState:
        """Return the current synchronous state-machine state."""

        with self._mutex:
            return self._state

    @property
    def history(self) -> tuple[HistoryItem, ...]:
        """Return a stable snapshot of committed Input/Submission pairs."""

        with self._mutex:
            return tuple(self._history)

    @property
    def report(self) -> TestReport | None:
        """Return the normalized Judgment after the state reaches report_ready."""

        with self._mutex:
            return self._report

    @property
    def executed_strategy_group(self) -> Mapping[str, str] | None:
        """Inspect the public Group coordinate reported by actual execution.

        Returns:
            Detached read-only mapping with schema_version, strategy_group_id,
            strategy_group_version and catalog_release; None when the server
            omitted it or the Run is custom/local. None means unconfirmed,
            not General. No private strategy member or request source is exposed.

        Preconditions:
            Official Case provenance has passed Provider validation at creation.

        Postconditions:
            Mutating the returned value cannot change the Case. This reports
            server-supplied execution metadata, never a substituted request
            coordinate; it does not guarantee the quality of generated tests.
            This metadata is not independent cryptographic proof, is outside the
            existing raw Case signature, and is not added to Judge wire.

        Side Effects:
            None; reads immutable local Case metadata without network or disk.
        """
        official = self._case.extensions.get("official_case")
        if not isinstance(official, Mapping):
            return None
        executed = official.get("executed_strategy_group")
        return None if executed is None else FrozenMap(executed)

    @property
    def runtime_warnings(self) -> tuple[str, ...]:
        """Return non-fatal Evidence degradation observed during this Run."""

        with self._mutex:
            if self._evidence is None:
                return ()
            return tuple(self._evidence.runtime_warnings)

    def get_input(self, *, full: bool = False) -> Any:
        """Deliver the current Input without advancing until it is submitted.

        Args:
            full: Return the immutable :class:`KumaInput` when ``True``; return
                only its JSON-compatible payload when ``False``.

        Returns:
            Current payload or ``KumaInput``. Returns ``None`` after all inputs
            are committed. Repeated calls before :meth:`submit` return the same
            input and do not advance the Run.

        Raises:
            InputProtocolError: If the Run cannot currently deliver an input.
            EvidenceCaptureError: If step Evidence initialization fails.

        Preconditions:
            The Run is ``ready`` or already ``input_delivered``. The caller must
            submit the delivered input before requesting the next one.

        Postconditions:
            First delivery changes ``ready`` to ``input_delivered`` and starts
            that input's Evidence transaction. Repeated delivery changes
            nothing. Returning ``None`` means no uncommitted inputs remain.

        Side Effects:
            May initialize bounded file, log, and Trace capture. It never calls
            Judge or appends history.

        Security/Privacy:
            Only the public Case input is returned; private Rubrics and private
            evaluation metadata are never exposed.
        """

        with self._mutex:
            if self._state == "input_delivered":
                current = self._current
            elif self._state == "ready":
                if self._index >= len(self._case.inputs):
                    return None
                current = self._case.inputs[self._index]
                if self._evidence is not None:
                    self._evidence.begin_step(current.input_id)
                self._current = current
                self._state = "input_delivered"
                self._step_started = time.monotonic()
            elif self._state in {"completed", "report_ready"}:
                return None
            else:
                raise InputProtocolError(
                    f"get_input() is not allowed while Run is {self._state}"
                )
            if current is None:
                raise InputProtocolError("Run has no current Input")
            return current if full else _plain_json(current.payload)

    def submit(
        self,
        output: Any = _OUTPUT_UNSET,
        *,
        status: str = "completed",
        error: str | None = None,
        logs: Sequence[str | os.PathLike[str]] | None = None,
        wait: bool = True,
        external_invocation_id: str | None = None,
        public_messages: Mapping[str, Any] | None = None,
        runtime_actors: Sequence[Mapping[str, str]] | None = None,
        agent_output_actor: str | None = None,
    ) -> TestReport | None:
        """Validate and commit one result, then advance or judge synchronously.

        Args:
            output: Finite JSON-compatible Agent result. When omitted for a
                completed Submission, KUMA uses a supported OTel
                ``invoke_agent``/``invoke_workflow`` output. Explicit output has
                priority; ``None`` is invalid for ``status="completed"``.
                Containers may nest up to 256 levels (root container is level
                one). Cycles are invalid; shared acyclic children are allowed.
            status: ``completed``, ``failed``, ``timeout``, or ``aborted``.
            error: Optional caller-safe summary for a non-completed Submission.
                Do not pass secrets or raw tracebacks.
            logs: ``None`` or an ordered sequence of text/path-like log-file
                paths. Relative paths resolve from this Run's repository, never
                the process working directory. Bare ``str``/bytes-like values
                are invalid. Accepted files remain subject to count/size,
                repository-scope, suffix, symlink, and sensitive-data checks.
            wait: Must remain ``True`` when the last Submission triggers Judge;
                the public Run API exposes synchronous completion only.
            external_invocation_id: Optional safe ASCII invocation label, 1-128
                characters. Bound to this committed step and enables negotiated
                correlation. None omits the label; never an authorization token.
            public_messages: Optional bundle from collect_public_messages.
                Contains all completed public messages and explicit coverage,
                never reasoning. None preserves historical behavior. This
                requires negotiated detailed assessment for Official Judge;
                unsupported services fail instead of silently dropping it.
            runtime_actors: Optional list/tuple of at most 1000 closed mappings
                with lowercase OTel trace_id (32 hex), span_id (16 hex), and
                actor (target_agent, sdk_setup, external_evaluator, reviewer,
                cross_case_reference, unknown). Requires public_messages and
                captured spans. Declare only known per-span actors; declarations
                are not attestations and never apply to descendants or upgrade
                coverage. Missing/ambiguous/duplicate selectors fail with
                runtime_actor_invalid before submission commit. Upload binds
                final hashes/pointers; unsupported projections fail before POST.
            agent_output_actor: Optional existing actor enum (same values as
                runtime_actors) for the observed final output, not its tool spans.
                None leaves attribution unknown. Requires completed nonempty
                output, public_messages (an honest empty bundle is allowed) and
                Runtime Evidence capture. Explicit declarations are not proof of
                truth or execution. Upload binds the final sanitized output leaf
                and byte hash; invalid declarations fail before commit with
                agent_output_actor_invalid. No transcript is synthesized.

        Returns:
            Final :class:`TestReport` only when this is the last input and Judge
            completes; otherwise ``None``. The committed result is always
            available through :attr:`history`.

        Raises:
            InputProtocolError: If no input is currently delivered.
            ValidationError: If output, status, error, serialization or runtime
                actor selectors are invalid. Selector failures before commit
                retain the delivered Input; final upload failures retain history.
            EvidenceCaptureError: If requested Evidence cannot be captured safely.
            KumaError: If the final official or custom Judge fails.

        Preconditions:
            Exactly one input has been delivered and not yet submitted. A
            completed Submission needs explicit output or a supported OTel final
            output. Log paths must be in the allowed Evidence scope.

        Postconditions:
            Success appends exactly one immutable history item and commits
            Evidence offsets, local records, and Trace budgets together. The Run
            becomes ``ready``, ``completed``, or ``report_ready``. Validation or
            preparation failure leaves the input delivered. Judge failure leaves
            completed history available for retry.

        Side Effects:
            Reads bounded log/file state, may atomically write local Evidence,
            and may synchronously poll the configured Judge after the final input.

        Security/Privacy:
            Output, error, logs, diffs, and Evidence may cross the public Judge
            boundary. Do not pass credentials, raw tracebacks, prompts, private
            rubrics, or unauthorized repository content.
            Default and explicitly supplied OfficialJudgeProvider scan output
            before Evidence preparation/history commit, even with allow_sensitive.
            Completed output is sanitized only after explicit redaction capability
            negotiation, with partial capture recorded. Unsupported redaction or
            residual secrets leave the same input available for corrected retry.
        """

        log_paths = _validate_log_paths(logs)
        invocation_id = external_identifier(external_invocation_id)
        actors = validate_runtime_actors(runtime_actors)
        output_actor = validate_agent_output_actor(agent_output_actor)
        if output_actor is not None and (
            status != "completed" or public_messages is None or self._evidence is None
        ):
            raise invalid_agent_output_actor()
        if actors and (public_messages is None or self._evidence is None):
            raise invalid_runtime_actor()
        with self._mutex:
            current = self._submission_input(log_paths)
            step_elapsed = elapsed_ms(self._step_started)
            plain_output = self._validated_output(
                output,
                current=current,
                status=status,
                error=error,
            )
            if output_actor is not None:
                validate_attributed_output(plain_output)
            if isinstance(self._judge_provider, OfficialJudgeProvider):
                if status == "completed" and self._evidence is not None:
                    plain_output, output_redacted = (
                        self._judge_provider._prepare_agent_output(plain_output)
                    )
                else:
                    enforce_sensitive_policy(
                        scan_sensitive_json(plain_output, location="output"),
                        allow_sensitive=False,
                    )
                    output_redacted = False
            else:
                output_redacted = False
            assessment = (
                None
                if public_messages is None
                else build_assessment_evidence(
                    public_messages,
                    run_id=self.run_id,
                    input_id=current.input_id,
                    step_id=current.input_id,
                    submission_id=runtime_submission_id(self.run_id, current.input_id),
                )
            )
            with self._timeline.measure("evidence_prepare", input_id=current.input_id):
                prepared = self._prepare_evidence(
                    current=current,
                    output=plain_output,
                    status=status,
                    error=error,
                    logs=log_paths,
                    assessment_evidence=assessment,
                    runtime_actors=actors,
                    output_redacted=output_redacted,
                    agent_output_actor=output_actor,
                )
            submission = self._submission(
                current=current,
                output=plain_output,
                status=status,
                error=error,
                prepared=prepared,
                assessment_evidence=assessment,
            )
            self._record_submission(current, submission, prepared)
            self._timeline.record(
                "agent_input_to_submit",
                step_elapsed,
                status=status,
                input_id=current.input_id,
            )
            envelope = submission.extensions.get("runtime_evidence", {})
            self._step_contexts.append(
                {
                    "input_id": current.input_id,
                    "step_id": envelope.get("step_id", current.input_id),
                    "submission_id": envelope.get(
                        "submission_id",
                        runtime_submission_id(self.run_id, current.input_id),
                    ),
                    "external_run_id": self._external_run_id,
                    "external_invocation_id": invocation_id,
                    "execution_status": status,
                    "client_step_elapsed_ms": step_elapsed,
                }
            )
            return self._advance_after_submission(status=status, wait=wait)

    def _submission_input(self, logs: Sequence[str] | None) -> KumaInput:
        """Require one delivered Input and an Evidence collector when logs are supplied."""
        if self._state != "input_delivered" or self._current is None:
            raise InputProtocolError(
                f"submit() requires a delivered Input; Run is {self._state}"
            )
        if logs and self._evidence is None:
            raise EvidenceCaptureError(
                "Log capture is not enabled for this Run",
                code="evidence_required",
            )
        return self._current

    def _validated_output(
        self,
        output: Any,
        *,
        current: KumaInput,
        status: str,
        error: str | None,
    ) -> Any:
        """Validate status/output and fall back to actual OTel Agent output when omitted."""
        if error is not None and not isinstance(error, str):
            raise ValidationError("error must be text or None", code="output_invalid")
        if status not in {"completed", "failed", "timeout", "aborted"}:
            raise ValidationError("Invalid submission status", code="output_invalid")
        if output is _OUTPUT_UNSET:
            output = None
            if status == "completed" and self._evidence is not None:
                output = self._evidence.trace_output(current.input_id)
        plain_output = _validate_json(output, "output") if output is not None else None
        if status == "completed" and plain_output is None:
            raise ValidationError(
                "No OpenTelemetry Agent/Workflow output was available; pass the "
                "Agent result explicitly with submit(output)",
                code="output_invalid",
            )
        return plain_output

    def _prepare_evidence(
        self,
        *,
        current: KumaInput,
        output: Any,
        status: str,
        error: str | None,
        logs: Sequence[str] | None,
        assessment_evidence: Mapping[str, Any] | None = None,
        runtime_actors: Sequence[Mapping[str, str]] = (),
        output_redacted: bool = False,
        agent_output_actor: str | None = None,
    ) -> PreparedEvidence | None:
        """Stage Evidence and optional validated message bundle before commit.

        Run has already sanitized and bounded assessment_evidence. Passing it
        through the collector includes it in the same atomic local record;
        omission leaves historical collector calls and custom tests unchanged.
        Local runtime_actors are resolved by the collector before persistence;
        failed resolution aborts capture without consuming the active input.
        output_redacted records negotiated content loss before the collector
        persists the single sanitized output used by history and Runtime hashes.
        agent_output_actor is local-only validated attribution, persisted with
        that same output; official upload later binds its exact safe wire leaf.
        """
        if self._evidence is None:
            return None
        extra = (
            {}
            if assessment_evidence is None
            else {"assessment_evidence": assessment_evidence}
        )
        if runtime_actors:
            extra["runtime_actors"] = runtime_actors
        if output_redacted:
            extra["output_redacted"] = True
        if agent_output_actor is not None:
            extra["agent_output_actor"] = agent_output_actor
        return self._evidence.prepare(
            input_id=current.input_id,
            output=output,
            status=status,
            error=error,
            logs=logs,
            **extra,
        )

    def _submission(
        self,
        *,
        current: KumaInput,
        output: Any,
        status: str,
        error: str | None,
        prepared: PreparedEvidence | None,
        assessment_evidence: Mapping[str, Any] | None = None,
    ) -> Submission:
        """Build the immutable Submission and abort prepared Evidence on validation failure."""
        try:
            return Submission(
                run_id=self.run_id,
                case_id=self.case_id,
                input_id=current.input_id,
                status=status,
                output=output,
                error=error,
                capture_status=(
                    prepared.capture_status if prepared is not None else CaptureStatus()
                ),
                logs=() if prepared is None else prepared.logs,
                file_evidence=None if prepared is None else prepared.file_evidence,
                missing=() if prepared is None else prepared.missing,
                dropped_count=0 if prepared is None else prepared.dropped_count,
                extensions={
                    **({} if prepared is None else prepared.extensions),
                    **(
                        {}
                        if assessment_evidence is None
                        else {"assessment_evidence": assessment_evidence}
                    ),
                },
            )
        except ValidationError:
            if prepared is not None:
                prepared.abort()
            raise

    def _record_submission(
        self,
        current: KumaInput,
        submission: Submission,
        prepared: PreparedEvidence | None,
    ) -> None:
        """Append history then commit Evidence, restoring deliverable state on append failure."""
        self._state = "submitting"
        try:
            self._history.append(HistoryItem(test_input=current, submission=submission))
        except BaseException:
            self._state = "input_delivered"
            if prepared is not None:
                prepared.abort()
            raise
        if prepared is not None:
            prepared.commit(submission)
        self._current = None
        self._index += 1

    def _advance_after_submission(
        self, *, status: str, wait: bool
    ) -> TestReport | None:
        """Advance to the next Input, stop early, or enter the configured Judge."""
        if status != "completed" and self._on_failure == "stop":
            self._stopped_early = True
            self._finish_runtime()
            return None
        if self._index < len(self._case.inputs):
            self._state = "ready"
            return None
        self._finish_runtime()
        if self._judge_enabled:
            return self._judge_locked(wait=wait)
        return None

    def cancel(self) -> None:
        """Cancel an unfinished Run and release Evidence and its runtime lease.

        Returns:
            ``None``.

        Raises:
            InputProtocolError: If the Run is failed or is in an intermediate
                state whose work must not be hidden by cancellation.

        Preconditions:
            The Run is in a cancellable public lifecycle state.

        Postconditions:
            An unfinished Run becomes ``cancelled``; active Evidence is discarded
            and runtime resources are released. Calls on ``cancelled`` or
            ``report_ready`` Runs are idempotent.

        Side Effects:
            Closes runtime resources and removes validated temporary runtime
            files. It does not create a Submission or invoke Judge.
        """

        with self._mutex:
            if self._state == "report_ready":
                return
            if self._state == "cancelled":
                return
            if self._state == "failed":
                raise InputProtocolError("A failed Run cannot be cancelled")
            if self._state not in {"ready", "input_delivered", "completed", "judging"}:
                raise InputProtocolError(
                    f"cancel() is not allowed while Run is {self._state}"
                )
            self._state = "cancelled"
            self._current = None
            if self._evidence is not None:
                self._evidence.cancel_step()
            self._runtime.close()

    def judge(self, *, wait: bool = True) -> TestReport:
        """Synchronously judge committed history for a completed Run.

        Args:
            wait: Must be ``True``. Official operation polling remains internal
                and is bounded by ``operation_wait_timeout`` from ``create_run``.

        Returns:
            Validated final :class:`TestReport`. Repeated calls after success
            return the same report object.

        Raises:
            ConfigurationError: If ``wait=False`` is requested.
            InputProtocolError: If the Run is not completed and ready for Judge.
            ProviderError: If no Judge is configured or a custom Judge fails.
            KumaError: If an official Judge operation fails or times out.
            BaseException: Cancellation, KeyboardInterrupt, and SystemExit are
                propagated unchanged after restoring the retryable Run state.

        Preconditions:
            Every delivered input has a committed Submission, state is
            ``completed``, and a Judge Provider is configured.

        Postconditions:
            Success stores the report and changes state to ``report_ready``.
            Failure restores ``completed`` so retry reuses the same immutable
            history, idempotency identity, and pending operation.
            Interruptions do not create a report or cancel the remote operation;
            call ``judge()`` again to resume an already-started official task.

        Side Effects:
            Calls the configured Judge for an unresolved report. Official Judge
            uses bounded synchronous HTTP polling.

        Security/Privacy:
            Only validated public provenance, committed Submission Evidence, and
            bounded public metadata cross the official Backend boundary. The SDK
            never retrieves a private rubric.
        """

        with self._mutex:
            return self._judge_locked(wait=wait)

    def _judge_locked(self, *, wait: bool) -> TestReport:
        """Judge completed history once under the Run's lifecycle mutex.

        Args:
            wait: Must remain ``True`` for the synchronous public API.

        Returns:
            The cached or newly normalized final report.

        Raises:
            ConfigurationError: If asynchronous return is requested.
            InputProtocolError: If the Run is not ready for judging.
            KumaError: Re-raises an intentional official/custom Provider or
                normalization error unchanged.
            ProviderError: Maps an unexpected non-KUMA exception to a safe
                ``provider_failed`` error attributed to the actual Provider kind.
            BaseException: Non-Exception interruptions propagate unchanged;
                they are not converted into Provider errors or swallowed.

        Preconditions:
            The caller holds ``_mutex`` and committed history is immutable while
            this method runs.

        Postconditions:
            Success caches one report and sets ``report_ready``. Every Provider
            failure restores ``completed`` so the same history can be retried;
            no report is fabricated. Cancellation and process-control exceptions
            restore the same state without clearing pending operation identity.

        Side Effects:
            Invokes the configured Judge. The official implementation may use
            its existing idempotent public HTTP operation and pending store.

        Security/Privacy:
            Unexpected exception text and Provider implementation names are not
            copied into the public message or details.
        """
        if not wait:
            raise ConfigurationError(
                "SDK v4 Judge requests are synchronous; wait must remain True"
            )
        if self._state == "report_ready" and self._report is not None:
            return self._report
        if self._state != "completed":
            raise InputProtocolError(
                f"judge() is not allowed while Run is {self._state}"
            )
        if self._judge_provider is None:
            raise ProviderError("No Judge Provider is configured")
        context = JudgeContext(
            case=self._case,
            history=tuple(self._history),
            run_status="completed",
            evidence_summary={
                "history_items": len(self._history),
                "stopped_early": self._stopped_early,
                "dropped_evidence_count": sum(
                    item.submission.dropped_count for item in self._history
                ),
            },
            upload_diff=(
                self._evidence.upload_diff if self._evidence is not None else False
            ),
            run_context=(
                {
                    "schema_version": RUN_CONTEXT_SCHEMA,
                    "run_id": self.run_id,
                    "case_id": self.case_id,
                    "steps": self._step_contexts,
                }
                if any(
                    s["external_run_id"] is not None
                    or s["external_invocation_id"] is not None
                    for s in self._step_contexts
                )
                else None
            ),
        )
        self._state = "judging"
        self._evaluation_status = "running"
        try:
            with self._timeline.measure("judge_provider_call"):
                raw_report = self._judge_provider.judge(context)
                report = normalize_report(raw_report, run_id=self.run_id)
        except KumaError:
            self._state = "completed"
            self._evaluation_status = "failed"
            raise
        except Exception as exc:
            self._state = "completed"
            self._evaluation_status = "failed"
            raise _unexpected_judge_failure(self._judge_provider) from exc
        except BaseException:
            self._state = "completed"
            self._evaluation_status = "failed"
            raise
        self._report = report
        self._state = "report_ready"
        self._evaluation_status = "completed"
        return report

    def _finish_runtime(self) -> None:
        """Seal Evidence and release the active-Run lease, marking cleanup failure."""
        self._state = "completed"
        try:
            if self._evidence is not None:
                self._evidence.finish_run()
            self._runtime.close()
        except BaseException:
            self._state = "failed"
            raise


__all__ = ["Run", "RunState"]
