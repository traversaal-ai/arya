"""Which agent may retrieve which document, against a real (in-memory)
Qdrant collection."""

import warnings

import pytest
from qdrant_client import QdrantClient

import rag


@pytest.fixture
def qd():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        client = QdrantClient(":memory:")
        rag.ensure_collection(client, "c", 2)
        for doc, tag in (("mine", "a"), ("theirs", "b"), ("everyone", rag.SHARED),
                         ("untagged", None)):
            rag.upsert_chunks(client, "c", doc, f"{doc}.pdf", ["x"], [[1.0, 0.0]], tag)
        yield client


def _found(client, agent_id):
    return {h["doc_id"] for h in rag.search(client, "c", [1.0, 0.0], 10, agent_id)}


def test_an_agent_sees_its_own_and_the_shared_documents_only(qd):
    assert _found(qd, "a") == {"mine", "everyone"}
    assert _found(qd, "b") == {"theirs", "everyone"}


def test_an_agent_with_no_id_sees_only_what_is_shared(qd):
    assert _found(qd, None) == {"everyone"}


def test_the_shared_tag_can_never_be_an_agent():
    import config
    assert not config.valid_agent_id(rag.SHARED)


async def test_startup_says_which_documents_are_no_longer_searched(caplog):
    import api

    class Pool:
        untagged = 3

        async def fetch(self, *_a):
            return []

        async def fetchval(self, sql):
            assert "agent_id IS NULL" in sql
            return self.untagged

    pool = Pool()
    await api._log_upgrade_effects(pool)
    assert "3 document(s) belong to no agent" in caplog.text and "agent_id=*" in caplog.text
    caplog.clear()
    pool.untagged = 0
    await api._log_upgrade_effects(pool)
    assert not caplog.text
