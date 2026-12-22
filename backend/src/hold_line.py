"""A short line while a tool is running, so the caller does not sit in
silence. A connector may take 8 seconds and some lookups 30; a person on the
phone would say "one moment". Nothing is said when the tool is quick, when
the agent is already talking, or while the caller is.

The line is not added to the model's context: it is not part of the answer.
"""

import asyncio
import logging

logger = logging.getLogger("agent")

FIRST_AFTER_S = 4.0
AGAIN_AFTER_S = 12.0
TICK_S = 0.2


class HoldLine:
    def __init__(self, session, lines, *, first_after_s: float = FIRST_AFTER_S,
                 again_after_s: float = AGAIN_AFTER_S):
        """lines() returns (first line, second line), read when needed."""
        self._session = session
        self._lines = lines
        self._waits = (first_after_s, again_after_s)
        self._running: set[str] = set()
        self._said = 0  # since the last thing anyone said
        self._task: asyncio.Task | None = None

    def attach(self) -> "HoldLine":
        self._session.on("tool_execution_updated", self._on_tool)
        self._session.on("conversation_item_added", self._on_item)
        return self

    def _on_item(self, _ev) -> None:
        self._said = 0

    def _on_tool(self, ev) -> None:
        update = ev.update
        if update.type == "tool_call_started":
            self._running.add(update.function_call.call_id)
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._wait_and_speak())
        elif update.type == "tool_call_ended":
            self._running.discard(update.call_id)
            if not self._running and self._task is not None:
                self._task.cancel()

    async def _wait_and_speak(self) -> None:
        # Several tools in one turn share the two lines, they do not get two
        # each: a chain of searches must not say "one moment" every time.
        while self._said < len(self._waits):
            quiet = 0.0
            while quiet < self._waits[self._said]:
                await asyncio.sleep(TICK_S)
                talking = (self._session.agent_state == "speaking"
                           or self._session.user_state == "speaking")
                quiet = 0.0 if talking else quiet + TICK_S
            line = self._lines()[self._said]
            self._said += 1
            try:
                self._session.say(line, add_to_chat_ctx=False)
            except Exception as e:
                logger.debug(f"hold line skipped: {e}")
                return
