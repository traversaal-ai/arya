"""Scripted test calls: is this agent still saying and doing the right thing?

A set is a JSON file somebody who does not write code can read: what the
caller says, which tools must or must not run, which words must or must not
be in the answer, and made-up tool results. run_set() plays each test as a
short text conversation with the agent's real instructions, model and tool
definitions, and says pass or fail. The command is
scripts/run_test_calls.py, the guide docs/TEST-CALLS.md.

It tests words and tool use. It does not test hearing, voice, speed on a
phone line, or the phone menu.

What a test can never do is up to this file, not to the set:

  - No real tool. Every tool the agent would have is rebuilt here with the
    same definition and a new body that only looks up a made-up result
    (_stand_in). The real function is not kept, so there is nothing to
    reach by accident: a tool without a result says so.
  - No connector is contacted. Definitions come from Arya's own code, or
    from the names stored when the connection was saved.
  - Nothing is stored. The one database connection is opened read only,
    before the first test, and closed again. Memory and the document lookup
    (which logs to rag_events) are left out.

_assemble() repeats the setup order of agent._run_call, which cannot be
called without a room. test_scripted_calls.py compares the two, so a change
there that is missing here fails a test.
"""

import asyncio
import contextlib
import datetime
import difflib
import inspect
import json
import logging
import pathlib
import re
import time
import types
from typing import get_type_hints

import asyncpg
from livekit.agents import RunContext, function_tool
from livekit.agents import llm as lk_llm

import agent as worker
import catalog
import config
import connectors
import itinerary_email
import providers
import tools as tools_mod
import trip_planner
import write_gate

logger = logging.getLogger("test_calls")

NO_RESULT = (
    "No test result was given for this tool, so nothing was looked up,"
    " changed or sent. Tell the caller you cannot do this right now."
)
# One turn, tool calls included. A call where the caller waits this long is
# lost anyway.
TURN_TIMEOUT_S = 60.0

_SET_KEYS = ("name", "tool_results", "tests")
_TEST_KEYS = ("id", "title", "tool_results", "turns")
_TOOL_CHECKS = ("tools_must_run", "tools_must_not_run")
_WORD_CHECKS = ("answer_has_all", "answer_has_any", "answer_has_none")
_CHECKS = _TOOL_CHECKS + _WORD_CHECKS


# ─── the file ───────────────────────────────────────────────────────────────

class SetError(Exception):
    """A set that cannot be run. `problems` are plain sentences, all of them
    at once, so the file is corrected in one go."""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


def load_set(path) -> dict:
    path = pathlib.Path(path)

    def no_repeats(pairs):
        # json keeps the last of two equal names, so the first check would
        # be dropped without a word.
        out = {}
        for key, value in pairs:
            if key in out:
                raise SetError([f'"{key}" is written twice in the same block.'
                                " Put everything for it in one place."])
            out[key] = value
        return out

    try:
        data = json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=no_repeats)
    except (OSError, UnicodeDecodeError) as e:
        raise SetError([f"{path} could not be read: {e}"]) from None
    except json.JSONDecodeError as e:
        raise SetError([
            f"{path.name} is not valid JSON at line {e.lineno}, column"
            f" {e.colno}: {e.msg}. The usual cause is a missing or extra comma"
            " or quote on that line or the one before it."]) from None
    if problems := set_problems(data):
        raise SetError(problems)
    return data


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _unknown(where: str, block: dict, known: tuple) -> list[str]:
    """A misspelt check would otherwise be a check that never fails."""
    out = []
    for key in block:
        if key not in known:
            close = difflib.get_close_matches(str(key), known, n=1)
            out.append(f'{where}: "{key}" is not a known setting. ' + (
                f'Did you mean "{close[0]}"?' if close
                else "Known: " + ", ".join(known) + "."))
    return out


def _result_problems(where: str, block: dict) -> list[str]:
    results = block.get("tool_results", {})
    if not isinstance(results, dict):
        return [f'{where}: "tool_results" must list tools as "tool name": "result".']
    return [f'{where}: the result for tool "{name}" is empty.'
            for name, value in results.items()
            if value is None or value == "" or (isinstance(value, str) and not value.strip())]


