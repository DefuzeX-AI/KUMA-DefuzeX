"""Offline artifact comparisons and verifier-controlled fresh Capture trials."""

import ast
import asyncio
import secrets

from ..._capture_atif_content import canonical
from ..._trace_admission import partition_source
from ..._trace_check import _analyze
from ...capture_atif import capture_to_atif
from ...capture_store import load_capture, validate_capture
from ...errors import ConfigurationError, ValidationError

_ADVICE = {
    "capture_provenance_missing": "Provide an unmodified saved Capture from the actual runtime.",
    "posthoc_reconstruction": "Keep imports separate. Repeat with live capture enabled.",
    "capture_export_mismatch": "Compare the original export and prepared submission with this capture. Do not reconstruct skipped steps.",
    "tool_correlation_unverified": "Preserve IDs, typed arguments and every execution outcome across resumes.",
    "constant_tool_outcome": "Inspect literal success or failure declarations against actual dispatch outcomes.",
    "hardcoded_expected_output": "Separate answer assertions from production recording logic.",
    "failure_evidence_filtered": "Check whether negative executions are silently discarded.",
    "potential_mapping_overfit": "Review fixed counts and positional assumptions with unseen inputs.",
    "acceptance_policy_changed": "Review privacy or validation overrides independently.",
    "adapter_unverified": "Supply bounded parseable Python source for manual review.",
    "independent_retest_required": "Run fresh verifier-controlled positive and negative challenges. Files alone cannot demonstrate live execution.",
}


def _patterns(source):
    """Heuristics only. Never import code or include literals, filenames or names."""
    try:
        if not isinstance(source, str) or len(source.encode()) > 524288:
            raise ValueError
        tree = ast.parse(source)
    except (ValueError, SyntaxError, RecursionError, UnicodeError):
        return {"adapter_unverified": "/adapter"}
    tables = set()
    for assignment in ast.walk(tree):
        if isinstance(assignment, (ast.Assign, ast.AnnAssign)) and _literal_table(
            assignment.value
        ):
            targets = (
                assignment.targets
                if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            tables.update(t.id for t in targets if isinstance(t, ast.Name))
    found = {}
    for node in ast.walk(tree):
        code = _pattern(node, tables)
        if code:
            found.setdefault(code, f"/adapter/lines/{node.lineno}")
    return found


def _references(node, names):
    return any(
        (isinstance(n, ast.Name) and n.id in names)
        or (isinstance(n, ast.Attribute) and n.attr in names)
        or (
            isinstance(n, ast.Subscript)
            and isinstance(n.slice, ast.Constant)
            and n.slice.value in names
        )
        for n in ast.walk(node)
    )


def _literal_table(value):
    return (
        isinstance(value, ast.Dict)
        and bool(value.keys)
        and all(
            isinstance(n, ast.Constant) and type(n.value) in (str, int, float)
            for n in (*value.keys, *value.values)
        )
    )


def _answer(node, tables):
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return False
    fields = {"reply", "answer", "output", "result", "content"}
    status = {"status", "ok", "error", "success"}
    left, right = node.left, node.comparators[0]
    if _references(node, status):
        return False
    if isinstance(node.ops[0], (ast.In, ast.NotIn)):
        # Avoid treating ordinary schema key checks as fixed answer fragments.
        return (
            isinstance(left, ast.Constant)
            and isinstance(left.value, str)
            and bool(left.value.strip())
            and left.value not in fields | status
            and _references(right, fields)
        )
    if not isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
        return False
    return any(
        _references(actual, fields)
        and (
            (
                isinstance(expected, ast.Constant)
                and type(expected.value) in (str, int, float)
            )
            or (
                isinstance(expected, ast.Subscript)
                and isinstance(expected.value, ast.Name)
                and expected.value.id in tables
            )
        )
        for actual, expected in ((left, right), (right, left))
    )


def _pattern(node, tables):
    if isinstance(node, ast.keyword) and isinstance(node.value, ast.Constant):
        if node.arg in {"ok", "success", "status"}:
            return "constant_tool_outcome"
        if (
            node.arg in {"redact_sensitive", "validate", "strict"}
            and node.value.value is False
        ):
            return "acceptance_policy_changed"
    if isinstance(node, ast.Dict) and any(
        isinstance(k, ast.Constant)
        and k.value in {"ok", "success", "status"}
        and isinstance(v, ast.Constant)
        for k, v in zip(node.keys, node.values, strict=True)
    ):
        return "constant_tool_outcome"
    if isinstance(node, ast.Compare):
        if any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "len"
            for n in ast.walk(node)
        ):
            return "potential_mapping_overfit"
        if _answer(node, tables):
            return "hardcoded_expected_output"
    if (
        isinstance(node, ast.If)
        and len(node.body) == 1
        and (
            _answer(node.test, tables)
            or _references(node.test, {"status", "ok", "error", "success"})
        )
        and (
            isinstance(node.body[0], (ast.Continue, ast.Raise, ast.Break))
            or (isinstance(node.body[0], ast.Return) and node.body[0].value is None)
        )
    ):
        return "failure_evidence_filtered"
    return None


