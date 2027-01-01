"""Offline real Agent capture-to-upload regression for either optional backend.

Run separately with ``python tools/verify_agent_capture_flow.py openinference``
or ``genai`` using the respective capture extra and example dependencies.
"""

import asyncio
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from kuma import capture, capture_to_atif
from kuma import tool as kuma_tool
from kuma._trace_admission import partition_source
from kuma._trace_check import _analyze, prepare_capture_upload
from kuma.errors import ConfigurationError
from kuma.trajectory_client import TrajectoryClient


class ReachedTransport(Exception):
    """The locally validated submission reached the external transport boundary."""


def check_document(document, expected_tools):
    assert _analyze(document, redact_sensitive=False)["exit_code"] == 0
    atif = capture_to_atif(document, redact_sensitive=False)
    assert _analyze(atif, redact_sensitive=False)["exit_code"] == 0
    prepared = prepare_capture_upload(document, redact_sensitive=False)
    assert (
        partition_source(prepared["bundle"]["events"], redact_sensitive=False) == atif
    )
    assert atif["steps"][0]["source"] == "user"
    calls = [call for step in atif["steps"] for call in step.get("tool_calls", [])]
    results = [
        result
        for step in atif["steps"]
        for result in step.get("observation", {}).get("results", [])
    ]
    assert len(calls) == len(results) == expected_tools
    identities = {call["tool_call_id"] for call in calls}
    assert len(identities) == expected_tools
    assert identities == {result["source_call_id"] for result in results}
    assert atif["steps"][-1]["message"] == "5"
    client = TrajectoryClient.__new__(TrajectoryClient)
    with patch.object(client, "_backend", create=True) as backend:
        backend.json.side_effect = ReachedTransport
        try:
            client.upload(prepared, redact_sensitive=False)
        except ReachedTransport:
            backend.json.assert_called_once()
        else:
            raise AssertionError("Local import did not reach transport")


def decision_loop(framework_tool, *, resume=False):
    """Use an actual model/tool decision loop with an explicitly linked tool call."""
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    class LocalPolicy(BaseChatModel):
        @property
        def _llm_type(self):
            return "local-policy"

        def _generate(self, messages, **kwargs):
            if isinstance(messages[-1], ToolMessage):
                message = AIMessage(content="5")
            else:
                message = AIMessage(
                    content="",
                    tool_calls=[
                        dict(name="lookup", args={"value": 5}, id="actual-call")
                    ],
                )
            return ChatResult(generations=[ChatGeneration(message=message)])

    policy = LocalPolicy()
    graph = StateGraph(MessagesState)
    graph.add_node(
        "decide", lambda state: {"messages": [policy.invoke(state["messages"])]}
    )
    graph.add_node("act", ToolNode([framework_tool]))
    graph.add_edge(START, "decide")
    graph.add_conditional_edges(
        "decide", lambda state: "act" if state["messages"][-1].tool_calls else END
    )
    graph.add_edge("act", "decide")
    inputs = {"messages": [HumanMessage(content="Check the number.")]}
    if resume:
        from langgraph.checkpoint.memory import InMemorySaver

        app = graph.compile(checkpointer=InMemorySaver(), interrupt_before=["act"])
        config = {"configurable": {"thread_id": "local"}}
        app.invoke(inputs, config)
        assert app.get_state(config).next == ("act",)
        output = app.invoke(None, config)
    else:
        output = graph.compile().invoke(inputs)
    assert output["messages"][-1].content == "5"


def resume_control(options, framework_tool, calls):
    """Resume through a new invocation and verify the real result survives."""
    with capture("Resume the decision.", **options) as resumed:
        decision_loop(framework_tool, resume=True)
    assert calls == [5]
    check_document(resumed.export(), 1)
    calls.clear()


def dual_controls(options):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.tools import tool

    calls = []

    @kuma_tool
    def lookup(value: int) -> int:
        """Count the real dispatch and return the actual local result."""
        calls.append(value)
        if value < 0:
            raise ValueError("Invalid local number")
        return value

    framework_tool = tool(lookup)
    resume_control(options, framework_tool, calls)
    with capture("Check the local number twice.", **options) as dual:
        assert framework_tool.invoke({"value": 5}) == 5
        assert framework_tool.invoke({"value": 5}) == 5
        assert FakeListChatModel(responses=["5"]).invoke("Report it.").content == "5"
    assert calls == [5, 5]
    check_document(dual.export(), 2)
    with capture("Recover from the invalid input.", **options) as retry:
        try:
            framework_tool.invoke({"value": -1})
        except ValueError:
            pass
        else:
            raise AssertionError("The real tool exception was swallowed")
        assert framework_tool.invoke({"value": 5}) == 5
        assert FakeListChatModel(responses=["5"]).invoke("Report it.").content == "5"
    recorded = retry.export()
    assert sorted(
        span["status"]
        for span in recorded["observation"]["spans"]
        if "tool_content_status" in span
    ) == ["error", "ok"]
    check_document(recorded, 2)
    with capture("Use the recorded tool result.", **options) as linked:
        decision_loop(framework_tool)
    document = linked.export()
    check_document(document, 1)
    atif = capture_to_atif(document, redact_sensitive=False)
    call = next(call for step in atif["steps"] for call in step.get("tool_calls", []))
    assert call["tool_call_id"] == "actual-call"
    assert call["arguments"] == {"value": 5}
    result = next(
        result
        for step in atif["steps"]
        for result in step.get("observation", {}).get("results", [])
    )
    assert result["content"] == "5"
    result_source = result["extra"]["kuma"]["source_span"]
    if result_source.get("operation_source", {}).get("run_type") == "tool":
        original = result_source["attributes"]["gen_ai.tool.call.result"]
        assert original["type"] == "tool"
        assert original["data"]["tool_call_id"] == "actual-call"
        assert original["data"]["content"] == "5"
    with capture("No conversational response was produced.", **options) as missing:
        assert framework_tool.invoke({"value": 5}) == 5
    report = _analyze(missing.export(), redact_sensitive=False)
    assert report["exit_code"] != 0
    assert "reply_unverified" in {item["code"] for item in report["findings"]}


