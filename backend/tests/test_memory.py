"""Caller memory (Mem0): who a memory belongs to, and that a slow or broken
memory service never reaches the call. The hosted client is replaced."""

import asyncio
import sys
import types

import memory
import pytest


@pytest.fixture
def mem0(monkeypatch):
    class Client:
        added, asked, result, error, delay = [], [], [], None, 0

        def __init__(self, api_key):
            pass

        async def search(self, query, filters):
            self.asked.append(filters)
            await asyncio.sleep(self.delay)
            if self.error:
                raise self.error
            return self.result

        async def add(self, messages, **kwargs):
            if self.error:
                raise self.error
            self.added.append((messages, kwargs))

    monkeypatch.setitem(sys.modules, "mem0", types.SimpleNamespace(AsyncMemoryClient=Client))
    return Client


async def test_one_agent_does_not_read_what_another_was_told(mem0):
    await memory.Memory("k", "visitor-1", "a1").recall("hello")
    await memory.Memory("k", "visitor-1", "a1", scope="user").recall("hello")
    assert mem0.asked == [
        {"AND": [{"user_id": "visitor-1"}, {"agent_id": "a1"}]}, {"user_id": "visitor-1"}]


@pytest.mark.parametrize("shape", ["list", "dict"])
async def test_recall_reads_both_answer_shapes_and_keeps_to_the_limit(mem0, shape):
    rows = [{"memory": "Likes tea"}, {"id": "no text"}, {"memory": "Has a cat"}, {"memory": "x"}]
    mem0.result = rows if shape == "list" else {"results": rows}
    assert await memory.Memory("k", "v", "a").recall("hi", limit=2) == ["Likes tea", "Has a cat"]


async def test_a_slow_or_broken_service_never_reaches_the_call(mem0):
    mem = memory.Memory("k", "v", "a")
    mem0.delay = 5
    assert await mem.recall("hi", timeout=0.05) == []
    mem0.delay, mem0.error = 0, ConnectionError("down")
    assert await mem.recall("hi") == []
    mem.remember("user", "I like tea")   # must not raise, now or in its task
    await asyncio.sleep(0.02)


async def test_what_is_remembered_is_masked_and_belongs_to_the_agent(mem0):
    mem = memory.Memory("k", "v", "a")
    mem.remember("user", "")
    mem.remember("user", "my card is 4242 4242 4242 4242 and my PIN is 4821")
    await asyncio.sleep(0.02)
    [(messages, scope)] = mem0.added
    assert messages == [{"role": "user", "content":
                         "my card is [number ending 4242] and my PIN is [hidden]"}]
    assert scope == {"user_id": "v", "agent_id": "a"}