def set_problems(data) -> list[str]:
    if not isinstance(data, dict):
        return ["The file must be one block in { } with a \"tests\" list."]
    out = _unknown("The set", data, _SET_KEYS) + _result_problems("The set", data)
    tests = data.get("tests")
    if not isinstance(tests, list) or not tests:
        return [*out, 'The set needs a "tests" list with at least one test.']
    seen = set()
    for n, test in enumerate(tests, 1):
        where = f"Test number {n}"
        if not isinstance(test, dict):
            out.append(f"{where} must be a block in {{ }}.")
            continue
        if _text(test.get("id")):
            where = f'Test "{test["id"]}"'
            if test["id"] in seen:
                out.append(f"{where}: this id is used twice. Give each test its own.")
            seen.add(test["id"])
        else:
            out.append(f'{where} needs an "id", a short name in quotes.')
        if not _text(test.get("title")):
            out.append(f'{where} needs a "title" that says what it checks.')
        out += _unknown(where, test, _TEST_KEYS) + _result_problems(where, test)
        turns = test.get("turns")
        if not isinstance(turns, list) or not turns:
            out.append(f'{where} needs a "turns" list with at least one turn.')
            continue
        checks = 0
        for t, turn in enumerate(turns, 1):
            at = f"{where}, turn {t}"
            if not isinstance(turn, dict):
                out.append(f"{at} must be a block in {{ }}.")
                continue
            out += _unknown(at, turn, ("caller", *_CHECKS))
            if not _text(turn.get("caller")):
                out.append(f'{at} needs "caller", the words the caller says.')
            for check in _CHECKS:
                if check not in turn:
                    continue
                checks += 1
                values = turn[check]
                if not isinstance(values, list) or not values or not all(map(_text, values)):
                    out.append(f'{at}: "{check}" must be a list with at least one'
                               ' text in quotes, like ["one", "two"].')
        if not checks and not any(p.startswith(where) for p in out):
            out.append(f"{where} checks nothing, so it could never fail."
                       " Add a check to one of its turns.")
    return out


def tool_problems(data: dict, names: list[str]) -> list[str]:
    """Tools the set names and this agent does not have. "Must not run" on a
    misspelt tool would pass for ever."""
    out = []

    def look(where: str, tools) -> None:
        for tool in tools:
            if tool not in names:
                close = difflib.get_close_matches(tool, names, n=1)
                out.append(f'{where}: this agent has no tool "{tool}".'
                           + (f' Did you mean "{close[0]}"?' if close else ""))

    look("The set", data.get("tool_results", {}))
    for test in data["tests"]:
        look(f'Test "{test["id"]}"', test.get("tool_results", {}))
        for t, turn in enumerate(test["turns"], 1):
            for check in _TOOL_CHECKS:
                look(f'Test "{test["id"]}", turn {t}', turn.get(check, []))
    if out:
        out.append("The tools of this agent: " + (", ".join(sorted(names)) or "none") + ".")
    return out


# ─── the checks ─────────────────────────────────────────────────────────────

def _plain(text: str) -> str:
    """Words as they are compared: "Ten a.m." and "10 AM" are the same, and
    so are 1-2-3-4 and 1234, because the voice rules make the agent write
    numbers for the ear."""
    text = text.replace("’", "'").replace("‘", "'")
    text = worker._normalize_numbers(worker._collapse_ids(text)).casefold()
    text = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", text)
    return " ".join(text.split())


def says(answer: str, phrase: str) -> bool:
    """Whole words only: "book" is not in "booked", nor "5" in "15". ASCII
    edges, so a script without spaces between words still matches."""
    phrase = _plain(phrase)
    left = r"(?<!\w)" if phrase[:1].isalnum() else ""
    right = r"(?!\w)" if phrase[-1:].isalnum() else ""
    return re.search(left + re.escape(phrase) + right, _plain(answer), re.ASCII) is not None


def failed_checks(turn: dict, answer: str, ran: list[str], held: dict[str, str]) -> list[str]:
    out = []
    for tool in turn.get("tools_must_run", []):
        if tool not in ran:
            out.append(f'tool "{tool}" did not run' + (
                f". The agent called it and was told: {held[tool]}" if tool in held else ""))
    out += [f'tool "{tool}" ran and must not'
            for tool in turn.get("tools_must_not_run", []) if tool in ran]
    out += [f'the answer does not say "{p}"'
            for p in turn.get("answer_has_all", []) if not says(answer, p)]
    any_of = turn.get("answer_has_any", [])
    if any_of and not any(says(answer, p) for p in any_of):
        out.append("the answer says none of: " + ", ".join(f'"{p}"' for p in any_of))
    out += [f'the answer says "{p}" and must not'
            for p in turn.get("answer_has_none", []) if says(answer, p)]
    return out


# ─── tools that do nothing ──────────────────────────────────────────────────