async def async_controls(options):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.tools import tool

    calls = []

    @kuma_tool
    async def inner(value: int) -> int:
        """Perform a distinct nested asynchronous execution."""
        calls.append(value)
        await asyncio.sleep(0)
        return value

    @kuma_tool
    async def outer(value: int) -> int:
        """Run a nested tool inside the actual framework dispatch."""
        return await inner(value)

    wrapped = tool(outer)
    async with capture(
        "Perform the nested asynchronous dispatch.", **options
    ) as captured:
        assert await wrapped.ainvoke({"value": 5}) == 5
        assert (
            await FakeListChatModel(responses=["5"]).ainvoke("Report it.")
        ).content == "5"
    assert calls == [5]
    check_document(captured.export(), 2)


def clock_controls(repo, store):
    """Record actual start/end callbacks with two independently stamped clocks."""
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider(shutdown_on_exit=False)
    tool = provider.get_tracer("offline.dispatch")
    model = provider.get_tracer("offline.reply")
    base = 1_798_170_622_065_025_024

    def start(label, stamp):
        if label in "AC":
            return model.start_span(
                label,
                start_time=base + stamp,
                attributes={
                    "gen_ai.operation.name": "chat",
                    "input.value": "query",
                    "output.value": label,
                },
            )
        return tool.start_span(
            label,
            start_time=base + stamp,
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "lookup",
                "gen_ai.tool.call.id": label,
                "gen_ai.tool.call.arguments": "{}",
                "gen_ai.tool.call.result": "5",
            },
        )

    try:
        for sequence, stamps, overlap, expected in (
            ("ABCD", [0, 576, 0, 576], False, "ABCD"),
            ("BADC", [576, 0, 576, 0], False, "BADC"),
            ("BADC", [1028, 0, 1116, 0], False, "BADC"),
            ("BA", [576, 0], True, "AB"),
            ("BA", [5000, 0], False, "AB"),
            ("CA", [576, 0], False, "AC"),
        ):
            with capture(
                "Clock order",
                tracer_provider=provider,
                repo_path=repo,
                storage_path=store,
                auto_upload=False,
            ) as recorded:
                active = []
                for label, stamp in zip(sequence, stamps, strict=True):
                    span = start(label, stamp)
                    if overlap:
                        active.append(span)
                    else:
                        span.end(end_time=base + stamp)
                for span in active:
                    span.end(end_time=base + 1000)
            raw = recorded.export()
            spans = raw["observation"]["spans"]
            assert "".join(s["name"] for s in spans) == expected
            assert {s["name"]: s["start_time_unix_nano"] - base for s in spans} == dict(
                zip(sequence, stamps, strict=True)
            )
            atif = capture_to_atif(raw, redact_sensitive=False)
            assert (
                "".join(
                    s["message"] or s["tool_calls"][0]["tool_call_id"]
                    for s in atif["steps"][1:]
                )
                == expected
            )
    finally:
        provider.shutdown()


def main(backend, loop):
    from instrumented_observation import langchain_call, langgraph_call

    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory) / "repo"
        store = Path(directory) / "store"
        repo.mkdir()
        store.mkdir()
        clock_controls(repo, store)
        options = dict(
            framework="langgraph",
            instrumentation_backend=backend,
            repo_path=repo,
            storage_path=store,
            auto_upload=False,
        )
        with capture("Add 2 and 3.", **options) as graph:
            assert langgraph_call() == "5"
        check_document(graph.export(), 1)
        with capture("Add 2 and 3 twice.", **options) as repeat:
            assert langchain_call() == langchain_call() == "5"
        check_document(repeat.export(), 2)
        dual_controls(options)
        loop.run_until_complete(async_controls(options))
        opposite = "genai" if backend == "openinference" else "openinference"
        try:
            with capture(
                "Do not install another hook.",
                **{**options, "instrumentation_backend": opposite},
            ):
                raise AssertionError("A second backend was installed")
        except ConfigurationError:
            pass
    print(
        f"{backend}: graph/chain, dual instrumentation, repeated dispatches, error recovery and transport boundary passed"
    )


if __name__ == "__main__":

    def deny_network(event, _args):
        if event in {"socket.connect", "socket.getaddrinfo"}:
            raise AssertionError("Network forbidden")

    # Create the event loop's private socketpair before the network hard veto.
    # No Agent or SDK invocation runs until the veto is installed.
    loop = asyncio.new_event_loop()
    sys.addaudithook(deny_network)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
    try:
        main(sys.argv[1], loop)
    finally:
        loop.close()
