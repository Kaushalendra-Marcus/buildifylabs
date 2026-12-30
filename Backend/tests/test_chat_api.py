"""End-to-end tests for POST /chat and POST /chat/flag (Phase B4).

Uses FastAPI's TestClient with dependency overrides: a real file-backed SQLite
DB seeded with a user, a completed FileUpload, and the user's per-user data
table. The LLM is mocked at both call sites (SQL generation in
`app.routes.chat.generate_response` and the pipeline narration in
`app.services.llm.langchain_pipeline.generate_response`), so the whole loop
runs without any provider.

Covers the B4 acceptance + trust requirements: a working /chat loop, real
traceability fields (sql_query / data_preview / query_log_id), QueryLogs
written per query, the flag endpoint (own-only), the INVALID_QUERY graceful
message, the clarification alternate mode, and quota 429 via rate_limiter.
"""

import asyncio
import json
import os
import uuid

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/dummy")
os.environ.setdefault("JWT_SECRET", "test-secret-not-for-prod")
os.environ.setdefault("FRONTEND_URL", "http://localhost:5173")
os.environ.setdefault("SMTP_HOST", "localhost")
os.environ.setdefault("SMTP_PORT", "25")
os.environ.setdefault("SMTP_USER", "u")
os.environ.setdefault("SMTP_PASS", "p")
os.environ.setdefault("EMAIL_FROM", "t@example.com")
os.environ.setdefault("CONTACT_FORM_RECIPIENT_EMAIL", "t@example.com")
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-client")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key")
os.environ.setdefault("HF_API_KEY", "test-hf-key")

from app.main import app  # noqa: E402
from app.db.database import Base, get_db  # noqa: E402
from app.db.models.file_upload import FileUpload  # noqa: E402
from app.db.models.query_logs import QueryLogs  # noqa: E402
from app.db.models.user import User  # noqa: E402
from app.middlewares.auth_middleware import get_current_user  # noqa: E402
from app.services.data.executor import user_data_table_name  # noqa: E402

TEST_ID = uuid.UUID("aaaaaaaa-1111-2222-3333-444455556666")
TEST_ID_QUOTA = uuid.UUID("dddddddd-1111-2222-3333-444455556666")
TEST_ID_NO_DATA = uuid.UUID("cccccccc-1111-2222-3333-444455556666")
TEST_ID_OTHER = uuid.UUID("bbbbbbbb-1111-2222-3333-444455556666")
OTHER_LOG_ID = uuid.UUID("eeeeeeee-1111-2222-3333-444455556666")

ACTIVE_ID = TEST_ID


def set_active(user_id):
    global ACTIVE_ID
    ACTIVE_ID = user_id


USER_TABLE = user_data_table_name(TEST_ID)
QUOTA_USER_TABLE = user_data_table_name(TEST_ID_QUOTA)

ALL_USER_IDS = [TEST_ID, TEST_ID_QUOTA, TEST_ID_NO_DATA, TEST_ID_OTHER]

# The narrative the (mocked) pipeline LLM returns.
PIPELINE_JSON = {
    "answer": "Revenue averaged 175.0 across the 2 periods in the data.",
    "visuals": [
        {
            "visual_type": "metric",
            "props": {"label": "Average daily revenue", "value": 175.0},
            "title": "Average revenue",
        }
    ],
    "insights": ["A possible contributing factor is the launch window."],
    "summary": "Reasonable growth across the window.",
    "root_causes": ["Correlates with the promotional week."],
    "recommendations": ["Consider pacing future promotions."],
    "news_context": [],
    "anomalies": [],
    "confidence": 0.8,
    "clarification": None,
}

HAPPY_SQL = f"SELECT created_at, revenue, region FROM {USER_TABLE} LIMIT 100"


@pytest.fixture(scope="module")
def db_engine(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("b4") / "app.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(init())
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())


@pytest.fixture()
def seed(db_engine):
    """Reset the DB and seed users / uploads / data tables fresh per test."""
    maker = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _seed():
        async with maker() as s:
            await s.execute(text("DELETE FROM query_logs"))
            await s.execute(text("DELETE FROM file_uploads"))
            await s.execute(text("DELETE FROM users"))
            for uid in ALL_USER_IDS:
                await s.execute(
                    text(f'DROP TABLE IF EXISTS "{user_data_table_name(uid)}"')
                )
            await s.commit()

            def add_user(uid, email):
                s.add(
                    User(
                        id=uid,
                        email=email,
                        auth_provider="email",
                        plan="free",
                        is_active=True,
                        is_verified=True,
                    )
                )

            async def add_data(uid, table):
                await s.execute(
                    text(
                        f'CREATE TABLE "{table}" '
                        "(id INTEGER PRIMARY KEY, created_at DATETIME, "
                        "revenue INTEGER, region TEXT)"
                    )
                )
                await s.execute(
                    text(
                        f'INSERT INTO "{table}" (id, created_at, revenue, region) '
                        'VALUES (1, "2024-01-01", 100, "east"), '
                        '(2, "2024-01-02", 250, "west")'
                    )
                )
                s.add(
                    FileUpload(
                        id=uuid.uuid4(),
                        user_id=uid,
                        file_name="sales.csv",
                        file_type="text/csv",
                        file_size=10,
                        status="completed",
                        pinecone_namespace=table,
                    )
                )

            add_user(TEST_ID, "a@example.com")
            await add_data(TEST_ID, USER_TABLE)
            add_user(TEST_ID_QUOTA, "d@example.com")
            await add_data(TEST_ID_QUOTA, QUOTA_USER_TABLE)
            add_user(TEST_ID_NO_DATA, "c@example.com")
            add_user(TEST_ID_OTHER, "b@example.com")
            # a QueryLogs row owned by OTHER, used by the flag-404 test
            s.add(
                QueryLogs(
                    id=OTHER_LOG_ID,
                    user_id=TEST_ID_OTHER,
                    query="how's it going?",
                    response="{}",
                )
            )
            await s.commit()

    asyncio.run(_seed())
    return maker


