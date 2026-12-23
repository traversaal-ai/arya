"""What the caller hears when a model stage fails, and how the call ends.
Also refuse(), for a call that cannot start at all.

Without this a failed language model, speech to text or voice leaves the
caller in silence: the SDK retries, reports the error as an event, and after
several failures closes its own session while the room stays open.

The rule here is small. The first failure gets a short apology and a request
to repeat, because most failures are a single bad request. If the next turn
fails too, the caller is told plainly and the call ends with the reason
"error". When the voice itself is what failed, the words are shown on screen
instead, on the transcription stream every client already renders (builder,
widget, share link, WhatsApp bridge).

CallGuard.attach() must run BEFORE session.start: the greeting is the first
thing that can fail.
"""

import asyncio
import contextlib
import logging
import uuid

from livekit.agents import APIError

import worker_observability

logger = logging.getLogger("agent")

STAGES = ("stt", "llm", "tts")
# Failures in one stage, with no good answer in between, before the call ends.
MAX_CONSECUTIVE = 2
# Failures over the whole call, whatever happened in between: a voice that
# breaks halfway through every answer would otherwise apologise for ever.
MAX_TOTAL = 4
# The SDK can start answering before the caller has finished, so one bad
# turn may report the same failure twice. Wait this long before speaking and
# count everything that arrives meanwhile as the one failure.
SETTLE_S = 0.7
# Tenths of a second to wait for a gap before asking the caller to repeat.
QUIET_WAIT_TICKS = 300
# How long refuse() waits for the caller to join before giving up on them.
JOIN_S = 20.0
# How long on-screen words stay before the room closes under them.
SCREEN_S = 8.0
# Upper bound on speaking the last line; a voice that hangs must not hold the
# call open.
SPEAK_TIMEOUT_S = 15.0


async def show_on_screen(room, text: str) -> bool:
    """Put a line in the caller's transcript without using the voice."""
    try:
        await room.local_participant.send_text(
            text,
            topic="lk.transcription",
            attributes={
                "lk.transcription_final": "true",
                "lk.segment_id": f"notice_{uuid.uuid4().hex[:12]}",
            },
        )
        return True
    except Exception as e:
        logger.warning(f"could not show a message to the caller: {e}")
        return False


async def refuse(ctx, text: str, *, record, screen_s: float = SCREEN_S,
                 join_s: float = JOIN_S) -> None:
    """A call that cannot start (no agent, no key): say so on the caller's
    screen and close the room, instead of leaving them in an empty one.
    There may be no voice to say it with, so it is always text."""
    try:
        await ctx.connect()
        await asyncio.wait_for(ctx.wait_for_participant(), join_s)
        # The page subscribes to the transcript just after it joins.
        await asyncio.sleep(min(1.0, screen_s))
        await show_on_screen(ctx.room, text)
    except Exception as e:
        logger.warning(f"could not tell the caller why the call failed: {e}")
    with contextlib.suppress(Exception):
        await record()
    await asyncio.sleep(screen_s)
    with contextlib.suppress(Exception):
        await ctx.delete_room()
    ctx.shutdown(reason="call could not start")