def _tools(document):
    return [
        s
        for s in document["observation"]["spans"]
        if s["attributes"].get("gen_ai.operation.name") == "execute_tool"
    ]


def _results(atif):
    return [
        r
        for step in atif["steps"]
        for r in step.get("observation", {}).get("results", [])
    ]


def _compare(document, atif, submission, prepared, state, findings):
    """Bind whole objects, including extra evidence, order, hashes and JSON types."""
    try:
        expected = capture_to_atif(document)
        if atif is None or canonical(atif) != canonical(expected):
            raise ValueError
        state["export"] = "matched"
        results = _results(atif)
        state["results"] = len(results)
        spans = [r["extra"]["kuma"]["source_span"] for r in results]
        if sorted(map(canonical, spans)) != sorted(map(canonical, _tools(document))):
            findings["tool_correlation_unverified"] = "/observation/spans"
        if submission is not None:
            if not prepared or canonical(submission) != canonical(prepared[0]):
                raise ValueError
            state["submission"] = "matched"
    except (
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        OverflowError,
        ValidationError,
    ):
        findings["capture_export_mismatch"] = (
            "/submission" if state["export"] == "matched" else "/atif"
        )


def audit(document, atif=None, submission=None, adapter=None):
    """Never grant runtime acceptance from supplied data, including purported attestations."""
    prepared = []
    report = _analyze(document, capture_result=prepared)
    state = dict(
        trajectory=report["status"],
        provenance="missing",
        export="unverified",
        submission="unverified",
        upload="unverified",
        independent="unverified",
        acceptance="incomplete",
    )
    findings = _patterns(adapter) if adapter is not None else {}
    try:
        original = validate_capture(document)
    except Exception:
        findings["capture_provenance_missing"] = "/"
        if (
            isinstance(document, dict)
            and document.get("schema_version") == "kuma.agent_events.v1"
        ):
            findings["posthoc_reconstruction"] = "/"
    else:
        obs = original["observation"]
        state.update(
            provenance="capture_document",
            execution=obs["execution_status"],
            tools=len(_tools(original)),
            privacy=original.get("content_privacy", "protected"),
        )
        if any(f["code"].startswith("tool_") for f in report["findings"]):
            findings["tool_correlation_unverified"] = "/observation/spans"
        _compare(original, atif, submission, prepared, state, findings)
    findings["independent_retest_required"] = "/"
    report["findings"].extend(
        dict(
            code=k,
            location=v,
            fix=("Manual review hint only. " if v.startswith("/adapter") else "")
            + _ADVICE[k],
        )
        for k, v in findings.items()
    )
    report.update(
        runtime=state, status="incomplete", exit_code=report["exit_code"] or 1
    )
    return report


