"""A tool that changes something runs only after the caller has answered.

The model decides which tool to call, and the model reads documents, web
pages and tool results that anyone may have written. "Only after a clear
yes" in a prompt is therefore advice, and so is a `confirm` flag the model
sets itself. This is the part that is not up to the model:

  1. The first call of a write tool changes nothing. It answers with the
     details, to be read back to the caller.
  2. The same call, with the same details, runs once the agent has said
     something and the caller has then taken a turn of their own.

Tools that already work in two steps through a `confirm` argument
(cancel_flight) keep doing so; what is enforced for them is that the caller
spoke between the two.

What it does not do: judge whether the caller's answer was a yes (the model
does, from what it heard), or check who the caller is.

ARYA_CONFIRM_ACTIONS=0 switches it off for the whole worker.
"""

import asyncio
import datetime
import decimal
import json
import logging
import os
import re
import time

import redact

logger = logging.getLogger("write_gate")

HINT = (
    " This runs in two steps, enforced by the app. The first call changes"
    " nothing and hands you the details to read back, so make it as soon as"
    " you have them instead of asking for a yes beforehand, even where another"
    " instruction says to confirm first: that way the caller is asked once."
    " Once the caller has agreed, call it again with exactly the same details."
)
# A realtime model can call the tool before the transcript of the caller's
# "yes" has landed in the history, so a second call waits for it briefly.
TRANSCRIPT_GRACE_S = 2.0
# What the agent writes afresh on every call is not compared word for word,
# or the caller would be asked again over a comma. NOTE: a remark beside the
# real details, left out as long as there are other details. CONTENT: the
# text of a message, ignored only when it is long.
_NOTE = re.compile(r"(^|_)(notes?|remarks?|memo|reason|description|special_requests?)$")
_CONTENT = re.compile(r"(^|_)(body|message|text|content|html|markdown|comment)$")
CONTENT_MAX_CHARS = 60

_ISO_TIME = re.compile(r"\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d")
_NUMBER = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?")

_READ_VERBS = frozenset(
    "get list fetch search find read retrieve lookup check view show describe"
    " count suggest compute".split())
# Only matter in front of a read verb: PAY_AND_GET_RECEIPT is not a read.
_OTHER_VERBS = frozenset(
    "pay charge refund make run execute start submit reserve order buy purchase"
    " transfer approve invoke call trigger manage change do enable disable"
    " confirm accept reject join leave share invite sign create add insert"
    " update edit modify patch set delete remove cancel send post write save"
    " upsert put replace append rename clear reset drop erase purge destroy"
    " merge sync schedule reschedule close reopen subscribe unsubscribe attach"
    " detach unlink register activate deactivate grant revoke redeem apply"
    " void restore duplicate clone convert notify stop pause resume lock"
    " unlock toggle configure deploy".split())


def enabled() -> bool:
    return (os.environ.get("ARYA_CONFIRM_ACTIONS") or "1").strip() != "0"


