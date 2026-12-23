"""A write tool runs only after the caller answered, whatever the model does.

The model here is a script: it calls exactly what each test tells it to,
which is what a model that has read a hostile document does. The session,
the turns and the tool plumbing are LiveKit's own."""

import asyncio
import time
import types

import pytest
from livekit.agents import Agent, AgentSession, function_tool, llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

import catalog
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
    ours = {"url_source": "sidecar", "write_tools": ["cancel_flight"]}
    quote = ("cancel_flight", '{"reference": "R1", "confirm": false}')
    go = ("cancel_flight", '{"reference": "R1", "confirm": true}')
    await _play(_tools(done, spec, entry=ours), [[go], [quote], [go], "Refund is 10. Ok?"], "hello")
    assert [a["confirm"] for _, a in done] == [False]
    done.clear()
    await _play(_tools(done, spec, entry=ours), [[quote], "Refund is 10. Ok?", [go], "Done."], "cancel", "yes")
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


async def test_somebody_elses_confirm_argument_is_not_the_quote():
    done, spec = [], ("refund_order", ["order", "confirm"])
    await _play(_tools(done, spec), [[("refund_order", '{"order": "1"}')], "Sure?"], "hi")
    assert done == []


async def test_a_declined_proposal_cannot_be_used_later():
    done = []
    other = ("book_table", '{"date": "2026-12-25", "name": "Jane"}')
    await _play(_tools(done, SPEC), [[BOOK], "The 24th?", [other], "The 25th?", [BOOK], "Hm."],
                "book", "no, the 25th", "yes")
    assert done == []


async def test_two_things_can_be_agreed_in_one_answer():
    done = []
    other = ("book_table", '{"date": "2026-12-25", "name": "Jane"}')
    await _play(_tools(done, SPEC), [[BOOK, other], "Both?", [BOOK, other], "Done."],
                "book both", "yes")
    assert sorted(a["date"] for _, a in done) == ["2026-12-24", "2026-12-25"]


async def test_identical_calls_waiting_together_run_once():
    ctx = types.SimpleNamespace(session=types.SimpleNamespace(
        current_agent=types.SimpleNamespace(chat_ctx=types.SimpleNamespace(items=[]))))
    gate = write_gate.Gate()
    await gate.check(ctx, "book", {"d": "1"})

    async def answer():
        ctx.session.current_agent.chat_ctx.items = [
            types.SimpleNamespace(role="assistant", created_at=time.time() + 1),
            types.SimpleNamespace(role="user")]

    out = await asyncio.gather(
        gate.check(ctx, "book", {"d": "1"}), gate.check(ctx, "book", {"d": "1"}), answer())
    assert out[0] is None and "did nothing" in out[1]


SAME = [
    ({"at": "2026-12-24T15:00:00Z"}, {"at": "2026-12-24T15:00:00+00:00"}),
    ({"at": "2026-12-24T15:00:00Z"}, {"at": "2026-12-24T16:00:00.000+01:00"}),
    ({"name": "Jane  Smith"}, {"name": "jane smith", "phone": ""}),
    ({"d": "24", "notes": "By the window"}, {"d": 24, "notes": "Wants a window seat"}),
    ({"d": "24", "bookingNotes": "x"}, {"d": "24"}),
    ({"to": "a@b.co", "body": "Hello. " * 12}, {"to": "a@b.co", "body": "Hi there! " * 9}),
    ({"tools": [{"tool_slug": "A_SEND", "arguments": {"to": "a"}}], "current_step": "ONE"},
     {"tools": [{"tool_slug": "A_SEND", "arguments": {"to": "a"}}], "thought": "go"}),
]
DIFFERENT = [
    ({"at": "2026-12-24T15:00:00+05:00"}, {"at": "2026-12-24T15:00:00-05:00"}),
    ({"at": "2026-12-24T15:00:00"}, {"at": "2026-12-24T15:00:00Z"}),
    ({"amount": "1.50"}, {"amount": "150"}),
    ({"to": "a.b@c.co"}, {"to": "ab@c.co"}),
    ({"code": "007"}, {"code": "7"}),
    ({"sql": "DELETE FROM a WHERE id = 1 " + "x" * 60},
     {"sql": "DELETE FROM b WHERE id = 1 " + "x" * 60}),
    ({"notes": "Call back"}, {"notes": "Do not call"}),
    ({"channel": "general", "text": "Yes"}, {"channel": "general", "text": "No"}),
    ({"name": "a", "tools": ["x"]}, {"name": "b", "tools": ["x"]}),
    ({"tools": [{"tool_slug": "A_SEND", "arguments": {"to": "a"}}]},
     {"tools": [{"tool_slug": "A_SEND", "arguments": {"to": "b"}}]}),
]