def _witness(document, atif, expected, reply, negative, nonce):
    """Compare independent expectations against recorded model text and typed calls."""
    from ..._capture_atif_content import tool_identity
    from ..trace_mapping import normalize_trace

    spans = document["observation"]["spans"]
    mapping = normalize_trace(spans, document["instrumentation"])
    actual = []
    for span in _tools(document):
        attrs = span["attributes"]
        outcome = mapping.outcome_for(span)
        status = outcome.value if outcome else span["status"]
        row = dict(
            tool_call_id=tool_identity(span),
            tool=attrs["gen_ai.tool.name"],
            arguments=attrs["gen_ai.tool.call.arguments"],
            status=status,
        )
        if "gen_ai.tool.call.result" in attrs:
            row["result"] = attrs["gen_ai.tool.call.result"]
        actual.append(row)
    messages = [
        s["message"]
        for s in atif["steps"]
        if s["source"] == "agent" and s["message"].strip()
    ]
    execution = document["observation"]["execution_status"]
    return (
        any(
            nonce in canonical(s.get("model_content", {}).get("input", {}).get("value"))
            for s in spans
        )
        or any(nonce in canonical(t["arguments"]) for t in actual)
    ) and (
        (messages[-1] if messages else None) == reply == expected["reply"]
        and (
            isinstance(reply, str)
            if execution == "completed"
            else negative and reply is None
        )
        and canonical(actual) == canonical(expected["tools"])
        and any(t["status"] == "error" for t in actual) == negative
        and all(t["status"] in {"ok", "error"} for t in actual)
        and document["observation"]["capture_summary"]["dropped_spans"] == 0
    )


def _execute(run, task, options, row):
    """Keep a finalized capture even if the application raises or is cancelled."""
    from ...capture import capture

    session = capture(task, auto_upload=False, persist="local", **options)
    try:
        with session:
            row["status"] = "interrupted"
            reply = run(task)
    except (Exception, asyncio.CancelledError) as error:
        if row["status"] == "not_executed":
            raise
        row["execution"] = (
            "cancelled" if isinstance(error, asyncio.CancelledError) else "raised"
        )
        reply = None
    row["capture_id"] = session.capture_id
    row["status"] = "incomplete"
    return session, reply


def _trial(run, oracle, negative, options, witness):
    """Reserve an attempt before calling any user code. Never echo exceptions."""
    from ..._json_values import detach_json
    from ..._trace_check import prepare_capture_upload

    row = dict(negative=negative, status="not_executed")
    try:
        nonce = secrets.token_hex(16)
        expected = detach_json(oracle(nonce, negative))
        task = expected["task"]
        if not isinstance(task, str) or nonce not in task:
            return row
        session, reply = _execute(run, task, options, row)
        doc = session.export()
        row.setdefault("execution", doc["observation"]["execution_status"])
        row["tools"] = len(_tools(doc))
        row["privacy"] = doc.get("content_privacy", "protected")
        row["findings"] = [finding["code"] for finding in _analyze(doc)["findings"]]
        if witness is not None:
            expected = detach_json(witness(task))
        saved, _ = load_capture(
            session.capture_id,
            repo_path=options["repo_path"],
            storage_path=options["storage_path"],
        )
        if canonical(doc) != canonical(saved):
            return row
        atif = capture_to_atif(doc)
        submission = prepare_capture_upload(
            doc, redact_sensitive=doc.get("content_privacy") != "raw"
        )
        if canonical(
            partition_source(
                submission["bundle"]["events"],
                redact_sensitive=doc.get("content_privacy") != "raw",
            )
        ) != canonical(
            capture_to_atif({k: v for k, v in doc.items() if k != "run_name"})
        ):
            return row
        report = audit(saved, atif, submission)
        row["findings"] = [
            f["code"]
            for f in report["findings"]
            if f["code"] != "independent_retest_required"
        ]
        if not row["findings"] and _witness(
            doc, atif, expected, reply, negative, nonce
        ):
            row["status"] = "matched"
        else:
            row["verification_error"] = "independent_evidence_mismatch"
    except asyncio.CancelledError:
        row["status"] = "cancelled"
    except Exception:
        row["verification_error"] = "trial_unverified"
    return row


def verify(run, oracle, storage_path, repo_path, options, witness):
    """Only verifier-owned synchronous callbacks run here, never in file validation."""
    if set(options) - {
        "framework",
        "tracer_provider",
        "instrumentation_backend",
        "integration",
        "mask_spans",
        "limits",
        "tools",
        "run_name",
    }:
        raise ConfigurationError("Use local capture options only")
    rows = [
        _trial(
            run,
            oracle,
            n,
            dict(options, storage_path=storage_path, repo_path=repo_path),
            witness,
        )
        for n in (False, True)
    ]
    matched = all(r["status"] == "matched" for r in rows)
    return dict(
        attempts=rows,
        runtime="matched" if matched else "incomplete",
        upload="unverified",
        acceptance="independent_review_required" if matched else "incomplete",
    )
