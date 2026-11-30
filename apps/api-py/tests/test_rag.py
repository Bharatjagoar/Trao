import asyncio

from app.rag.embeddings import HashingEmbeddings, get_embeddings
from app.rag.indexer import MAX_CHUNKS_PER_SOURCE, build_index, chunk_documents, format_passages, retrieve
from app.rag.store import KitVectorStore

DOCS = [
    {"source": "https://acme.example/", "title": "Acme", "kind": "company_page", "text": "Acme sells accounting software to small restaurants and cafes."},
    {"source": "https://acme.example/careers", "title": "Careers", "kind": "hiring_page", "text": "Interview process: recruiter call, take-home assignment, then a system design interview."},
    {"source": "https://forum.example/acme", "title": "Acme interview", "kind": "discussion", "text": "Candidates say the Kubernetes and PostgreSQL questions were hard."},
]


def run(coro):
    return asyncio.run(coro)


def test_hashing_embeddings_are_unit_length_and_deterministic():
    emb = HashingEmbeddings()
    a, b = emb.embed_query("system design interview"), emb.embed_query("system design interview")
    assert a == b
    assert abs(sum(v * v for v in a) - 1.0) < 1e-6


def test_retrieval_ranks_the_relevant_chunk_first():
    index = run(build_index(DOCS, HashingEmbeddings()))
    assert index.chunks == 3 and index.sources == 3
    hits = run(retrieve(index.store, ["what is the interview process, system design?"], k=3))
    assert hits[0][0].metadata["source"] == "https://acme.example/careers"
    assert [round(s, 6) for _, s in hits] == sorted((round(s, 6) for _, s in hits), reverse=True)


def test_metadata_filter_limits_results_to_a_kind():
    index = run(build_index(DOCS, HashingEmbeddings()))
    hits = run(retrieve(index.store, ["Kubernetes questions"], k=5, kinds=["discussion"]))
    assert {d.metadata["kind"] for d, _ in hits} == {"discussion"}


def test_store_round_trips_through_records():
    index = run(build_index(DOCS, HashingEmbeddings()))
    restored = KitVectorStore.from_records(index.store.to_records(), HashingEmbeddings())
    query = "accounting software for restaurants"
    original = [d.id for d, _ in run(index.store.asimilarity_search_with_score(query, k=3))]
    again = [d.id for d, _ in run(restored.asimilarity_search_with_score(query, k=3))]
    assert original == again


def test_chunking_caps_each_source_and_prioritises_hiring_material():
    long_page = {"source": "https://acme.example/blog", "title": "Blog", "kind": "company_page", "text": "word " * 20_000}
    chunks, dropped = chunk_documents([long_page, *DOCS])
    assert chunks[0].metadata["kind"] == "hiring_page"
    assert sum(1 for c in chunks if c.metadata["source"].endswith("/blog")) == MAX_CHUNKS_PER_SOURCE
    assert dropped > 0


def test_format_passages_respects_budget_and_labels_sources():
    index = run(build_index(DOCS, HashingEmbeddings()))
    hits = run(retrieve(index.store, ["acme"], k=3))
    text = format_passages(hits, max_chars=200)
    assert text.startswith("[1] source: ")
    assert len(text) <= 200


def test_empty_store_returns_nothing():
    store = KitVectorStore(HashingEmbeddings())
    assert run(store.asimilarity_search_with_score("anything")) == []


def test_provider_selection(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert get_embeddings().name.startswith("hashing:")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert get_embeddings().name == "gemini:gemini-embedding-001:768"
    assert get_embeddings("hashing:256").name == "hashing:256"


def test_gemini_query_embeddings_are_cached_and_429_waits_for_retry_delay(monkeypatch):
    import httpx

    from app.rag import embeddings as emb

    calls = []
    sleeps = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"details": [{"retryDelay": "3s"}]}})
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(emb.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler)))

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(emb.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr("app.util.retry.asyncio.sleep", fake_sleep)
    emb._QUERY_CACHE.clear()

    model = emb.GeminiEmbeddings("key", dimensions=2)
    first = asyncio.run(model.aembed_query("interview process"))
    second = asyncio.run(model.aembed_query("interview process"))
    assert first == second == [0.6, 0.8]  # normalised
    assert len(calls) == 2  # one 429, one success, then served from cache
    assert sleeps[0] == 3.0
