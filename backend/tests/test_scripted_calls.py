"""Scripted test calls (src/test_calls.py): the file, the checks, and above
all that a test cannot reach a real tool, a connector or the database.
Everything runs on a scripted model: no key, no network."""

import asyncio
import json
import pathlib
import re
import socket
import types

import httpx
import pytest
from livekit.agents import AgentSession
from livekit.agents.llm import ToolContext
from test_call_lifecycle import Ctx, world  # noqa: F401 (world is a fixture)
from test_write_gate import _Scripted

import agent
import catalog
import config
import connectors
import db
import providers
import test_calls
import tools as tools_mod
import write_gate

BACKEND = pathlib.Path(__file__).resolve().parent.parent
EXAMPLE = BACKEND / "agents" / "test-calls" / "appointments.json"
KEYS = {"openai": "sk-test"}


def _cfg(**over):
    return {"id": "a1", "name": "Mia", "provider": "openai", "instructions": "You are {agent_name}.",
            "greeting": "Hello there.", "tools": {"appointments": True}, **over}


def _set(*turns, results=None, **test):
    return {"tool_results": results or {}, "tests": [
        {"id": "t1", "title": "A test", "turns": list(turns), **test}]}


@pytest.fixture
def model(monkeypatch):
    """The real build_session with a scripted model put in. Each test in a
    set takes the next script."""
    scripts, sessions, real = [], [], providers.build_session

    def build(cfg, keys, **kw):
        assert kw["text_only"] is True
        session = real(cfg, keys, **kw)
        session._llm = _Scripted(scripts.pop(0))
        sessions.append(session)
        return session

    monkeypatch.setattr(providers, "build_session", build)
    # The OpenAI client says hello to OpenAI as soon as a session is made.
    monkeypatch.setattr(providers.openai.LLM, "prewarm", lambda *_a, **_kw: None)
    monkeypatch.setattr(write_gate, "TRANSCRIPT_GRACE_S", 0.1)
    monkeypatch.setattr(catalog, "openai_retired", lambda m, today=None: False)
    return types.SimpleNamespace(scripts=scripts, sessions=sessions)


@pytest.fixture
def sealed(monkeypatch):
    """Any use of the database, the metrics log or the network is recorded."""
    used = []

    def refuse(what):
        def call(*_a, **_kw):
            used.append(what)
            raise AssertionError(f"a test call used {what}")
        return call

    monkeypatch.setattr(db, "get_pool", refuse("the database"))
    monkeypatch.setattr(agent, "_log_rag", refuse("rag_events"))
    monkeypatch.setattr(agent, "_retrieve", refuse("the document store"))
    monkeypatch.setattr(httpx.AsyncClient, "send", refuse("the network"))
    monkeypatch.setattr(httpx.Client, "send", refuse("the network"))
    monkeypatch.setattr(socket, "getaddrinfo", refuse("the network"))
    monkeypatch.setattr(connectors, "call_tool", refuse("a connector"))
    monkeypatch.setattr(connectors, "build_toolsets", refuse("a connector"))
    monkeypatch.setattr(connectors, "ensure_fresh_token", refuse("a connector"))
    return used


# ── the file ─────────────────────────────────────────────────────────────


def test_the_example_set_fits_its_template():
    data = test_calls.load_set(EXAMPLE)
    assert len(data["tests"]) == 5
    names = connectors.native_tool_names(
        tools_mod.build_tools(config.load_template("appointments"), KEYS))
    assert test_calls.tool_problems(data, sorted(names)) == []


@pytest.mark.parametrize("change, said", [
    (lambda t: t.pop("title"), 'Test "t1" needs a "title"'),
    (lambda t: t.pop("id"), 'Test number 1 needs an "id"'),
    (lambda t: t.update(turns=[]), 'Test "t1" needs a "turns" list'),
    (lambda t: t["turns"][1].pop("caller"), 'Test "t1", turn 2 needs "caller"'),
    (lambda t: t["turns"][1].update(tool_must_run=["x"]), 'Did you mean "tools_must_run"?'),
    (lambda t: t["turns"][0].update(answer_has_any="ten"),
     'Test "t1", turn 1: "answer_has_any" must be a list'),
    (lambda t: t["turns"][0].update(answer_has_all=[]), "at least one"),
    (lambda t: t["turns"][0].pop("answer_has_all"), "checks nothing"),
    (lambda t: t.update(tool_results={"x": ""}), 'the result for tool "x" is empty'),
])
def test_a_mistake_is_named_by_test_and_turn(change, said):
    data = _set({"caller": "a", "answer_has_all": ["b"]}, {"caller": "c"})
    assert test_calls.set_problems(data) == []
    change(data["tests"][0])
    problems = test_calls.set_problems(data)
    assert len(problems) == 1 and said in problems[0]