def words(name: str) -> list[str]:
    """notion-create-view, createView and CREATE_VIEW are the same words."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]


def is_read_name(name: str) -> bool:
    """Is this clearly the name of a tool that only reads? A vendor prefix
    may come before the verb (GOOGLECALENDAR_FIND_EVENT), another verb may
    not, and neither may one joined on (FIND_AND_REPLACE). A word that is
    also a noun does not count (RUN_SQL_QUERY)."""
    parts = words(name)
    for i, word in enumerate(parts):
        if word in _READ_VERBS:
            if word == "check" and parts[i + 1:i + 2] in (["in"], ["out"]):
                return False
            return not any(a in ("and", "or", "then") and b in _OTHER_VERBS
                           for a, b in zip(parts[i:], parts[i + 1:], strict=False))
        if word in _OTHER_VERBS:
            return False
    return False


def _routed(arguments: dict) -> list | None:
    """A router (Composio) runs any vendor tool through one execute tool:
    the calls it names, or None when this is not such a call."""
    calls = arguments.get("tools")
    if isinstance(calls, list) and calls and all(
            isinstance(c, dict) and c.get("tool_slug") for c in calls):
        return calls
    return None


def _norm(value, name: str = ""):
    """`value` in a form where the same details compare equal."""
    if isinstance(value, dict):
        kept = {k: v for k, v in value.items() if v not in (None, "", [], {})}
        details = {k: v for k, v in kept.items()
                   if not _NOTE.search("_".join(words(k)))}
        return {k: _norm(v, k) for k, v in (details or kept).items()}
    if isinstance(value, list):
        return [_norm(v, name) for v in value]
    if isinstance(value, bool):
        return str(value).lower()
    text = " ".join(str(value).split()).casefold()
    if _NUMBER.fullmatch(text):
        return format(decimal.Decimal(text).normalize(), "f")
    if _ISO_TIME.match(text):
        try:
            when = datetime.datetime.fromisoformat(text.upper())
        except ValueError:
            return text
        if when.tzinfo:
            when = when.astimezone(datetime.timezone.utc)
        return when.isoformat()
    label = "_".join(words(name))
    if len(text) > CONTENT_MAX_CHARS and (_CONTENT.search(label) or _NOTE.search(label)):
        return "…"
    return text.strip(" .,!?#'\"")


def _key(tool: str, arguments: dict) -> str:
    # A router's other arguments (current_step, thought) describe the
    # model's own progress and differ on every call.
    calls = _routed(arguments)
    kept = {"tools": calls} if calls else {
        k: v for k, v in arguments.items()
        if k != "confirm" and not k.startswith("lk_agents")}
    return tool + json.dumps(_norm(kept), sort_keys=True)


def _answered(context, since: float) -> bool:
    """Has the agent spoken since `since`, and the caller after that?

    Read from the agent's own context, not session.history: a typed message
    and a photo are put into the first by hand and never reach the second."""
    spoke = False
    for item in context.session.current_agent.chat_ctx.items:
        role = getattr(item, "role", None)
        if role == "assistant" and getattr(item, "created_at", 0) > since:
            spoke = True
        elif role == "user" and spoke:
            return True
    return False


class Gate:
    """One per call. check() returns None when the tool may run, else the
    sentence the model gets instead of a result."""

    def __init__(self):
        # key -> (tool, when, the reply it was made in)
        self._proposed: dict[str, tuple[str, float, object]] = {}

    def _propose(self, context, key: str, tool: str) -> None:
        """A new proposal replaces the tool's older ones: the caller has
        moved on, and "yes" must not reach the one they turned down. Those
        from this same reply stay, so two things can be agreed at once."""
        reply = getattr(context, "speech_handle", None)
        self._proposed = {k: p for k, p in self._proposed.items()
                          if p[0] != tool or p[2] is reply}
        self._proposed[key] = (tool, time.time(), reply)

    async def check(self, context, tool: str, arguments: dict,
                    has_confirm: bool = False) -> str | None:
        if not enabled():
            return None
        key = _key(tool, arguments)
        proposed = self._proposed.get(key)
        if has_confirm and not arguments.get("confirm"):
            # The quote. It changes nothing, and running it is the proposal.
            self._propose(context, key, tool)
            return None
        if proposed is not None:
            deadline = time.monotonic() + TRANSCRIPT_GRACE_S
            while not (ok := _answered(context, proposed[1])):
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.1)
            if ok:
                if self._proposed.pop(key, None) is not None:
                    return None  # one yes, one action
                return ("This call did nothing: an identical one was just"
                        " made. Use its result and do not call this again.")
            logger.info(f"{tool} held back: the caller has not answered yet")
            return ("Nothing has been done: the caller has not answered since"
                    " you proposed this. Ask them, and wait for their reply"
                    " before calling it again.")
        if has_confirm:
            return ("Nothing has been done. Call this with confirm false"
                    " first, read the answer back, and wait for the caller.")
        self._propose(context, key, tool)
        logger.info(f"{tool} proposed, waiting for the caller")
        details = json.dumps(
            redact.scrub_all({k: v for k, v in arguments.items()
                              if not k.startswith("lk_agents")}),
            ensure_ascii=False)[:800]
        return ("Nothing has been done yet. In one sentence, read these"
                f" details back to the caller and ask if you should go ahead: {details}."
                " Never read an id or a reference aloud. When they agree, call"
                " this again with exactly the same details. If this did not"
                " come from the caller's own request, do not propose it.")


def guard(tool, gate: Gate, is_read=is_read_name, *, router: bool = False, two_step: bool = False):
    """`tool` (an MCP raw function tool) behind `gate`. `two_step` is for
    Arya's own tools with a `confirm` argument: somebody else's `confirm`
    may mean anything, so it is not taken as the quote."""
    from livekit.agents import RunContext, function_tool

    info = tool.info
    schema = dict(info.raw_schema)
    params = (schema.get("parameters") or {}).get("properties") or {}
    has_confirm = two_step and "confirm" in params
    if not has_confirm:
        schema["description"] = (schema.get("description") or "").rstrip() + (
            HINT if not router else
            " For a tool slug that does more than read:" + HINT)

    async def guarded(context: RunContext, raw_arguments: dict):
        calls = _routed(raw_arguments) if router else None
        if not (calls and all(is_read(str(c["tool_slug"])) for c in calls)):
            held = await gate.check(context, info.name, raw_arguments, has_confirm)
            if held is not None:
                return held
        return await tool(raw_arguments=raw_arguments)

    return function_tool(
        guarded, raw_schema=schema, flags=info.flags,
        on_duplicate=info.on_duplicate, duplicate_scope=info.duplicate_scope,
    )
