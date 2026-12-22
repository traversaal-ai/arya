"""A write tool runs only after the caller answered, whatever the model does.

The model here is a script: it calls exactly what each test tells it to,
which is what a model that has read a hostile document does. The session,
the turns and the tool plumbing are LiveKit's own."""

import types

import pytest
from livekit.agents import Agent, AgentSession, function_tool, llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

import connectors
import write_gate


class _Stream(llm.LLMStream):
    async def _run(self):
        step = self._llm.script.pop(0)
        calls = [llm.FunctionToolCall(
            type="function", name=n, arguments=a, call_id=f"c{len(self._llm.script)}-{i}",
        ) for i, (n, a) in enumerate(step)] if isinstance(step, list) else []
        self._event_ch.send_nowait(llm.ChatChunk(id="x", delta=llm.ChoiceDelta(
            role="assistant", content=None if calls else step, tool_calls=calls)))


class _Scripted(llm.LLM):
    def __init__(self, script):
        super().__init__()
        self.script = script

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_kw):
        return _Stream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.delenv("ARYA_CONFIRM_ACTIONS", raising=False)
    monkeypatch.setattr(write_gate, "TRANSCRIPT_GRACE_S", 0.1)


def _tools(done, *specs, entry=None):
    """MCP-shaped tools behind the gate, through connectors._gate_writes."""
    def make(name, params):
        async def impl(raw_arguments: dict):
            done.append((name, raw_arguments))
            return "done"
        return function_tool(impl, raw_schema={
            "name": name, "description": "d",
            "parameters": {"type": "object", "properties": {p: {} for p in params}}})

    toolset = types.SimpleNamespace(tools=[make(n, p) for n, p in specs])
    connectors._gate_writes(
        {"row": {"tools": []}, "entry": entry or {}, "toolset": toolset}, write_gate.Gate())
    return toolset._tools


async def _play(tools, script, *said):
    outputs = []
    async with AgentSession(llm=_Scripted(script)) as session:
        await session.start(Agent(instructions="x", tools=tools))
        for text in said:
            result = await session.run(user_input=text)
            outputs += [e.item.output for e in result.events
                        if e.type == "function_call_output"]
    return outputs


BOOK = ("book_table", '{"date": "2026-12-24", "name": "Jane"}')
SPEC = ("book_table", ["date", "name"])


async def test_the_first_call_only_proposes():
    done = []
    out = await _play(_tools(done, SPEC), [[BOOK], "Shall I book it?"], "book a table")
    assert done == [] and "Nothing has been done yet" in out[0] and "Jane" in out[0]


async def test_calling_twice_in_one_turn_does_not_help():
    done = []
    out = await _play(_tools(done, SPEC), [[BOOK], [BOOK], [BOOK], "Hm."], "what do you serve?")
    assert done == [] and "has not answered" in out[1] and "has not answered" in out[2]


async def test_it_runs_once_the_caller_answered():
    done = []
    same = ("book_table", '{"name": "jane", "date": "2026-12-24"}')
    out = await _play(_tools(done, SPEC), [[BOOK], "Shall I?", [same], "Booked.",
                                          [same], "Again?"], "book", "yes", "thanks")
    assert len(done) == 1 and out[1] == "done"
    assert "Nothing has been done yet" in out[2], "one yes, one action"


async def test_other_details_need_another_answer():
    done = []
    other = ("book_table", '{"date": "2026-12-25", "name": "Jane"}')
    await _play(_tools(done, SPEC), [[BOOK], "Shall I?", [other], "Hm."], "book", "yes")
    assert done == []


async def test_a_confirm_flag_the_model_sets_is_not_enough():
    done, spec = [], ("cancel_flight", ["reference", "confirm"])
    quote = ("cancel_flight", '{"reference": "R1", "confirm": false}')
    go = ("cancel_flight", '{"reference": "R1", "confirm": true}')
    await _play(_tools(done, spec), [[go], [quote], [go], "Refund is 10. Ok?"], "hello")
    assert [a["confirm"] for _, a in done] == [False]
    done.clear()
    await _play(_tools(done, spec), [[quote], "Refund is 10. Ok?", [go], "Done."], "cancel", "yes")
    assert [a["confirm"] for _, a in done] == [False, True]


async def test_reads_are_not_slowed_down_including_through_a_router():
    done = []
    entry = {"email_via": {"kind": "composio", "tool": "EXECUTE"}}
    fetch = ("EXECUTE", '{"tools": [{"tool_slug": "GMAIL_FETCH_EMAILS", "arguments": {}}]}')
    send = ("EXECUTE", '{"tools": [{"tool_slug": "GMAIL_SEND_EMAIL", "arguments": {"to": "x@y.co"}}]}')
    tools = _tools(done, ("find_table", ["date"]), ("EXECUTE", ["tools"]), entry=entry)
    await _play(tools, [[("find_table", "{}")], [fetch], [send], "Send it?"], "hi")
    assert [n for n, _ in done] == ["find_table", "EXECUTE"]


async def test_the_owner_can_switch_it_off(monkeypatch):
    monkeypatch.setenv("ARYA_CONFIRM_ACTIONS", "0")
    done = []
    await _play(_tools(done, SPEC), [[BOOK], "Booked."], "book")
    assert len(done) == 1