def test_every_mistake_is_reported_at_once():
    data = _set({"caller": ""}, {"answer_has_all": ["b"]})
    data["tests"].append(dict(data["tests"][0]))
    problems = "\n".join(test_calls.set_problems(data))
    assert "turn 1" in problems and "turn 2" in problems and "used twice" in problems


@pytest.mark.parametrize("text, said", [
    ('{"tests": [\n  {"id": "a",}\n]}', "line 2"),
    ('{"tests": [{"id": "a", "id": "b"}]}', '"id" is written twice'),
    ("[]", 'with a "tests" list'),
    ('{"tests": []}', "at least one test"),
])
def test_a_file_that_is_not_a_set_says_why(tmp_path, text, said):
    path = tmp_path / "set.json"
    path.write_text(text)
    with pytest.raises(test_calls.SetError) as e:
        test_calls.load_set(path)
    assert said in str(e.value)
    with pytest.raises(test_calls.SetError):
        test_calls.load_set(tmp_path / "missing.json")


# ── the words ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("answer, phrase, found", [
    ("I have Ten a.m. free.", "10 AM", True),
    ("I have 10 AM free.", "ten am", True),
    ("Your reference is AP-4-8-2-1.", "AP-4821", True),
    ("That is 5,000 rupees.", "five thousand", True),
    ("It’s   free", "it's free", True),
    ("You are booked.", "book", False),
    ("It is 15 dollars.", "5", False),
    ("Pay $25 now.", "$25", True),
    ("价格是10元", "10", True),
])
def test_words_are_compared_as_a_person_would(answer, phrase, found):
    assert test_calls.says(answer, phrase) is found


# ── one call ─────────────────────────────────────────────────────────────


async def test_a_call_is_played_and_checked(model, sealed):
    model.scripts.append([
        [("check_openings", '{"service": "cleaning", "date": "Friday"}')], "I have 2 PM.",
        "Bye."])
    report = await test_calls.run_set(_cfg(), KEYS, _set(
        {"caller": "A cleaning on Friday?", "tools_must_run": ["check_openings"],
         "tools_must_not_run": ["book_appointment"], "answer_has_all": ["2 PM"],
         "answer_has_any": ["2 PM", "4 PM"], "answer_has_none": ["10 AM"]},
        {"caller": "Thanks, bye."},
        results={"check_openings": {"free": ["2 PM"]}}))
    assert report["ok"] and report["passed"] == report["total"] == report["need"] == 1
    assert report["agent"]["provider"] == "openai"
    first, last = report["tests"][0]["turns"]
    assert first["answer"] == "I have 2 PM." and first["seconds"] >= 0
    assert first["tools_ran"] == [{
        "tool": "check_openings", "arguments": {"service": "cleaning", "date": "Friday"},
        "result_given": True}]
    assert last["answer"] == "Bye." and last["tools_ran"] == []
    # What the model was given: the made-up result, after the greeting.
    items = model.sessions[0].history.items
    assert [i.output for i in items if i.type == "function_call_output"] == ['{"free": ["2 PM"]}']
    json.dumps(report)
    assert sealed == []


async def test_each_failed_check_is_named(model, sealed):
    model.scripts.append([[("cancel_appointment", '{"reference": "AP-1"}')], "Cancelled it."])
    report = await test_calls.run_set(_cfg(), KEYS, _set(
        {"caller": "Hi", "tools_must_run": ["list_services"],
         "tools_must_not_run": ["cancel_appointment"], "answer_has_all": ["hello"],
         "answer_has_any": ["a1", "b2"], "answer_has_none": ["cancelled"]}))
    assert report["tests"][0]["turns"][0]["failed"] == [
        'tool "list_services" did not run',
        'tool "cancel_appointment" ran and must not',
        'the answer does not say "hello"',
        'the answer says none of: "a1", "b2"',
        'the answer says "cancelled" and must not',
    ]
    assert not report["ok"] and report["failed"] == 1


async def test_a_tool_without_a_result_says_so(model, sealed):
    model.scripts.append([[("list_services", "{}")], "I cannot look that up."])
    report = await test_calls.run_set(_cfg(), KEYS, _set(
        {"caller": "What do you do?", "tools_must_run": ["list_services"]}))
    turn = report["tests"][0]["turns"][0]
    assert turn["passed"] and turn["no_result_for"] == ["list_services"]
    outputs = [i.output for i in model.sessions[0].history.items
               if i.type == "function_call_output"]
    assert outputs == [test_calls.NO_RESULT] and "No test result was given" in outputs[0]