class _Results:
    """The made-up results of one test, and what the agent asked for."""

    def __init__(self, given: dict):
        self.given = given
        self.ran: list[dict] = []
        self.buttons: list[str] = []

    def __call__(self, name: str, arguments: dict) -> str:
        found = True
        if name in self.given:
            value = self.given[name]
            answer = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        elif name == "ask_choice":
            answer = self._show(arguments)
        elif name == "get_current_date":
            today = datetime.date.today()
            answer = f"Today is {today.strftime('%A')}, {today.isoformat()}."
        else:
            answer, found = NO_RESULT, False
        self.ran.append({"tool": name, "arguments": arguments, "result_given": found})
        return answer

    def _show(self, arguments: dict) -> str:
        """Every agent has ask_choice and is told to use it, so it works
        without a result. The buttons count as part of the answer: the
        caller sees them, and the agent is told not to read them out."""
        try:
            group = tools_mod.choice_group(arguments.get("question"),
                                           arguments.get("choices"), False)
        except ValueError as e:
            return f"Not shown: {e}. Ask the question in words instead."
        labels = [i["label"] for i in group["items"]]
        self.buttons += [" ".join(filter(None, (i["label"], i["detail"])))
                         for i in group["items"]]
        return (f"Shown on screen as buttons: {', '.join(labels)}. Ask the question"
                " in your own words now; do not read the list.")


def _stand_in(tool, results: _Results, gate: write_gate.Gate | None = None):
    """One of Arya's own tools with the same definition and none of its
    code. The name, wording and arguments are copied; the function is not,
    not even as __wrapped__."""
    info = tool.info
    signature = inspect.signature(tool)
    hints = get_type_hints(tool, include_extras=True)

    async def run(*args, **kwargs):
        given = dict(signature.bind(*args, **kwargs).arguments)
        context = next((v for v in given.values() if isinstance(v, RunContext)), None)
        given = {k: v for k, v in given.items() if v is not context}
        if gate is not None:
            # The shop's start_return asks the caller first, from inside its
            # own body. It compares the order it found, which a test does
            # not have, so the item goes in as a remark, which the gate
            # reads back but does not compare.
            held = await gate.check(context, info.name, {
                "order": "the one they named", "reason": given.get("reason"),
                "note": f"{given.get('order_number', '')} {given.get('item', '')}".strip()})
            if held is not None:
                return held
        return results(info.name, given)

    run.__name__, run.__qualname__, run.__doc__ = info.name, info.name, tool.__doc__
    run.__signature__, run.__annotations__ = signature, hints
    return type(tool)(run, info)


def _connector_stand_in(spec: dict, results: _Results, entry: dict):
    async def run(raw_arguments: dict):
        return results(spec["name"], raw_arguments)

    changes = connectors.is_write_tool(spec["name"], None, entry)
    return function_tool(run, raw_schema=spec,
                         on_duplicate="confirm" if changes else "allow")