@pytest.fixture()
def client(db_engine):
    maker = async_sessionmaker(db_engine, expire_on_commit=False)

    async def override_get_db():
        async with maker() as session:
            yield session

    async def override_current_user(db: AsyncSession = Depends(get_db)):
        result = await db.execute(select(User).where(User.id == ACTIVE_ID))
        return result.scalar_one()

    app.dependency_overrides[get_current_user] = override_current_user
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def _sql_fake(content):
    async def fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
        return {"content": content, "source": "groq", "usage": None}

    return fake


def _pipeline_fake(payload):
    async def fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
        return {"content": json.dumps(payload), "source": "groq", "usage": None}

    return fake


def mock_llms(monkeypatch, sql_content=HAPPY_SQL, pipeline_json=PIPELINE_JSON):
    monkeypatch.setattr("app.routes.chat.generate_response", _sql_fake(sql_content))
    monkeypatch.setattr(
        "app.services.llm.langchain_pipeline.generate_response",
        _pipeline_fake(pipeline_json),
    )


class TestChatHappyPath:
    def test_chat_returns_pipeline_output_with_traceability(self, client, seed, monkeypatch):
        mock_llms(monkeypatch)
        resp = client.post(
            "/chat", json={"query": "What is the average daily revenue?", "source_scope": "own_data"}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["answer"]
        assert body["visuals"][0]["visual_type"] == "metric"
        assert 0.0 <= body["confidence"] <= 1.0
        assert USER_TABLE in body["sql_query"]
        assert body["data_preview"] == [
            {"created_at": "2024-01-01", "revenue": 100, "region": "east"},
            {"created_at": "2024-01-02", "revenue": 250, "region": "west"},
        ]
        assert body["query_log_id"]

    def test_query_log_written_per_chat(self, client, seed, monkeypatch):
        mock_llms(monkeypatch)
        body = client.post("/chat", json={"query": "avg revenue?"}).json()
        log_id = uuid.UUID(body["query_log_id"])

        async def check():
            async with seed() as s:
                row = (
                    await s.execute(select(QueryLogs).where(QueryLogs.id == log_id))
                ).scalar_one()
                return row

        row = asyncio.run(check())
        assert row.query == "avg revenue?"
        assert "average" in row.response.lower() or "revenue" in row.response.lower()
        assert row.flagged is False
        assert row.user_id == TEST_ID

    def test_chat_defaults_to_own_data(self, client, seed, monkeypatch):
        mock_llms(monkeypatch)
        body = client.post("/chat", json={"query": "q"}).json()
        assert body["sql_query"]


class TestGracefulFallbacks:
    def test_invalid_query_sentinel_returns_graceful_message(self, client, seed, monkeypatch):
        mock_llms(monkeypatch, sql_content="SELECT 'INVALID_QUERY' LIMIT 1")
        resp = client.post("/chat", json={"query": "q"})
        assert resp.status_code == 200
        body = resp.json()
        assert "couldn't turn that into a query" in body["answer"]
        assert body["confidence"] == 0.0
        assert body["query_log_id"]

    def test_live_web_scope_uses_retrieved_web_context(self, client, seed, monkeypatch):
        mock_llms(monkeypatch)
        monkeypatch.setattr(
            "app.routes.chat.search_web",
            lambda query, company_name=None, prior_clarification=None, **kwargs: asyncio.sleep(0, result=["Live result for q"]),
        )
        resp = client.post("/chat", json={"query": "q", "source_scope": "live_web"})
        assert resp.status_code == 200
        assert resp.json()["answer"]

    def test_no_data_returns_graceful_message(self, client, seed):
        set_active(TEST_ID_NO_DATA)
        try:
            resp = client.post("/chat", json={"query": "q"})
        finally:
            set_active(TEST_ID)
        assert resp.status_code == 200
        assert "haven't uploaded" in resp.json()["answer"]

    def test_clarification_mode_flows_through_route(self, client, seed, monkeypatch):
        clar = {"question": "Which quarter did you mean?", "options": ["Q1", "Q2", "Q3"]}
        payload = {
            **PIPELINE_JSON,
            "answer": "",
            "insights": [],
            "summary": "",
            "root_causes": [],
            "recommendations": [],
            "confidence": 0.0,
            "clarification": clar,
        }
        mock_llms(monkeypatch, pipeline_json=payload)
        resp = client.post("/chat", json={"query": "how did the quarter go?"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["clarification"]["question"] == "Which quarter did you mean?"
        assert body["clarification"]["options"] == ["Q1", "Q2", "Q3"]
        assert body["answer"] == ""

    def test_clarification_with_null_options_flows_through_route(self, client, seed, monkeypatch):
        # The model sometimes emits options: null (seen live with Groq). That
        # must coerce to [] and still render as a clarification — never a
        # generic fallback.
        clar = {"question": "Which AI business should I compare?", "options": None}
        payload = {
            **PIPELINE_JSON,
            "answer": "",
            "insights": [],
            "summary": "",
            "root_causes": [],
            "recommendations": [],
            "confidence": 0.0,
            "clarification": clar,
        }
        mock_llms(monkeypatch, pipeline_json=payload)
        resp = client.post("/chat", json={"query": "which ai business is best?"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["clarification"]["question"] == "Which AI business should I compare?"
        assert body["clarification"]["options"] == []
        assert body["answer"] == ""

    def test_answer_without_visuals_gets_guaranteed_table(self, client, seed, monkeypatch):
        # The narrator returns a naked answer over real rows: the guarantee
        # must table/chart it from the seeded sales rows, values traceable.
        payload = {**PIPELINE_JSON, "visuals": []}
        mock_llms(monkeypatch, pipeline_json=payload)
        resp = client.post("/chat", json={"query": "how is revenue?"})
        assert resp.status_code == 200
        body = resp.json()
        kinds = [visual["visual_type"] for visual in body["visuals"]]
        assert "table" in kinds and "graph" in kinds
        table = next(v for v in body["visuals"] if v["visual_type"] == "table")
        flat = json.dumps(table["props"]["values"])
        assert "100" in flat and "250" in flat
        graph = next(v for v in body["visuals"] if v["visual_type"] == "graph")
        assert graph["props"]["chart_type"] == "bar"
        assert graph["props"]["labels"] == ["east", "west"]

    def test_followup_chart_uses_prior_answer_data(self, client, seed, monkeypatch):
        # Turn 1 logs an answer with a data preview; turn 2 ("show in chart
        # form", live web so no fresh rows) must resolve from the prior rows
        # instead of clarifying.
        mock_llms(monkeypatch, pipeline_json={**PIPELINE_JSON, "visuals": []})
        first = client.post("/chat", json={"query": "how is revenue?"})
        assert first.status_code == 200
        assert first.json()["data_preview"]

        monkeypatch.setattr(
            "app.routes.chat.search_web",
            lambda query, company_name=None, prior_clarification=None, **kwargs: asyncio.sleep(0, result=["Live result for q"]),
        )
        second = client.post(
            "/chat", json={"query": "show in chart form", "source_scope": "live_web"}
        )
        assert second.status_code == 200
        body = second.json()
        assert body["clarification"] is None
        kinds = [visual["visual_type"] for visual in body["visuals"]]
        assert "graph" in kinds
        graph = next(v for v in body["visuals"] if v["visual_type"] == "graph")
        assert graph["props"]["labels"] == ["east", "west"]

    def test_live_web_answer_carries_thinking_sources_and_citations(
        self, client, seed, monkeypatch
    ):
        from types import SimpleNamespace

        # A qualitative web answer: citations kept iff they point at listed
        # snippets, a sources table synthesized, and a thinking trace present.
        mock_llms(
            monkeypatch,
            pipeline_json={
                **PIPELINE_JSON,
                "answer": "Acme raised $50M [1] while others surged [7].",
                "visuals": [],
            },
        )
        monkeypatch.setattr(
            "app.routes.chat.search_web",
            lambda query, company_name=None, prior_clarification=None, **kwargs: asyncio.sleep(
                0,
                result=SimpleNamespace(
                    context=["Acme raised $50M in 2024", "Globex launched Y"],
                    sources=[
                        {
                            "title": "Acme funding",
                            "url": "https://a.example",
                            "provider": "Firecrawl",
                            "retrieved_at": "x",
                        },
                        {
                            "title": "Globex launch",
                            "url": "https://b.example",
                            "provider": "Firecrawl",
                            "retrieved_at": "x",
                        },
                    ],
                    market_data=[],
                ),
            ),
        )
        resp = client.post(
            "/chat", json={"query": "startup funding news", "source_scope": "live_web"}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "[1]" in body["answer"]
        assert "[7]" not in body["answer"]
        tables = [v for v in body["visuals"] if v["visual_type"] == "table"]
        # Figures only: no duplicate "Sources cited" table — sources render
        # once in the expandable section below the answer.
        assert [table["title"] for table in tables] == ["Figures cited"]
        assert tables[0]["props"]["columns"] == ["Figure", "Context"]
        assert body["thinking"]
        assert any("Judged" in step for step in body["thinking"])
        assert len(body["web_sources"]) == 2
        # No followups requested by the mock narration -> empty, not null.
        assert body["followups"] == []
        # Every listed source carries a title + provider for its citation.
        assert all(
            {"title", "provider"} <= set(source) for source in body["web_sources"]
        )


class TestWhyQuestionLiveWeb:
    def test_why_question_has_no_junk_visuals_or_jargon(
        self, client, seed, monkeypatch
    ):
        # Regression for the Tesla screenshots: "why sales of tesala cars is
        # dropping?" over two unrelated snippet percents yielded a "Cited
        # percents compared" bar, a "Revenue compared" table, and the
        # internal "Excluded from this comparison" sentence in the prose.
        # A why-question must get prose + citable figures, nothing else.
        from types import SimpleNamespace

        mock_llms(
            monkeypatch,
            pipeline_json={
                **PIPELINE_JSON,
                "answer": (
                    "Tesla sales are falling on weaker European demand and "
                    "tougher competition from other EV makers."
                ),
                "visuals": [],
            },
        )
        monkeypatch.setattr(
            "app.routes.chat.search_web",
            lambda query, company_name=None, prior_clarification=None, **kwargs: asyncio.sleep(
                0,
                result=SimpleNamespace(
                    context=[
                        "Tesla's European sales fell 9 percent in October as "
                        "competition intensified, Ars Technica reports.",
                        "Tesla's global vehicle deliveries are expected to "
                        "decline 7 percent this year, according to Visible "
                        "Alpha, after a 1 percent drop in 2024.",
                    ],
                    sources=[
                        {
                            "title": "Tesla Europe sales",
                            "url": "https://a.example",
                            "provider": "Ars Technica",
                            "retrieved_at": "x",
                        },
                        {
                            "title": "Tesla deliveries forecast",
                            "url": "https://b.example",
                            "provider": "Visible Alpha",
                            "retrieved_at": "x",
                        },
                    ],
                    market_data=[],
                ),
            ),
        )
        resp = client.post(
            "/chat",
            json={
                "query": "why sales of tesala cars is dropping?",
                "source_scope": "live_web",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        # A real answer, not a clarification dodge.
        assert body["clarification"] is None
        assert body["answer"]
        # No pipeline jargon in the prose.
        assert "Excluded from this comparison" not in body["answer"]
        assert "insufficient validated evidence" not in body["answer"]
        # No comparison-style visuals from the unrelated percent pair.
        kinds = [visual["visual_type"] for visual in body["visuals"]]
        assert "graph" not in kinds and "comparison" not in kinds
        assert not any(
            "compar" in str(visual.get("title", "")).lower()
            for visual in body["visuals"]
        )
        # Figures stay citable, with excerpt artifacts cleaned: no row
        # starts on "..." dots.
        tables = [v for v in body["visuals"] if v["visual_type"] == "table"]
        assert tables and tables[0]["title"] == "Figures cited"
        for row in tables[0]["props"]["values"]:
            assert not str(row[1]).lstrip().startswith("...")


class TestChatStream:
    def test_stream_emits_stages_then_result(self, client, seed, monkeypatch):
        import json as jsonlib

        mock_llms(monkeypatch, pipeline_json={**PIPELINE_JSON, "visuals": []})
        resp = client.post("/chat/stream", json={"query": "how is revenue?"})
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        events = [
            jsonlib.loads(line[len("data: "):])
            for line in resp.text.splitlines()
            if line.startswith("data: ")
        ]
        stages = [event["stage"] for event in events if "stage" in event]
        assert stages[:2] == ["evidence", "judging"]
        assert "narrating" in stages and "visuals" in stages

        results = [event["result"] for event in events if "result" in event]
        assert len(results) == 1
        assert results[0]["answer"]
        assert results[0]["query_log_id"]
        kinds = [visual["visual_type"] for visual in results[0]["visuals"]]
        assert "table" in kinds

    def test_stream_emits_answer_text_before_result(self, client, seed, monkeypatch):
        import json as jsonlib

        # Narration streams its JSON in chunks: the client must see {"text"}
        # prose deltas first, then the identical prose inside {"result"}.
        full = jsonlib.dumps(PIPELINE_JSON)
        chunks = [full[:20], full[20:60], full[60:]]

        async def fake_stream(**kwargs):
            for chunk in chunks:
                yield chunk

        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.stream_response", fake_stream
        )
        monkeypatch.setattr(
            "app.routes.chat.generate_response", _sql_fake(HAPPY_SQL)
        )
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        resp = client.post(
            "/chat/stream", json={"query": "What is the average daily revenue?"}
        )
        assert resp.status_code == 200

        events = [
            jsonlib.loads(line[len("data: "):])
            for line in resp.text.splitlines()
            if line.startswith("data: ")
        ]
        texts = [event["text"] for event in events if "text" in event]
        results = [event["result"] for event in events if "result" in event]
        assert len(texts) >= 2
        assert len(results) == 1
        # Post-narration grounding may append notes (exclusion disclosure),
        # so the streamed prose is a prefix of — never different from — the
        # final answer.
        assert results[0]["answer"].startswith("".join(texts))
        assert "".join(texts) == PIPELINE_JSON["answer"]


class TestFlagEndpoint:
    def test_flag_own_answer_lands_on_query_log(self, client, seed, monkeypatch):
        mock_llms(monkeypatch)
        log_id = uuid.UUID(client.post("/chat", json={"query": "q"}).json()["query_log_id"])
        resp = client.post("/chat/flag", json={"query_log_id": str(log_id)})
        assert resp.status_code == 200
        assert resp.json() == {"query_log_id": str(log_id), "flagged": True}

        async def check():
            async with seed() as s:
                row = (
                    await s.execute(select(QueryLogs).where(QueryLogs.id == log_id))
                ).scalar_one()
                return row.flagged

        assert asyncio.run(check()) is True

    def test_flag_other_users_log_is_404(self, client, seed):
        resp = client.post("/chat/flag", json={"query_log_id": str(OTHER_LOG_ID)})
        assert resp.status_code == 404


class TestQuota:
    def test_window_exhausted_returns_429(self, client, seed, monkeypatch):
        # usage.WINDOW_QUESTIONS_LIMIT is raised for general testing; pin it
        # back to the spec's small window here so exhaustion is reachable.
        from app.utils import usage as usage_mod

        monkeypatch.setattr(usage_mod, "WINDOW_QUESTIONS_LIMIT", 4)
        set_active(TEST_ID_QUOTA)
        try:
            quota_sql = (
                f"SELECT created_at, revenue, region FROM {QUOTA_USER_TABLE} LIMIT 100"
            )
            mock_llms(monkeypatch, sql_content=quota_sql)
            for _ in range(4):
                resp = client.post("/chat", json={"query": "q"})
                assert resp.status_code == 200
            resp = client.post("/chat", json={"query": "q"})
            assert resp.status_code == 429
            assert "window" in resp.json()["detail"]
        finally:
            set_active(TEST_ID)


class TestExternalContextClarification:
    def test_own_data_scope_with_external_request_asks_clarification(
        self, client, seed, monkeypatch
    ):
        mock_llms(monkeypatch)
        resp = client.post(
            "/chat",
            json={
                "query": "check the news on fuel prices this month",
                "source_scope": "own_data",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["clarification"] is not None
        assert (
            body["clarification"]["question"]
            == "Want me to also check live sources for this one?"
        )
        assert body["clarification"]["options"] == [
            "Yes, check live sources too",
            "No, just my data",
        ]
        assert body["confidence"] == 0.0

    def test_own_data_scope_plain_question_does_not_clarify(
        self, client, seed, monkeypatch
    ):
        mock_llms(monkeypatch)
        resp = client.post(
            "/chat",
            json={"query": "What is the average daily revenue?", "source_scope": "own_data"},
        )
        assert resp.status_code == 200
        assert resp.json()["clarification"] is None

    def test_external_context_yes_reply_triggers_live_search(
        self, client, seed, monkeypatch
    ):
        mock_llms(monkeypatch)
        first = client.post(
            "/chat",
            json={
                "query": "check the news on fuel prices this month",
                "source_scope": "own_data",
            },
        )
        assert first.status_code == 200
        assert first.json()["clarification"] is not None

        called = {}

        async def fake_search(query, company_name=None, prior_clarification=None, **kwargs):
            called["yes"] = True
            return ["Live result for yes"]

        monkeypatch.setattr("app.routes.chat.search_web", fake_search)
        second = client.post(
            "/chat",
            json={"query": "Yes, check live sources too", "source_scope": "own_data"},
        )
        assert second.status_code == 200
        assert called.get("yes") is True


class TestSqlSelfCorrection:
    """Phase 3 (reliability hardening): one bounded SQL retry with the real
    error + real schema fed back, instead of an immediate rephrase ask."""

    BAD_SQL = f"SELECT nonexistent_column FROM {USER_TABLE} LIMIT 100"

    def test_sql_error_triggers_one_retry_and_succeeds(
        self, client, seed, monkeypatch
    ):
        sql_calls = {"n": 0}

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_calls["n"] += 1
            content = self.BAD_SQL if sql_calls["n"] == 1 else HAPPY_SQL
            return {"content": content, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        resp = client.post(
            "/chat",
            json={"query": "What is the average daily revenue?", "source_scope": "own_data"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["answer"]
        assert body["visuals"]
        assert USER_TABLE in body["sql_query"]
        assert "nonexistent_column" not in body["sql_query"]
        assert sql_calls["n"] == 2

    def test_sql_error_retry_also_fails_returns_honest_fallback(
        self, client, seed, monkeypatch
    ):
        sql_calls = {"n": 0}

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_calls["n"] += 1
            return {"content": self.BAD_SQL, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        resp = client.post(
            "/chat",
            json={"query": "What is the average daily revenue?", "source_scope": "own_data"},
        )
        # The retry must not mask a genuinely bad question: today's exact
        # graceful fallback stands, and the retry stays bounded (no loop).
        assert resp.status_code == 200
        assert "Couldn't run the query" in resp.json()["answer"]
        assert sql_calls["n"] == 2

    def test_sql_success_on_first_try_never_triggers_retry(
        self, client, seed, monkeypatch
    ):
        sql_calls = {"n": 0}

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_calls["n"] += 1
            return {"content": HAPPY_SQL, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        resp = client.post(
            "/chat",
            json={"query": "What is the average daily revenue?", "source_scope": "own_data"},
        )
        assert resp.status_code == 200
        assert resp.json()["answer"]
        assert sql_calls["n"] == 1


class TestConversationContinuity:
    """Part A: a bare follow-up in the same thread_id reaches SQL
    generation with the previous question as labeled context."""
    def test_followup_sql_prompt_contains_prior_question(
        self, client, seed, monkeypatch
    ):
        sql_prompts = []

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_prompts.append(prompt)
            return {"content": HAPPY_SQL, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        first = client.post(
            "/chat",
            json={
                "query": "What was revenue by region in 2024?",
                "source_scope": "own_data",
                "thread_id": "thread-a",
            },
        )
        assert first.status_code == 200
        second = client.post(
            "/chat",
            json={
                "query": "what about last month",
                "source_scope": "own_data",
                "thread_id": "thread-a",
            },
        )
        assert second.status_code == 200
        assert len(sql_prompts) == 2
        assert "Previous question in this conversation" not in sql_prompts[0]
        assert "Previous question in this conversation" in sql_prompts[1]
        assert "What was revenue by region in 2024?" in sql_prompts[1]

    def test_cross_thread_isolation_no_leakage(
        self, client, seed, monkeypatch
    ):
        """A follow-up in thread-b must NOT see thread-a's prior question.

        Thread isolation (P0#20): there is no shared "default" bucket — each
        thread's prior context is scoped to its own thread_id only.
        """
        sql_prompts = []

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_prompts.append(prompt)
            return {"content": HAPPY_SQL, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        first = client.post(
            "/chat",
            json={
                "query": "What was revenue by region in 2024?",
                "source_scope": "own_data",
                "thread_id": "thread-a",
            },
        )
        assert first.status_code == 200
        second = client.post(
            "/chat",
            json={
                "query": "what about last month",
                "source_scope": "own_data",
                "thread_id": "thread-b",
            },
        )
        assert second.status_code == 200
        assert len(sql_prompts) == 2
        assert "Previous question in this conversation" not in sql_prompts[1]
        assert "What was revenue by region in 2024?" not in sql_prompts[1]

    def test_missing_thread_id_falls_back_to_latest_thread_only(
        self, client, seed, monkeypatch
    ):
        """No thread_id: the explicit fallback reuses at most the SINGLE
        latest turn (latest thread only) — never a scan across every past
        conversation's history."""
        sql_prompts = []

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_prompts.append(prompt)
            return {"content": HAPPY_SQL, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        first_resp = client.post(
            "/chat",
            json={
                "query": "What was revenue by region in 2024?",
                "source_scope": "own_data",
                "thread_id": "thread-a",
            },
        )
        assert first_resp.status_code == 200
        second_resp = client.post(
            "/chat",
            json={
                "query": "How is profit trending?",
                "source_scope": "own_data",
                "thread_id": "thread-b",
            },
        )
        assert second_resp.status_code == 200
        # Pin distinct timestamps: SQLite's CURRENT_TIMESTAMP has only
        # second precision, so back-to-back test posts would tie on
        # created_at and "latest" would be ambiguous.
        from datetime import datetime as _dt

        async def _stamp_order():
            async with seed() as s:
                for body, ts in (
                    (first_resp.json(), _dt(2024, 1, 1)),
                    (second_resp.json(), _dt(2024, 2, 1)),
                ):
                    row = (
                        await s.execute(
                            select(QueryLogs).where(
                                QueryLogs.id == uuid.UUID(body["query_log_id"])
                            )
                        )
                    ).scalar_one()
                    row.created_at = ts
                await s.commit()

        asyncio.run(_stamp_order())
        resp = client.post(
            "/chat",
            json={"query": "what about last month", "source_scope": "own_data"},
        )
        assert resp.status_code == 200
        assert len(sql_prompts) == 3
        # Latest thread only: thread-b's turn is the fallback context;
        # thread-a's older turn must not leak in alongside it.
        assert "How is profit trending?" in sql_prompts[2]
        assert "What was revenue by region in 2024?" not in sql_prompts[2]


class TestForecasting:
    """Part D (specs/11 §3.2): a forecast-phrased question over the user's
    own time-series data yields an Actual/Projected graph visual plus a
    narration framed as a projection (method + confidence range)."""

    def test_forecast_question_produces_actual_projected_graph(
        self, client, seed, monkeypatch
    ):
        async def add_rows():
            async with seed() as s:
                await s.execute(
                    text(
                        f'INSERT INTO "{USER_TABLE}" (id, created_at, revenue, region) VALUES '
                        '(10, "2024-02-01", 300, "east"), '
                        '(11, "2024-03-01", 350, "west"), '
                        '(12, "2024-04-01", 400, "east"), '
                        '(13, "2024-05-01", 450, "west")'
                    )
                )
                await s.commit()

        asyncio.run(add_rows())

        monkeypatch.setattr(
            "app.routes.chat.generate_response", _sql_fake(HAPPY_SQL)
        )
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(
                {
                    **PIPELINE_JSON,
                    "answer": (
                        "A projection (not a fact): next month's revenue is "
                        "projected at 500.0 (linear regression over the "
                        "available history, confidence range 490.0-510.0). "
                        "Assumes the recent trend continues unchanged."
                    ),
                    "visuals": [],
                }
            ),
        )
        resp = client.post(
            "/chat",
            json={
                "query": "forecast next month's revenue",
                "source_scope": "own_data",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "projection" in body["answer"].lower()
        graphs = [v for v in body["visuals"] if v["visual_type"] == "graph"]
        assert graphs, "expected an Actual/Projected forecast graph"
        names = [d["name"] for d in graphs[0]["props"]["datasets"]]
        assert "Actual" in names and "Projected" in names


class TestDocumentEvidence:
    """Part C: uploaded-PDF evidence merges into the answer with a reserved
    sub-budget, tagged as your_documents (never crowded out by web)."""

    TEST_ID_DOCS = uuid.UUID("eeeeeeee-0000-1111-2222-333344445555")

    def _mock_docs(self, monkeypatch):
        async def fake_docs(db, user_id, query_text, file_ids=None):
            return (
                ["Annual revenue was five million, per the report."],
                [
                    {
                        "title": "report.pdf",
                        "url": "",
                        "provider": "your_documents",
                        "retrieved_at": "2026-09-13T00:00:00+00:00",
                    }
                ],
            )

        monkeypatch.setattr(
            "app.services.data.vector_store.retrieve_document_evidence", fake_docs
        )

    def test_document_sources_merge_ahead_of_web(self, client, seed, monkeypatch):
        mock_llms(monkeypatch)
        self._mock_docs(monkeypatch)
        resp = client.post(
            "/chat",
            json={"query": "what was annual revenue?", "source_scope": "own_data"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["web_sources"], "expected merged document sources"
        assert body["web_sources"][0]["provider"] == "your_documents"
        assert body["web_sources"][0]["title"] == "report.pdf"

    def test_pdf_only_user_skips_sql_and_answers_from_documents(
        self, client, seed, monkeypatch
    ):
        async def add_docs_user():
            async with seed() as s:
                s.add(
                    User(
                        id=self.TEST_ID_DOCS,
                        email="docs@example.com",
                        auth_provider="email",
                        plan="free",
                        is_active=True,
                        is_verified=True,
                    )
                )
                s.add(
                    FileUpload(
                        id=uuid.uuid4(),
                        user_id=self.TEST_ID_DOCS,
                        file_name="report.pdf",
                        file_type="application/pdf",
                        file_size=10,
                        status="completed",
                        pinecone_namespace="vector:fake",
                    )
                )
                await s.commit()

        asyncio.run(add_docs_user())

        sql_calls = {"n": 0}

        async def sql_fake(prompt, system_prompt, temperature=0.3, max_tokens=512, **kwargs):
            sql_calls["n"] += 1
            return {"content": HAPPY_SQL, "source": "groq", "usage": None}

        monkeypatch.setattr("app.routes.chat.generate_response", sql_fake)
        monkeypatch.setattr(
            "app.services.llm.langchain_pipeline.generate_response",
            _pipeline_fake(PIPELINE_JSON),
        )
        self._mock_docs(monkeypatch)
        set_active(self.TEST_ID_DOCS)
        try:
            resp = client.post(
                "/chat",
                json={"query": "summarize my report", "source_scope": "own_data"},
            )
        finally:
            set_active(TEST_ID)
        assert resp.status_code == 200
        body = resp.json()
        assert body["answer"]
        assert body["sql_query"] is None
        assert sql_calls["n"] == 0

def test_model_provider_revenue_followup(client, seed, monkeypatch):
    from types import SimpleNamespace

    mock_llms(monkeypatch)

    async def search(query, company_name=None, **kwargs):
        request = kwargs.get("revenue_request")
        if request:
            assert request.companies == ("Anthropic", "OpenAI", "Alphabet")
            assert len(query) == 3
            texts = [f"| Year | OpenAI Revenue |\n| {request.years[-1]} | $45M |"]
        else:
            rows = ("\n| Rank | Model | Score |\n| 1 | Claude A | 90% |\n"
                    "| 2 | GPT-5 | 80% |\n| 3 | Claude B | 70% |\n| 4 | Gemini X | 60% |")
            texts = [name + rows for name in ("SWE-bench Verified", "GPQA Diamond")]
        return SimpleNamespace(context=texts, sources=[
            {"url": f"https://example.org/{i}", "title": "Source", "provider": "Test"}
            for i in range(len(texts))
        ])

    monkeypatch.setattr("app.routes.chat.search_web", search)
    body = {"source_scope": "live_web", "thread_id": "model-revenue"}
    for question in ("latest model evaluation of coding and reasoning of top 4 models",
                     "now compare the revenue of these in last 4 years os these top 4"):
        response = client.post("/chat", json={**body, "query": question})
        assert response.status_code == 200
    table, = response.json()["visuals"]
    assert table["title"] == "Annual company revenue"
    assert table["props"]["values"][1] == ["OpenAI [1]", "—", "—", "—", "$45M"]


def test_greetings_bypass_research_in_all_scopes(client, seed, monkeypatch):
    from unittest.mock import AsyncMock

    prior = AsyncMock()
    monkeypatch.setattr("app.routes.chat._load_prior_context", prior)
    for scope, query in (("live_web", "hi"), ("own_data", " Hello there! "), ("both", "👋")):
        body = {"query": query, "source_scope": scope, "thread_id": "greeting"}
        response = client.post("/chat/stream", json=body)
        assert response.status_code == 200
        frame, = [line for line in response.text.splitlines() if line.startswith("data: ")]
        output = json.loads(frame[6:])["result"]
        assert output["research_state"]["intent"] == "greeting"
        assert output["query_log_id"] and output["answer"].startswith("Hi!")
        assert not output["sql_query"] and not output["web_sources"] and not output["visuals"]
    prior.assert_not_awaited()


def test_greeting_with_question_still_runs_search(client, seed, monkeypatch):
    from unittest.mock import AsyncMock

    mock_llms(monkeypatch)
    search = AsyncMock(return_value=["A real question"])
    monkeypatch.setattr("app.routes.chat.search_web", search)
    response = client.post("/chat", json={"query": "Hi, compare sales", "source_scope": "live_web"})
    assert response.status_code == 200
    search.assert_awaited_once()


def test_us_valuation_joins_by_ticker_and_keeps_revenue_order(client, seed, monkeypatch):
    from app.services import us_valuation as us

    def page(metric, companies):
        rows = "".join(
            f'<tr><td>{i}</td><td><a href="/stocks/{ticker.lower()}/">'
            f'<div title="{name}">{name}</div><div>{ticker}</div></a></td>'
            f'<td>{value}</td><td>United States</td></tr>'
            for i, (ticker, name, value) in enumerate(companies, 1)
        )
        return f"<table><tr><th>Rank</th><th>Company</th><th>{metric}</th></tr>{rows}</table>"

    async def read(_, url):
        if url == us.REVENUE:
            return page("Revenue", [("AAA", "First", "800B"), ("BBB", "Second", "500B"),
                                    ("CCC", "Third", "400B")])
        if url == us.CAP:
            return page("Market Cap", [("BBB", "Second", "3T"), ("AAA", "First", "123B"),
                                       ("ZZZ", "Unrelated", "99B")])
        return ""

    monkeypatch.setattr(us, "_read", read)
    q = "valuation of top 3 company in usa - Provide latest market capitalization for the top 3 US companies by revenue"
    body = {"source_scope": "live_web", "thread_id": "valuation"}
    result = client.post("/chat", json={"query": q, **body}).json()
    table, = result["visuals"]
    assert table["props"]["values"] == [
        [1, "First (AAA)", "$800B", "$123B"],
        [2, "Second (BBB)", "$500B", "$3T"],
        [3, "Third (CCC)", "$400B", "—"],
    ]
    assert "CCC" in result["answer"] and len(result["web_sources"]) == 2
    assert result["query_log_id"]

    follow = "Would you like to see the revenue figures for these companies to compare with their market caps?"
    second = client.post("/chat", json={"query": follow, **body}).json()
    assert second["visuals"][0]["props"] == table["props"]
    plural = "Compare their revenues and market caps side by side."
    third = client.post("/chat", json={"query": plural, **body}).json()
    assert third["visuals"][0]["props"] == table["props"]


def test_web_followup_keeps_new_measure_and_scope():
    from app.routes.chat import _web_followup
    q = "Would you like to see rainfall for these cities?"
    prior = "Cities with the most sunshine"
    assert _web_followup(q, prior, {"scope_effective": "live_web"}) == (
        "Show rainfall for these cities? [previous question: Cities with the most sunshine]", None)
    assert _web_followup(q, prior, {"scope_effective": "own_data"}) == (q, None)



def test_us_valuation_requires_a_current_us_revenue_cohort(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from app.services import us_valuation as us

    q = "Provide latest market capitalization for the top 10 U.S. companies by revenue"
    assert us.valuation_count(q) == 10
    for other in (q + " in 2022", q.replace("U.S.", "German"), q.replace("revenue", "profit"),
                  q.replace("companies", "software companies"), "top 10 US companies by market cap"):
        assert us.valuation_count(other) is None
    monkeypatch.setattr(us, "_read", AsyncMock(return_value="<p>KOSE A005930 943 billion</p>"))
    output = asyncio.run(us.valuation_answer(10))
    assert not output.visuals and not output.web_sources and "couldn’t verify" in output.answer


def test_golden_sales_chat(client, seed, monkeypatch):
    """Exercise all 14 sales questions including the same-thread chart change."""
    from pathlib import Path
    from scripts.eval_sql import load_cases, rows_match

    directory = Path(__file__).resolve().parents[1] / "evals"
    fixtures, cases = load_cases(directory / "sql_golden.jsonl")
    cases += [json.loads(line) for line in (directory / "chat_visuals.jsonl").read_text().splitlines()
              if line.startswith("{")]

    async def load_sales():
        async with seed() as session:
            await session.execute(text(f'DROP TABLE "{USER_TABLE}"'))
            await session.execute(text(f'CREATE TABLE "{USER_TABLE}" (order_date DATE, region TEXT, '
                                       'product TEXT, revenue INTEGER, units INTEGER)'))
            await session.execute(
                text(f'INSERT INTO "{USER_TABLE}" VALUES (:order_date,:region,:product,:revenue,:units)'),
                [dict(zip(fixtures["sales"]["columns"], row)) for row in fixtures["sales"]["rows"]],
            )
            await session.commit()

    asyncio.run(load_sales())
    # The only model-dependent case is an unsupported metric. Its SQL
    # sentinel is simulated here. The live eval checks the actual model.
    model_calls = []

    async def unavailable(prompt, **kwargs):
        model_calls.append(prompt)
        return {"content": "SELECT 'INVALID_QUERY' LIMIT 1"}

    monkeypatch.setattr("app.routes.chat.generate_response", unavailable)
    for case in cases:
        if not case.get("followup"):
            thread = case["id"]
        body = client.post("/chat", json={"query": case["question"], "thread_id": thread}).json()
        assert body["answer"] and body["query_log_id"], case["id"]
        if case.get("expect_invalid"):
            assert not body["visuals"] and not body["sql_query"] and body["confidence"] == 0
            assert "Available fields" in body["answer"]
            continue
        assert len(body["visuals"]) == 1, case["id"]
        if "chart" in case:
            props = body["visuals"][0]["props"]
            assert props["chart_type"] == case["chart"]
            assert props["labels"] == list(case["series"])
            assert props["datasets"][0]["values"] == list(case["series"].values())
            if case.get("followup"):
                assert body["sql_query"] == previous_sql
        else:
            assert rows_match(body["data_preview"], case["expected"]), case["id"]
        previous_sql = body["sql_query"]
    # Reproduce a live format-only chain. No new SQL, changed order or duplicate cards.
    for shape in ("table", "pie", "bar"):
        result = client.post("/chat", json={"query": "Show that as a " + shape + ("" if shape == "table" else " chart"),
                                            "thread_id": thread}).json()
        assert len(result["visuals"]) == 1
        assert result["sql_query"] == previous_sql
        assert result["data_preview"] == body["data_preview"]
        props = result["visuals"][0]["props"]
        if shape == "table":
            assert props == {"columns": ["Product", "Units"], "values": [["B", 28], ["A", 22]]}
        else:
            assert props == {**body["visuals"][0]["props"], "chart_type": shape}
    assert len(model_calls) == 1 and "churn" in model_calls[0]


def test_web_chart_change_keeps_citations_in_thread(client, seed, monkeypatch):
    from app.services.public_series import _series

    async def series(query):
        assert "population" in query
        return _series("Population rose", "Population by year", "Population", "people",
                       {"2019": 100, "2020": 123}, "line", "World Bank", "https://api.worldbank.org/")

    monkeypatch.setattr("app.routes.chat.public_series", series)
    opts = {"thread_id": "yearly", "source_scope": "live_web"}
    first = client.post("/chat", json={**opts, "query": "Show population by year"}).json()
    second = client.post("/chat", json={**opts, "query": "Show that as a bar chart"}).json()
    assert second["web_sources"] == first["web_sources"]
    assert second["visuals"][0]["props"] == {**first["visuals"][0]["props"], "chart_type": "bar"}
    assert second["query_log_id"] != first["query_log_id"]


def test_aggregate_ranking_keeps_ties_and_rejects_unresolved_filters():
    import sqlite3
    from app.services.data.simple_aggregate import plan_aggregate

    profile = {"row_count": 3, "columns": [
        {"name": "channel", "type": "text", "distinct": 3},
        {"name": "sales", "type": "numeric"},
    ]}
    plan = plan_aggregate("Which channel had the highest sales?", profile, "orders")
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE orders(channel TEXT, sales INTEGER)")
        conn.execute("INSERT INTO orders VALUES ('Direct', 30), ('Retail', 30), ('Online', 10)")
        rows = [dict(row) for row in conn.execute(plan.sql)]
    assert [row["winner"] for row in rows] == ["Direct", "Retail"]
    assert "tied" in plan.answer(rows, profile).answer
    assert plan_aggregate("Total sales for California", profile, "orders") is None


def test_chart_change_rejects_new_filters_and_unsuitable_axes():
    from app.services.grouped_chart import chart_change, change_chart
    from app.services.public_series import _series

    assert chart_change("Show that as a bar chart for 2021") is None
    series = _series("Population", "Population by year", "Population", "people",
                     {"2019": 100, "2020": 123}, "line", "World Bank", "https://api.worldbank.org/")
    assert change_chart(series.model_dump(), "pie") is None
    series.visuals[0].props["labels"] = ["East", "West"]
    assert change_chart(series.model_dump(), "line") is None


def test_public_change_uses_raw_data_after_chart_switches(client, seed, monkeypatch):
    from app.services.public_series import _bank_result

    async def series(query):
        assert "life expectancy" in query
        rows = [
            {"date": str(year), "countryiso3code": "FRA", "country": {"value": "France"},
             "indicator": {"id": "SP.DYN.LE00.IN"}, "value": value}
            for year, value in [(2017, 82.5756097560976), (2018, 82.6756097560976),
                                (2019, 82.8268292682927), (2020, 82.1756097561), (2021, 82.3243902439024)]
        ]
        return _bank_result([{}, rows], ("FRA", "life expectancy", 2017, 2021),
                            "https://api.worldbank.org/", "line")

    monkeypatch.setattr("app.routes.chat.public_series", series)

    def ask(q):
        response = client.post("/chat", json={"thread_id": "life", "source_scope": "live_web", "query": q})
        assert response.status_code == 200
        return response.json()

    original = ask("Show France life expectancy from 2017 to 2021 using the World Bank")
    assert "82.58 years" in original["answer"] and "82.32 years" in original["answer"]
    table = ask("Show that as a table")
    changed = ask(original["followups"][0])
    assert "decreased by 0.25 years" in changed["answer"] and "[1]" in changed["answer"]
    assert changed["web_sources"] == original["web_sources"]
    assert changed["visuals"] == table["visuals"]
    assert not changed["followups"]
    bar = ask("Show it as a bar chart")
    assert bar["visuals"][0]["props"]["datasets"] == original["visuals"][0]["props"]["datasets"]
    subperiod = ask("What was the percentage change between 2019 and 2020?")
    assert "decreased by 0.79%" in subperiod["answer"]


def test_change_ignores_new_filters_and_ambiguous_dates():
    from app.services.grouped_chart import change_periods, series_change
    from app.services.public_series import _series

    assert change_periods("How much did it change in the East region?") is None
    assert change_periods("How much did it change from 2020 to 2021 for Canada?") is None
    payload = _series("Count", "Count by day", "Count", "people",
                      {"2024-03-01": 10, "2025-03-01": 100, "2025-03-12": 90},
                      "line", "Example", "https://example.org").model_dump()
    assert series_change(payload, ("march 1", "march 12")) is None
    assert series_change(payload, ("2023", "2024")) is None
    response = series_change(payload, ("march 1, 2025", "march 12"))
    assert "decreased by 10 people" in response.answer


def test_stream_sends_verified_chart_before_logged_result(client, seed, monkeypatch):
    from app.services.public_series import _series

    async def series(query):
        return _series("Population rose", "Population by year", "Population", "people",
                       {"2019": 100, "2020": 123}, "line", "World Bank", "https://api.worldbank.org/")

    monkeypatch.setattr("app.routes.chat.public_series", series)
    response = client.post("/chat/stream", json={
        "query": "Chart population by year", "source_scope": "live_web", "thread_id": "chart-sse",
    })
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[0] == {"stage": "chart_pending"}
    result = events[-1]["result"]
    assert result["query_log_id"]
    assert [e for e in events if "text" in e or "visual" in e] == [
        {"text": result["answer"]}, {"visual": result["visuals"][0]},
    ]