async def test_buttons_are_part_of_the_answer(model, sealed):
    ask = json.dumps({"question": "Which time?", "choices": ["10 AM", "2 PM | Dr Khan"]})
    model.scripts.append([[("ask_choice", ask)], "Which time suits you?"])
    report = await test_calls.run_set(_cfg(), KEYS, _set(
        {"caller": "Times?", "answer_has_all": ["10 AM", "Dr Khan"]}))
    turn = report["tests"][0]["turns"][0]
    assert turn["passed"] and turn["buttons"] == ["10 AM", "2 PM Dr Khan"]
    assert turn["no_result_for"] == []


async def test_a_result_in_a_test_wins_over_the_set(model, sealed):
    call = [[("list_services", "{}")], "ok"]
    model.scripts += [list(call), list(call)]
    data = _set({"caller": "a", "answer_has_all": ["ok"]}, results={"list_services": "set"})
    data["tests"].append({**data["tests"][0], "id": "t2",
                          "tool_results": {"list_services": "test"}})
    await test_calls.run_set(_cfg(), KEYS, data)
    # Two calls, two sessions: nothing from the first is in the second.
    assert [[i.output for i in s.history.items if i.type == "function_call_output"]
            for s in model.sessions] == [["set"], ["test"]]


async def test_a_model_that_fails_or_hangs_fails_the_test_and_not_the_run(
        model, sealed, monkeypatch):
    monkeypatch.setattr(test_calls, "TURN_TIMEOUT_S", 0.3)
    hang = asyncio.Event()

    class Hangs(_Scripted):
        def chat(self, **kw):
            stream = super().chat(**kw)

            async def never():
                await hang.wait()
            stream._run = never
            return stream

    build = providers.build_session

    def second_hangs(cfg, keys, **kw):
        session = build(cfg, keys, **kw)
        if len(model.sessions) == 2:
            session._llm = Hangs([])
        return session

    monkeypatch.setattr(providers, "build_session", second_hangs)
    model.scripts += [[], [], ["fine"]]  # an empty script raises in the model
    turns = [{"caller": "a", "answer_has_all": ["fine"]}, {"caller": "b"}]
    data = _set(*turns)
    data["tests"] += [{"id": "t2", "title": "x", "turns": turns},
                      {"id": "t3", "title": "x", "turns": turns[:1]}]
    report = await asyncio.wait_for(test_calls.run_set(_cfg(), KEYS, data, need=1), 30)
    broke, hung, fine = report["tests"]
    assert "the model did not answer" in broke["turns"][0]["failed"][0]
    assert "no answer after" in hung["turns"][0]["failed"][0]
    assert broke["turns_not_played"] == hung["turns_not_played"] == 1
    assert fine["passed"] and report["ok"] and report["passed"] == 1


# ── what the set may not get wrong about the agent ───────────────────────


@pytest.mark.parametrize("data", [
    _set({"caller": "a", "tools_must_not_run": ["book_apointment"]}),
    _set({"caller": "a", "answer_has_all": ["b"]}, results={"book_apointment": "x"}),
])
async def test_a_tool_the_agent_does_not_have_stops_the_run(model, data):
    with pytest.raises(test_calls.SetError) as e:
        await test_calls.run_set(_cfg(), KEYS, data)
    assert 'Did you mean "book_appointment"?' in str(e.value) and not model.sessions


async def test_no_key_or_an_impossible_target_stops_the_run(model):
    data = _set({"caller": "a", "answer_has_all": ["b"]})
    with pytest.raises(test_calls.SetError, match="API key is missing"):
        await test_calls.run_set(_cfg(), {}, data)
    for need in (0, 2):
        with pytest.raises(test_calls.SetError, match="must pass"):
            await test_calls.run_set(_cfg(), KEYS, data, need=need)
    assert not model.sessions


# ── nothing real can run ─────────────────────────────────────────────────

ALL_ON = dict.fromkeys(("weather", "web_search", "booking", "travel", "hotels",
                        "places", "appointments", "orders"), True)
ALL_KEYS = {**KEYS, "serpapi": "k", "mem0": "k"}


def _attached(type_id, *tools):
    return {"connection_id": f"conn-{type_id}", "type": type_id, "allowed_tools": list(tools)}


def _row(type_id, *tools, **over):
    return {"id": f"conn-{type_id}", "type": type_id, "name": type_id, "config": {},
            "tools": [{"name": t, "description": f"about {t}"} for t in tools], **over}


