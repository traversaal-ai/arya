"""Document search: cutting a document up, storing it, and finding it again.
Runs on Qdrant's own in-memory mode, so the filters are the real ones."""

import pytest
from qdrant_client import QdrantClient

import rag

NAME = "docs"


@pytest.fixture
def store():
    client = QdrantClient(":memory:")
    rag.ensure_collection(client, NAME, 3)
    yield client
    client.close()


def _add(store, doc_id, texts, vectors, agent_id=None):
    rag.upsert_chunks(store, NAME, doc_id, f"{doc_id}.md", texts, vectors, agent_id)


def _texts(hits):
    return [h["text"] for h in hits]


def test_chunks_cover_the_whole_document_and_overlap():
    text = "".join(f"{i:04d}" for i in range(500))  # 2000 characters, all distinct
    chunks = rag.chunk(text, size=300, overlap=50)
    assert all(len(c) <= 300 for c in chunks)
    # Each piece starts with the last 50 characters of the one before, so a
    # sentence on a boundary is whole in at least one of them.
    for a, b in zip(chunks, chunks[1:]):
        assert b.startswith(a[-50:])
    assert chunks[0] + "".join(c[50:] for c in chunks[1:]) == text


def test_a_blank_document_has_no_chunks():
    assert rag.chunk("") == []
    assert rag.chunk("  \n\n ") == []


def test_the_closest_section_comes_first_and_top_k_is_kept(store):
    _add(store, "hours", ["opening hours", "parking", "refunds"],
         [[1, 0, 0], [0.7, 0.7, 0], [0, 0, 1]], "a1")
    hits = rag.search(store, NAME, [1, 0.1, 0], top_k=2, agent_id="a1")
    assert _texts(hits) == ["opening hours", "parking"]
    assert hits[0]["score"] > hits[1]["score"]
    assert hits[0]["filename"] == "hours.md" and hits[0]["chunk_index"] == 0


def test_an_agent_never_sees_another_agents_documents(store):
    _add(store, "d1", ["agent one's prices"], [[0, 1, 0]], "a1")
    # A perfect match, but it belongs to someone else.
    _add(store, "d2", ["agent two's prices"], [[1, 0, 0]], "a2")
    hits = rag.search(store, NAME, [1, 0, 0], top_k=5, agent_id="a1")
    assert _texts(hits) == ["agent one's prices"]


def test_a_deleted_document_is_no_longer_found(store):
    _add(store, "old", ["old policy", "old policy, page 2"], [[1, 0, 0], [1, 0, 0]], "a1")
    _add(store, "new", ["new policy"], [[1, 0, 0]], "a1")
    rag.delete_doc(store, NAME, "old")
    assert _texts(rag.search(store, NAME, [1, 0, 0], 5, "a1")) == ["new policy"]


def test_setting_up_twice_keeps_the_documents(store):
    # The API runs this before every upload.
    _add(store, "d1", ["kept"], [[1, 0, 0]], "a1")
    rag.ensure_collection(store, NAME, 3)
    assert _texts(rag.search(store, NAME, [1, 0, 0], 5, "a1")) == ["kept"]