class CallGuard:
    def __init__(self, session, *, show, end_room, lines, on_ending,
                 screen_s: float = SCREEN_S, settle_s: float = SETTLE_S):
        """show(text) puts a line on the caller's screen; end_room() closes
        the room; lines() returns (retry line, last line), read when needed
        so a catalog edit applies; on_ending() records the end reason."""
        self._session = session
        self._show = show
        self._end_room = end_room
        self._lines = lines
        self._on_ending = on_ending
        self._screen_s = screen_s
        self._settle_s = settle_s
        self._counts = dict.fromkeys(STAGES, 0)
        self._total = 0
        self._clean_turn = False    # nothing failed since the caller last spoke
        self._voice_failed = False  # since the agent last started speaking
        self._heard_caller = False
        self._own_line: str | None = None
        self._retry: asyncio.Task | None = None
        self._asking = False        # the retry line itself is being spoken
        self._ending: asyncio.Task | None = None
        # The greeting, so a voice that fails on it retries the greeting
        # rather than asking a caller who has said nothing to repeat it.
        self.greeting = ""

    @property
    def ending(self) -> bool:
        return self._ending is not None

    @property
    def unresolved(self) -> bool:
        """A stage failed and no good answer has followed. A caller who
        hangs up now left because of the failure."""
        return self.ending or any(self._counts.values())

    def attach(self) -> "CallGuard":
        s = self._session
        s.on("error", self._on_error)
        s.on("close", self._on_close)
        s.on("conversation_item_added", self._on_item)
        s.on("agent_state_changed", self._on_agent_state)
        return self

    # ── events ───────────────────────────────────────────────────────────

    def _on_error(self, ev) -> None:
        err = getattr(ev, "error", None)
        stage = worker_observability._stage_of(err)
        if stage not in STAGES or getattr(err, "recoverable", False):
            return  # still being retried by the SDK, or not a stage we own
        self._clean_turn = False
        if stage == "tts":
            self._voice_failed = True
        if self.ending:
            return
        if self._retry is not None and not self._retry.done() and (
                stage != "tts" or not self._asking):
            return  # the same bad turn, reported again
        self._counts[stage] += 1
        self._total += 1
        # Speech to text recovers only from connection errors. Anything else
        # stops the SDK's listening loop for good, so there is no next turn.
        deaf = stage == "stt" and not isinstance(
            getattr(err, "error", None), APIError)
        if (deaf or self._counts[stage] >= MAX_CONSECUTIVE
                or self._total >= MAX_TOTAL):
            self.end(stage)
        else:
            self._retry = asyncio.create_task(self._ask_again())

    def _on_close(self, ev) -> None:
        # The SDK gave up by itself and closed the session, not the room.
        if getattr(ev, "error", None) is not None and not self.ending:
            self.end(worker_observability._stage_of(ev.error), speak=False)

    def _on_item(self, ev) -> None:
        item = getattr(ev, "item", None)
        role = getattr(item, "role", None)
        if role == "user":
            self.caller_turn()
        elif role == "assistant":
            text = (getattr(item, "text_content", None) or "").strip()
            if self._clean_turn and text and text != self._own_line:
                self._counts["llm"] = self._counts["stt"] = 0

    def _on_agent_state(self, ev) -> None:
        if getattr(ev, "new_state", None) == "speaking":
            self._voice_failed = False
        elif getattr(ev, "old_state", None) == "speaking" and not self._voice_failed:
            self._counts["tts"] = 0

    def caller_turn(self) -> None:
        """The caller said or typed something. Called directly for typed
        turns, which the session does not announce."""
        self._heard_caller = True
        self._clean_turn = True

    # ── what the caller gets ─────────────────────────────────────────────

    async def _ask_again(self) -> None:
        await asyncio.sleep(self._settle_s)
        # Do not talk over the caller, or over an answer that made it through
        # after an early attempt at the same turn failed.
        for _ in range(QUIET_WAIT_TICKS):
            if (getattr(self._session, "user_state", None) != "speaking"
                    and getattr(self._session, "agent_state", None)
                    not in ("thinking", "speaking")):
                break
            await asyncio.sleep(0.1)
        if self.ending or not self.unresolved:
            return
        retry, _last = self._lines()
        line = retry if self._heard_caller or not self.greeting else self.greeting
        self._own_line = line.strip()
        self._asking = True
        try:
            await self._session.say(line)
        except Exception as e:
            logger.warning(f"could not ask the caller to repeat: {e}")
            self.end("tts", speak=False)
        finally:
            self._asking = False

    def end(self, stage: str, *, speak: bool = True) -> None:
        """Tell the caller and close the call. Safe to call twice."""
        if self.ending:
            return
        logger.error(f"ending the call: the {stage} stage keeps failing")
        self._ending = asyncio.create_task(
            self._finish(speak=speak and stage != "tts" and not self._counts["tts"]))

    async def _finish(self, *, speak: bool) -> None:
        self._on_ending()
        _retry, line = self._lines()
        self._own_line = line.strip()
        spoken = False
        if speak:
            with contextlib.suppress(Exception):
                await self._session.interrupt()
            self._voice_failed = False
            try:
                handle = self._session.say(line, allow_interruptions=False)
                await asyncio.wait_for(handle, SPEAK_TIMEOUT_S)
                spoken = not self._voice_failed
            except Exception as e:
                logger.warning(f"could not speak the last line: {e}")
        if not spoken:
            await self._show(line)
            await asyncio.sleep(self._screen_s)
        with contextlib.suppress(Exception):
            await self._end_room()