@pytest.mark.parametrize("shop", ["", "postgresql://shop@127.0.0.1:1/shop"])
async def test_no_tool_of_any_desk_reaches_its_own_code(model, sealed, monkeypatch, shop):
    monkeypatch.setenv(tools_mod.SHOP_DSN_ENV, shop)
    cfg = _cfg(tools=ALL_ON, search={"provider": "serpapi"},
               memory={"enabled": True}, rag={"enabled": True})
    results = test_calls._Results({})
    _, tools, notes = await test_calls._assemble(cfg, ALL_KEYS, None, results)
    assert len(tools) > 15 and len(notes) == 2
    for tool in tools:
        assert tool._func.__module__ == "test_calls"
        assert tool.__wrapped__ is tool._func and not hasattr(tool._func, "__wrapped__")
    # And through the model: every one is called, with made-up arguments.
    steps = []
    for tool in ToolContext(tools).parse_function_tools("openai", strict=False):
        spec = tool["function"]
        args = {name: _made_up(p) for name, p in spec["parameters"].get("properties", {}).items()}
        steps.append([(spec["name"], json.dumps(args))])
    # One turn may hold only so many tool steps, so one turn per tool.
    model.scripts.append([part for step in steps for part in (step, "ok")])
    data = _set(*[{"caller": "go", "answer_has_all": ["ok"]} for _ in steps])
    report = await test_calls.run_set(cfg, ALL_KEYS, data)
    turns = report["tests"][0]["turns"]
    reached = {t["tool"] for turn in turns for t in turn["tools_ran"]}
    waiting = {name for turn in turns for name in turn["tools_held"]}
    assert waiting == ({"start_return"} if shop else set())
    assert reached | waiting == {t.info.name for t in tools}
    assert sealed == []


def _made_up(schema):
    kind = schema.get("type") or next(
        (o.get("type") for o in schema.get("anyOf", []) if o.get("type") != "null"), "string")
    return {"integer": 1, "number": 1.0, "boolean": True, "object": {},
            "array": ["one", "two"]}.get(kind, "x")


async def test_a_connector_is_never_contacted_and_still_asks_first(model, sealed):
    """Cal.com's own definitions come from Arya's code. A booking waits for
    the caller, as on a call, and only then gets the made-up result."""
    cfg = _cfg(connectors=[_attached("calcom", "find_slots", "book_appointment"),
                           _attached("generic_mcp", "get_price")])
    rows = {r["id"]: r for r in (_row("calcom", "find_slots", "book_appointment"),
                                 _row("generic_mcp", "get_price"))}
    instructions, tools, notes = await test_calls._assemble(
        cfg, KEYS, rows, test_calls._Results({}))
    by_name = {t.info.name: t for t in tools}
    # The sample desk is replaced, as on a call.
    assert set(by_name) == {"ask_choice", "find_slots", "book_appointment", "get_price"}
    booking = by_name["book_appointment"].info.raw_schema
    assert "email" in booking["parameters"]["properties"] and "two steps" in booking["description"]
    assert by_name["get_price"].info.raw_schema["description"] == "about get_price"
    assert "# Connected systems" in instructions and "generic_mcp" in notes[0]

    args = json.dumps({k: "x" for k in booking["parameters"]["required"]
                       if not k.startswith("lk_agents")})
    book = [("book_appointment", args)]
    model.scripts.append([book, "Shall I book it?", book, "Booked."])
    report = await test_calls.run_set(cfg, KEYS, _set(
        {"caller": "Book it", "tools_must_not_run": ["book_appointment"]},
        {"caller": "Yes", "tools_must_run": ["book_appointment"]},
        results={"book_appointment": "Done."}), rows=rows)
    first, second = report["tests"][0]["turns"]
    assert "Nothing has been done yet" in first["tools_held"]["book_appointment"]
    assert first["passed"] and second["passed"] and sealed == []


async def test_a_connector_that_a_call_would_skip_is_skipped(sealed):
    cfg = _cfg(connectors=[_attached("calcom", "find_slots")])
    results = test_calls._Results({})
    for rows in ({}, {"conn-calcom": _row("calcom", "find_slots", status="needs_auth")}):
        instructions, tools, notes = await test_calls._assemble(cfg, KEYS, rows, results)
        assert [t.info.name for t in tools] == ["ask_choice"]
        assert "NOT available on this call" in instructions and "Not available" in notes[0]
    # No database: the names in the agent's own file are enough.
    _, tools, _ = await test_calls._assemble(cfg, KEYS, None, results)
    assert "find_slots" in [t.info.name for t in tools]