async def _definitions(entry: dict, row: dict, names: list[str], notes: list[str]) -> list[dict]:
    """The tool definitions of one connector, without connecting to it."""
    if connectors.is_sidecar(entry):
        import mcp_server  # builds its web app on import, so only when needed

        module = mcp_server.build_modules()[entry["path"].strip("/").split("/")[0]]
        return [{"name": t.name, "description": t.description, "parameters": t.inputSchema}
                for t in await module.list_tools() if t.name in names]
    notes.append(
        f"{row['name']}: a test does not connect to it, so the agent knows its tools"
        " by name and short description only. Wrong details passed to them are"
        " not noticed.")
    about = {t.get("name"): t.get("description") for t in row.get("tools") or []
             if isinstance(t, dict)}
    return [{"name": n, "description": about.get(n) or "",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": True}}
            for n in names]


async def _connected(cfg: dict, rows: dict | None, taken: set[str],
                     results: _Results, notes: list[str]) -> list[dict]:
    """connectors.build_toolsets for a test: the same rules about which
    connector and which tools a call gets, and the same gate on tools that
    change something, over stand-ins."""
    live, gate = [], write_gate.Gate()
    for att in cfg.get("connectors") or []:
        if not isinstance(att, dict):
            continue
        type_id = att.get("type") or ""
        row = rows.get(att.get("connection_id")) if rows is not None else {
            "id": att.get("connection_id"), "type": type_id,
            "name": (connectors.connector_type(type_id) or {}).get("label") or type_id}
        entry = connectors.connector_type(row["type"]) if row else None
        if entry is None or row.get("status") in ("needs_auth", "pending_auth"):
            continue
        listed = {t.get("name") for t in row.get("tools") or [] if isinstance(t, dict)}
        names = [n for n in att.get("allowed_tools") or [] if isinstance(n, str)
                 and n not in taken and (not listed or n in listed)]
        specs = await _definitions(entry, row, names, notes) if names else []
        if not specs:
            continue
        taken.update(s["name"] for s in specs)
        conn = {"entry": entry, "row": row, "attachment": att,
                "toolset": types.SimpleNamespace(
                    tools=[_connector_stand_in(s, results, entry) for s in specs]),
                "tool_names": [s["name"] for s in specs]}
        connectors._gate_writes(conn, gate)
        live.append(conn)
    return live


# ─── the agent, as a call would build it ────────────────────────────────────

async def _assemble(cfg: dict, keys: dict, rows: dict | None,
                    results: _Results) -> tuple[str, list, list[str]]:
    """(instructions, tools, notes), in the order of agent._run_call. The
    notes say where a test differs from a call to this agent."""
    notes = []
    instructions = config.render_vars(
        cfg.get("instructions", "You are a helpful voice assistant."), cfg)
    if cfg.get("provider") == "local":
        instructions += catalog.get("prompt_blocks")["local_role_label_rule"]
    if (cfg.get("rag") or {}).get("enabled"):
        notes.append("Documents are not searched in a test. The agent is told that"
                     " nothing was found, as on a call where that happens.")
    if (cfg.get("memory") or {}).get("enabled"):
        notes.append("Memory of earlier calls is neither read nor written in a test.")

    runtime = {"conversation_id": "test-call", "agent_id": cfg.get("id")}
    if "orders" in connectors.served_toolsets(cfg, rows):
        # Picks the shop's order desk over the sample one. Never opened.
        runtime["shop_dsn"] = "not-used-in-a-test"
    asks_first = ({"start_return"} if runtime.get("shop_dsn") or tools_mod.shop_dsn() else set())
    native = tools_mod.build_tools(
        cfg, keys, None, None, runtime, skip=connectors.replaced_toolsets(cfg, rows=rows))
    native.append(tools_mod.choice_tool(None))
    live = []
    if cfg.get("connectors"):
        live = await _connected(cfg, rows, connectors.native_tool_names(native), results, notes)
        dead = connectors.dead_jobs(cfg, live)
        if dead:
            notes.append("Not available in this test: " + ", ".join(dead)
                         + ". The agent is told so, as on a call where that happens.")
        instructions += connectors.prompt_block(live, dead=dead)
        native += filter(None, [itinerary_email.tool(live, runtime)])
        planner = trip_planner.tool(live, runtime)
        if planner is not None:
            native.append(planner)
            instructions += trip_planner.prompt_block()
    gate = write_gate.Gate()
    tools = [_stand_in(t, results, gate if t.info.name in asks_first else None)
             for t in native]
    for conn in live:
        tools += conn["toolset"]._tools
    return instructions, tools, notes


class ScriptedAssistant(worker.Assistant):
    """The worker's agent without its document lookup, which would call the
    embedding service and log to rag_events."""

    async def on_user_turn_completed(self, turn_ctx, new_message):
        if self._inject_rag and not worker._is_closing_turn(new_message.text_content or ""):
            self._note_nothing_found(new_message)


async def saved_settings(cfg: dict) -> tuple[dict | None, list[str]]:
    """What a call reads from the database first: the owner's catalogs (the
    model list and prompt wording) and this agent's connections, without
    their credentials. One read-only connection, closed before any test."""
    try:
        conn = await asyncpg.connect(
            config.database_url(), timeout=5,
            server_settings={"default_transaction_read_only": "on"})
    except Exception as e:
        logger.info(f"no database for the test calls: {type(e).__name__}")
        return None, ["The database could not be reached, so the shipped model list and"
                      " wording are used, and connectors as the agent's file names them."]
    try:
        await catalog.refresh(conn, force=True)
        rows = {r["id"]: {k: v for k, v in r.items() if k != "secret"}
                for r in await connectors.load_attached(conn, cfg)}
        return rows, []
    except Exception as e:
        logger.info(f"connections not loaded for the test calls: {type(e).__name__}")
        return None, ["The saved connections could not be read, so connectors are used"
                      " as the agent's file names them."]
    finally:
        await conn.close()


# ─── running ────────────────────────────────────────────────────────────────

async def _play_turn(session, agent, results: _Results, turn: dict) -> dict:
    results.ran, results.buttons = [], []
    message = lk_llm.ChatMessage(role="user", content=[turn["caller"]])
    t0 = time.monotonic()
    events, failed = [], []
    # The same steps as a typed turn on a call: the agent's own hook sees
    # the message first, then the model answers it.
    await agent.on_user_turn_completed(agent.chat_ctx.copy(), message)
    run = session.run(user_input=message)
    try:
        await asyncio.wait_for(run, TURN_TIMEOUT_S)
    except asyncio.TimeoutError:
        failed.append(f"no answer after {TURN_TIMEOUT_S:.0f} seconds")
    except Exception as e:
        failed.append(f"the model did not answer: {type(e).__name__}: {str(e)[:300]}")
    seconds = round(time.monotonic() - t0, 2)
    broken = bool(failed)
    events = run.events
    answer = "\n".join(
        e.item.text_content for e in events
        if e.type == "message" and e.item.role == "assistant" and e.item.text_content)
    ran = [r["tool"] for r in results.ran]
    # Called, but never reached the stand-in: held back until the caller
    # agrees, or called with details that do not fit.
    held = {e.item.name: e.item.output for e in events
            if e.type == "function_call_output" and e.item.name not in ran}
    if not broken:
        if not answer.strip():
            failed.append("the agent gave no answer")
        failed += failed_checks(turn, "\n".join([answer, *results.buttons]), ran, held)
    return {
        "caller": turn["caller"], "answer": answer, "buttons": results.buttons,
        "passed": not failed, "failed": failed, "seconds": seconds,
        "tools_ran": results.ran, "tools_held": held,
        "no_result_for": sorted({r["tool"] for r in results.ran if not r["result_given"]}),
        "broken": broken,
    }


async def _run_test(cfg: dict, keys: dict, rows: dict | None, data: dict, test: dict) -> dict:
    """One call. Tools, gate and session are new for each, as on a call."""
    results = _Results({**data.get("tool_results", {}), **test.get("tool_results", {})})
    instructions, tools, _ = await _assemble(cfg, keys, rows, results)
    turns = []
    async with providers.build_session(
            cfg, keys, has_tools=bool(tools), text_only=True) as session:
        model = session.llm.model
        agent = ScriptedAssistant(cfg, keys, instructions, tools)
        await session.start(agent, record=False)
        greeting = config.render_vars((cfg.get("greeting") or "").strip(), cfg)
        if greeting:
            # Already said when the caller first speaks.
            ctx = agent.chat_ctx.copy()
            ctx.add_message(role="assistant", content=greeting)
            await agent.update_chat_ctx(ctx)
        for n, turn in enumerate(test["turns"], 1):
            played = await _play_turn(session, agent, results, turn)
            broken = played.pop("broken")
            turns.append({"turn": n, **played})
            if broken:
                # The rest would be answers to a conversation that broke off.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(session.interrupt(force=True), 5)
                break
    return {
        "id": test["id"], "title": test["title"],
        "passed": len(turns) == len(test["turns"]) and all(t["passed"] for t in turns),
        "seconds": round(sum(t["seconds"] for t in turns), 2),
        "turns": turns, "turns_not_played": len(test["turns"]) - len(turns),
        "model": model,
    }


async def run_set(cfg: dict, keys: dict, data: dict, *, rows: dict | None = None,
                  need: int | None = None, notes: list[str] | None = None) -> dict:
    """Play every test, one after the other. Raises SetError when the set
    does not fit this agent, before the first model call."""
    if problems := config.start_problems(cfg, keys):
        raise SetError(problems)
    total = len(data["tests"])
    need = total if need is None else need
    if not 1 <= need <= total:
        raise SetError([f"The number of tests that must pass is {need}, and the set"
                        f" has {total}."])
    _, tools, about = await _assemble(cfg, keys, rows, _Results({}))
    if problems := tool_problems(data, [t.info.name for t in tools]):
        raise SetError(problems)
    started = datetime.datetime.now(datetime.timezone.utc)
    tests = [await _run_test(cfg, keys, rows, data, test) for test in data["tests"]]
    passed = sum(t["passed"] for t in tests)
    models = {t.pop("model") for t in tests}
    return {
        "set": data.get("name") or "",
        "agent": {"id": cfg.get("id"), "name": cfg.get("name"),
                  "provider": cfg.get("provider", "openai"), "model": ", ".join(models)},
        "started_at": started.isoformat(timespec="seconds"),
        "total": total, "passed": passed, "failed": total - passed,
        "need": need, "ok": passed >= need,
        "notes": [*(notes or []), *about], "tests": tests,
    }
