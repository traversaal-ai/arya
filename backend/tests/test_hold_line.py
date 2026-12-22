"""The caller hears a short line while a slow tool runs. Uses the SDK's real
AgentSession: the open question is whether it lets the line out before the
tool returns, and only the real one can answer that."""

import asyncio

from livekit.agents import Agent, AgentSession, function_tool, llm
from test_call_failure import FakeLLM, FakeTTS, Speaker, _LLMStream

import hold_line


class _ToolStream(_LLMStream):
    async def _run(self):
        if any(i.type == "function_call_output" for i in self._chat_ctx.items):
            delta = llm.ChoiceDelta(role="assistant", content="Found it.")
        else:
            delta = llm.ChoiceDelta(role="assistant", tool_calls=[
                llm.FunctionToolCall(name="look_up", arguments="{}", call_id="c1")])
        self._event_ch.send_nowait(llm.ChatChunk(id="1", delta=delta))


class ToolLLM(FakeLLM):
    def chat(self, *, chat_ctx, tools=None, conn_options=None, **_kw):
        from livekit.agents import APIConnectOptions
        return _ToolStream(self, chat_ctx=chat_ctx, tools=tools or [],
                           conn_options=conn_options or APIConnectOptions(max_retry=0))


async def _call(tool_s: float):
    timeline = []

    class Voice(FakeTTS):
        def synthesize(self, text, **kw):
            timeline.append(text)
            return super().synthesize(text, **kw)

    @function_tool
    async def look_up() -> str:
        """Look something up."""
        await asyncio.sleep(tool_s)
        timeline.append("<tool done>")
        return "42"

    session = AgentSession(llm=ToolLLM(), tts=Voice(), vad=None)
    session.output.audio = Speaker()
    hold_line.HoldLine(session, lambda: ("One moment.", "Still looking."),
                       first_after_s=0.4, again_after_s=0.6).attach()
    await session.start(Agent(instructions="x", tools=[look_up]))
    await session.generate_reply(user_input="hello")
    await asyncio.sleep(0.1)
    said = [i.text_content for i in session.history.items
            if getattr(i, "role", None) == "assistant"]
    await session.aclose()
    return timeline, said


async def test_a_slow_tool_is_covered_and_the_answer_still_comes():
    timeline, said = await _call(2.0)
    assert timeline == ["One moment.", "Still looking.", "<tool done>", "Found it."]
    assert said == ["Found it."]  # the model never sees the hold lines


async def test_a_quick_tool_says_nothing_extra():
    timeline, _ = await _call(0.05)
    assert timeline == ["<tool done>", "Found it."]