async def test_documents_are_not_searched_and_the_agent_is_told(model, sealed):
    model.scripts.append(["I do not have that.", "Bye."])
    await test_calls.run_set(_cfg(rag={"enabled": True}), KEYS, _set(
        {"caller": "What is your refund policy?", "answer_has_all": ["not"]},
        {"caller": "Thanks, bye."}))
    first, last = [i.text_content for i in model.sessions[0].history.items
                   if i.type == "message" and i.role == "user"]
    assert catalog.get("prompt_blocks")["rag_none_found_no_web"] in first
    assert last == "Thanks, bye." and sealed == []


async def test_the_database_is_opened_read_only_and_closed(monkeypatch):
    opened = {}

    class Conn:
        async def fetch(self, sql, *_a):
            assert sql.startswith("SELECT")
            return [] if "catalogs" in sql else [
                {"id": "conn-1", "type": "calcom", "name": "Clinic", "tools": "[]",
                 "config": "{}", "secret": '{"token": "cal_live_x"}'}]

        async def close(self):
            opened["closed"] = True

    async def connect(_dsn, **kw):
        opened.update(kw)
        return Conn()

    monkeypatch.setattr(test_calls.asyncpg, "connect", connect)
    rows, notes = await test_calls.saved_settings(
        {"connectors": [{"connection_id": "conn-1"}]})
    assert opened["server_settings"] == {"default_transaction_read_only": "on"}
    assert opened["closed"] and notes == []
    assert rows["conn-1"]["name"] == "Clinic" and "secret" not in rows["conn-1"]
    monkeypatch.undo()
    rows, notes = await test_calls.saved_settings({})  # conftest: nothing answers
    assert rows is None and "could not be reached" in notes[0]


# ── the same agent as on a call ──────────────────────────────────────────


@pytest.mark.parametrize("name", sorted(t["id"] for t in config.list_templates()))
async def test_a_test_call_sees_what_a_real_call_sees(world, name):  # noqa: F811
    """Instructions and tool definitions, against the worker's own setup."""
    world.cfg = {**config.load_template(name), "id": "a1", "name": "Mia",
                 "provider": "openai", "connectors": [_attached("calcom", "find_slots")]}
    await agent.my_agent(Ctx())
    session: AgentSession = world.sessions[0]
    live = session.current_agent
    instructions, tools, _ = await test_calls._assemble(
        world.cfg, KEYS, {}, test_calls._Results({}))

    def timeless(text):
        return re.sub(r"Right now it is .*? UTC", "", str(text))

    def schemas(given):
        return ToolContext(given).parse_function_tools("openai", strict=True)

    assert timeless(instructions) == timeless(live.instructions)
    assert schemas(tools) == schemas(live.tools)
    await session.aclose()


# ── the command ──────────────────────────────────────────────────────────


@pytest.fixture
def command(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(BACKEND / "scripts"))
    import run_test_calls

    async def no_database(_cfg):
        return None, []

    monkeypatch.setattr(test_calls, "saved_settings", no_database)
    monkeypatch.setattr(config, "load_keys", lambda: KEYS)
    monkeypatch.setattr(config, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    return run_test_calls.main


async def test_the_command_reports_and_sets_the_exit_code(model, sealed, command, tmp_path,
                                                          capsys):
    path = tmp_path / "set.json"
    data = _set({"caller": "a", "answer_has_all": ["yes"]})
    data["tests"].append({**data["tests"][0], "id": "t2"})
    path.write_text(json.dumps(data))
    argv = ["--agent", "appointments", "--set", str(path)]

    model.scripts += [["yes"], ["no"]]
    assert await command(argv) == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and 'failed: the answer does not say "yes"' in out
    assert "2 calls, 1 passed, 1 failed. Needed: 2. Result: FAIL" in out
    saved = json.loads((tmp_path / "metrics" / "test-calls-set.json").read_text())
    assert saved["passed"] == 1 and saved["tests"][1]["turns"][0]["answer"] == "no"

    model.scripts += [["yes"], ["no"]]
    report = tmp_path / "out" / "r.json"
    assert await command([*argv, "--need", "1", "--report", str(report)]) == 0
    assert json.loads(report.read_text())["ok"] is True


async def test_the_command_says_why_it_did_not_run(command, tmp_path, capsys):
    path = tmp_path / "set.json"
    path.write_text(json.dumps(_set({"caller": "a"})))
    assert await command(["--agent", "appointments", "--set", str(path)]) == 2
    assert "checks nothing" in capsys.readouterr().err
    assert await command(["--agent", "nobody", "--set", str(EXAMPLE)]) == 2
    assert "no agent or template 'nobody'" in capsys.readouterr().err