@pytest.mark.parametrize("a,b", SAME)
def test_the_same_details_written_differently(a, b):
    assert write_gate._key("t", a) == write_gate._key("t", b)


@pytest.mark.parametrize("a,b", DIFFERENT)
def test_details_that_matter_are_compared(a, b):
    assert write_gate._key("t", a) != write_gate._key("t", b)


def test_only_what_is_clearly_a_read_skips_the_question():
    for name in ("refund_order", "pay_invoice", "make_reservation", "refundOrder",
                 "COMPOSIO_REMOTE_WORKBENCH", "SUPABASE_BETA_RUN_SQL_QUERY",
                 "PAY_AND_GET_RECEIPT", "order_status", "get_and_delete"):
        assert connectors.needs_answer(name, {}, {}), name
    for name in ("search_products", "getOrder", "GOOGLECALENDAR_FIND_EVENT",
                 "STRIPE_GET_REFUND", "COMPOSIO_SEARCH_TOOLS",
                 "compute_routes", "lookup_weather", "suggest_time", "stripe_api_read"):
        assert not connectors.needs_answer(name, {}, {}), name
    # Vendors write names in every style, and many hold a reading word too.
    for name in ("notion-create-view", "createListItem", "update-list", "check_in_guest",
                 "getOrCreateContact", "save_view", "clear_list", "sync_list",
                 "find_and_replace", "void_check", "schedule_show", "rename_view"):
        assert connectors.needs_answer(name, {}, {}), name
    for name in ("notion-search", "list-check-ins", "get_search_and_filter_options"):
        assert not connectors.needs_answer(name, {}, {}), name
    # The badge in the builder, which also decides what is ticked by itself.
    for name in ("notion-create-view", "createListItem", "save_view"):
        assert connectors.is_write_tool(name, None, {}), name
    assert not connectors.needs_answer("order_status", {"read_only": True}, {})
    assert connectors.needs_answer("get_x", {"write": True}, {})


def test_reads_of_aryas_own_servers_are_never_held_back():
    for entry in catalog.SEEDS["connectors"]:
        if connectors.is_sidecar(entry):
            for name in READS.get(entry["id"], ()):
                assert not connectors.needs_answer(name, {}, entry), name
            for name in entry["write_tools"]:
                assert connectors.needs_answer(name, {}, entry), name


READS = {
    "calcom": ("list_services", "find_slots", "business_hours", "find_my_bookings"),
    "postgres": ("list_tables", "describe_table", "run_query"),
    "duffel": ("search_flights", "flight_details", "search_hotels", "hotel_rates",
               "find_bookings", "plan_trip", "plan_activity", "trip_summary"),
}


async def test_the_agent_is_told_to_ask_only_once():
    """Prompts say "get a yes, then book". The note that replaces that has to
    come after them, and on the tool itself."""
    tools = _tools([], SPEC)
    assert "asked once" in tools[0].info.raw_schema["description"]
    entry = next(e for e in catalog.SEEDS["connectors"] if e["id"] == "calcom")
    live = {"entry": entry, "row": {"name": "Cal"}, "attachment": {}, "gated": ["book_appointment"],
            "tool_names": ["book_appointment"]}
    block = connectors.prompt_block([live])
    assert block.index("loud before book_appointment") < block.index("asked only once")
