"""The specs/06 §3 contract, applied to langchain_pipeline.py (Phase B4).

Covers the migration: 7 real visual types (Literal-constrained), `props`
instead of `chart_data`, bounded confidence (0..1), the `clarification`
alternate mode, the fixed mutable-default, prompt-row truncation, and hedged
causal language instructions - plus graceful fallback on malformed LLM output.
"""

import asyncio

import pytest
from pydantic import ValidationError

import app.services.llm.langchain_pipeline as pipeline_mod
from app.services.llm.langchain_pipeline import (
    Decision,
    PipelineOutput,
    VisualOutput,
    build_prompt,
    detect_preferred_visual,
    judge_sufficiency,
    sanitize_citations,
    _truncate_rows,
    run_pipeline,
)


class TestSchemaContract:
    def test_visual_output_accepts_all_7_real_types(self):
        for vtype in ("metric", "graph", "table", "comparison", "insight", "alert", "status"):
            v = VisualOutput(visual_type=vtype, props={"x": 1}, title="t")
            assert v.visual_type == vtype

    def test_visual_output_rejects_old_fictional_type(self):
        with pytest.raises(ValidationError):
            VisualOutput(visual_type="line_chart", props={}, title="t")

    def test_visual_output_props_is_free_dict(self):
        v = VisualOutput(visual_type="metric", props={"label": "Rev", "value": 5}, title="t")
        assert v.props == {"label": "Rev", "value": 5}

    def test_confidence_must_be_bounded_0_to_1(self):
        PipelineOutput(
            answer="x", visuals=[], insights=[], summary="",
            root_causes=[], recommendations=[], news_context=[],
            anomalies=[], confidence=0.0,
        )
        with pytest.raises(ValidationError):
            PipelineOutput(
                answer="x", visuals=[], insights=[], summary="",
                root_causes=[], recommendations=[], news_context=[],
                anomalies=[], confidence=1.5,
            )


class TestSystemPrompt:
    def test_teaches_the_7_real_types(self):
        for t in ("metric", "graph", "table", "comparison", "insight", "alert", "status"):
            assert t in pipeline_mod.SYSTEM_PROMPT

    def test_hedged_causal_language_rule(self):
        assert "hedged causal language" in pipeline_mod.SYSTEM_PROMPT
        assert "A possible contributing factor" in pipeline_mod.SYSTEM_PROMPT or "correlates with" in pipeline_mod.SYSTEM_PROMPT

    def test_no_old_fictional_types(self):
        for stale in ("line_chart", "bar_chart", "kpi_card", "india_map", "funnel_chart", "heatmap"):
            assert stale not in pipeline_mod.SYSTEM_PROMPT

    def test_no_text_charts_rule(self):
        assert "NO TEXT CHARTS" in pipeline_mod.SYSTEM_PROMPT

    def test_domain_and_source_boundaries_are_explicit(self):
        assert "DOMAIN BOUNDARY" in pipeline_mod.SYSTEM_PROMPT
        assert "CONTEXT BOUNDARY" in pipeline_mod.SYSTEM_PROMPT
        assert "SOURCE BOUNDARY" in pipeline_mod.SYSTEM_PROMPT
        assert "current query and its evidence inventory" in pipeline_mod.DECISION_SYSTEM_PROMPT
        assert "current query" in pipeline_mod.PLAN_SYSTEM_PROMPT


class TestTruncation:
    def test_rows_past_cap_are_truncated_with_note(self):
        rows = [{"n": i} for i in range(100)]
        truncated, note = _truncate_rows(rows, max_rows=50)
        assert len(truncated) == 50
        assert "50" in note and "100" in note

    def test_rows_under_cap_unchanged(self):
        rows = [{"n": 1}, {"n": 2}]
        truncated, note = _truncate_rows(rows, max_rows=50)
        assert truncated == rows and note == ""


def _pipeline_json(**overrides):
    default = {
        "answer": "Revenue averaged 175.0 across the last 2 periods.",
        "visuals": [
            {
                "visual_type": "metric",
                "props": {"label": "Average daily revenue", "value": 175.0},
                "title": "Average revenue",
            }
        ],
        "insights": ["A possible contributing factor is the seasonal ramp."],
        "summary": "Moderate growth across the window.",
        "root_causes": ["Correlates with the launch week, a likely contributor."],
        "recommendations": ["Consider pacing spend earlier in the week."],
        "news_context": [],
        "anomalies": [],
        "confidence": 0.85,
        "clarification": None,
    }
    default.update(overrides)
    return default


class TestRunPipeline:
    def test_run_pipeline_returns_structured_output(self, monkeypatch):
        import json

        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            return {
                "content": json.dumps(_pipeline_json()),
                "source": "groq",
                "usage": None,
            }

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        async def scenario():
            output = await run_pipeline(
                user_query="what is average revenue?",
                db_data=[{"revenue": 100}, {"revenue": 250}],
                computed_numbers={"averages": {"revenue": 175.0}},
                source_scope="own_data",
            )
            return output

        output = asyncio.run(scenario())
        assert output.answer
        assert output.visuals[0].visual_type == "metric"
        assert 0.0 <= output.confidence <= 1.0
        assert output.clarification is None
        assert output.sql_query is None  # traceability fields are route-filled

    def test_clarification_is_a_working_mode(self, monkeypatch):
        import json

        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            return {
                "content": json.dumps(
                    _pipeline_json(
                        answer="",
                        insights=[],
                        summary="",
                        root_causes=[],
                        recommendations=[],
                        confidence=0.0,
                        clarification={
                            "question": "Which quarter did you mean?",
                            "options": ["This quarter", "Last quarter"],
                        },
                    )
                ),
                "source": "groq",
                "usage": None,
            }

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        async def scenario():
            return await run_pipeline(
                user_query="how did Q1 go?",
                db_data=[{"revenue": 100}],
            )

        output = asyncio.run(scenario())
        assert output.clarification is not None
        assert output.clarification.question
        assert output.clarification.options
        assert output.answer == ""

    def test_clarification_with_null_options_stays_clarification(self, monkeypatch):
        import json

        # Live bug: Groq returned {"question": ..., "options": null}, which
        # failed PipelineOutput validation and degraded to a generic fallback
        # instead of showing the clarification question. None coerces to [].
        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            return {
                "content": json.dumps(
                    _pipeline_json(
                        answer="",
                        insights=[],
                        summary="",
                        root_causes=[],
                        recommendations=[],
                        confidence=0.0,
                        clarification={
                            "question": "Which AI business should I compare?",
                            "options": None,
                        },
                    )
                ),
                "source": "groq",
                "usage": None,
            }

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        async def scenario():
            return await run_pipeline(
                user_query="which ai business is best?",
                db_data=[{"revenue": 100}],
            )

        output = asyncio.run(scenario())
        assert output.clarification is not None
        assert output.clarification.question == "Which AI business should I compare?"
        assert output.clarification.options == []
        assert output.answer == ""

    def test_malformed_json_falls_back_with_zero_confidence(self, monkeypatch):
        # Garbage narration AND an empty rescue reply: nothing honest to say,
        # so the generic fallback stands (confidence 0.0, no visuals).
        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            if "plain sentences" in system_prompt:
                return {"content": "   ", "source": "groq", "usage": None}
            return {"content": "not json at all", "source": "groq", "usage": None}

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        async def scenario():
            return await run_pipeline(user_query="q", db_data=[{}])

        output = asyncio.run(scenario())
        assert output.confidence == 0.0
        assert output.visuals == []

    def test_validation_failure_falls_back(self, monkeypatch):
        import json

        # confidence out of range -> ValidationError -> fallback
        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            return {"content": json.dumps(_pipeline_json(confidence=9.9)), "source": "groq", "usage": None}

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        async def scenario():
            return await run_pipeline(user_query="q", db_data=[{}])

        output = asyncio.run(scenario())
        assert output.confidence == 0.0

    def test_mutable_default_is_gone(self, monkeypatch):
        # Two sequential calls must not share a news_context default list.
        import json

        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            assert "News Context" in prompt
            return {"content": json.dumps(_pipeline_json()), "source": "groq", "usage": None}

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        async def scenario():
            await run_pipeline(user_query="q1", db_data=[{"revenue": 1}])
            await run_pipeline(user_query="q2", db_data=[{"revenue": 2}])
            return True

        assert asyncio.run(scenario())

    def test_mutable_default_always_set_to_fresh_empty(self):
        # Directly assert the default is None (not a shared list) in the signature.
        import inspect

        sig = inspect.signature(run_pipeline)
        assert sig.parameters["news_context"].default is None
        assert sig.parameters["computed_numbers"].default is None


class TestBuildPrompt:
    def test_computed_numbers_are_presented_as_precomputed(self):
        prompt = build_prompt(
            "avg rev",
            [{"date": "2024-01-01", "revenue": 100}],
            computed_numbers={"averages": {"revenue": 100.0}},
        )
        assert "averages" in prompt
        assert "never re-compute" in prompt.lower()

    def test_own_data_scope_shows_no_news(self):
        prompt = build_prompt("q", [{"revenue": 1}], source_scope="own_data")
        assert "no live web context" in prompt.lower() or "asked for their own data" in prompt.lower()


def _sequenced_fake(*contents):
    """Fake generate_response serving one reply per call, in order. An
    Exception entry raises instead (to simulate a failing judge call)."""
    import json

    calls = {"n": 0}

    async def fake(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
        content = contents[min(calls["n"], len(contents) - 1)]
        calls["n"] += 1
        if isinstance(content, Exception):
            raise content
        if isinstance(content, str):
            return {"content": content, "source": "groq", "usage": None}
        return {"content": json.dumps(content), "source": "groq", "usage": None}

    return fake


def _decision_json(**overrides):
    default = {
        "decision": "answer",
        "missing": "",
        "chart_from_prior": False,
        "visual_plan": [],
        "suggested_options": [],
    }
    default.update(overrides)
    return default


ROWS = [
    {"created_at": "2024-01-01", "revenue": 100, "region": "east"},
    {"created_at": "2024-01-02", "revenue": 250, "region": "west"},
    {"created_at": "2024-01-03", "revenue": 175, "region": "east"},
]

COMPUTED = {
    "row_count": 3,
    "averages": {"revenue": 175.0},
    "totals": {"revenue": 525.0},
}


class TestDecisionLoop:
    """The decision-driven loop: judge verdict -> narration -> guarantee,
    with the anti-repeat backstop. All generic, no per-question hardcoding."""

    def test_judge_clarify_routes_to_clarification(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(
                    decision="clarify",
                    missing="metric choice",
                    suggested_options=["revenue", "orders"],
                ),
                _pipeline_json(
                    answer="",
                    insights=[],
                    summary="",
                    root_causes=[],
                    recommendations=[],
                    confidence=0.0,
                    clarification={
                        "question": "Which metric should I use?",
                        "options": ["revenue", "orders"],
                    },
                ),
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="how are we doing?", db_data=ROWS)
        )
        assert output.clarification is not None
        assert output.clarification.question == "Which metric should I use?"
        assert output.clarification.options == ["revenue", "orders"]

    def test_judge_failure_fails_open_to_answer(self, monkeypatch):
        async def boom(prompt, system_prompt, temperature=0.0, max_tokens=400):
            raise RuntimeError("judge transport down")

        monkeypatch.setattr(pipeline_mod, "generate_response", boom)

        decision = asyncio.run(
            judge_sufficiency(
                user_query="q",
                source_scope="own_data",
                evidence={"row_count": 1},
            )
        )
        assert isinstance(decision, Decision)
        assert decision.decision == "answer"

    def test_empty_visuals_get_synthesized_from_real_rows(self, monkeypatch):
        # Narration returns a naked answer; the guarantee must chart/table it
        # from the actual rows - values traceable, nothing invented.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(
                    visual_plan=[{"kind": "graph", "spec": "revenue over time"}]
                ),
                _pipeline_json(visuals=[], confidence=0.7),
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="how is revenue trending?",
                db_data=ROWS,
                computed_numbers=COMPUTED,
            )
        )
        assert output.clarification is None
        kinds = [visual.visual_type for visual in output.visuals]
        assert "graph" in kinds and "table" in kinds
        graph = next(v for v in output.visuals if v.visual_type == "graph")
        assert graph.props["chart_type"] == "line"
        assert graph.props["labels"] == ["2024-01-01", "2024-01-02", "2024-01-03"]
        assert graph.props["datasets"][0]["values"] == [100, 250, 175]
        table = next(v for v in output.visuals if v.visual_type == "table")
        assert table.props["columns"] == ["created_at", "revenue", "region"]

    def test_category_rows_synthesize_bar_chart(self, monkeypatch):
        rows = [
            {"region": "east", "revenue": 100},
            {"region": "west", "revenue": 250},
        ]
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.6)
            ),
        )

        output = asyncio.run(run_pipeline(user_query="sales by region", db_data=rows))
        graph = next(v for v in output.visuals if v.visual_type == "graph")
        assert graph.props["chart_type"] == "bar"
        assert graph.props["labels"] == ["east", "west"]
        assert graph.props["datasets"][0]["values"] == [100, 250]

    def test_repeat_clarification_forces_best_effort_answer(self, monkeypatch):
        prior = "What specific data would you like to see visualized in a chart?"
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                _pipeline_json(
                    answer="",
                    confidence=0.0,
                    clarification={"question": prior, "options": []},
                ),
                _pipeline_json(
                    answer="Best-effort answer with assumptions stated.",
                    visuals=[],
                    confidence=0.5,
                ),
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="bar chart",
                db_data=[],
                prior_clarification=prior,
            )
        )
        # The loop is broken: an answer, never the same question twice.
        assert output.clarification is None
        assert "Best-effort" in output.answer

    def test_chart_followup_resolves_from_prior_rows(self, monkeypatch):
        prior_data = {
            "columns": ["created_at", "revenue", "region"],
            "row_count": 3,
            "rows": ROWS,
            "from_query": "how is revenue?",
        }
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(decision="answer", chart_from_prior=True),
                _pipeline_json(answer="Here is the chart.", visuals=[], confidence=0.7),
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="show in chart form",
                db_data=[],
                prior_data=prior_data,
            )
        )
        assert output.clarification is None
        kinds = [visual.visual_type for visual in output.visuals]
        assert "graph" in kinds

    def test_market_series_synthesize_generic_graph(self, monkeypatch):
        market = [
            {
                "entity": "Acme",
                "labels": ["Jan 01", "Jan 02", "Jan 03"],
                "values": [10.0, 11.0, 12.0],
            },
            {
                "entity": "Globex",
                "labels": ["Jan 01", "Jan 02", "Jan 03"],
                "values": [20.0, 19.0, 21.0],
            },
        ]
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="compare performance",
                db_data=[],
                source_scope="live_web",
                market_data=market,
            )
        )
        assert len(output.visuals) == 1
        graph = output.visuals[0]
        assert graph.visual_type == "graph"
        assert graph.props["chart_type"] == "line"
        assert [dataset["name"] for dataset in graph.props["datasets"]] == [
            "Acme",
            "Globex",
        ]
        # Generic title from the entities - never a hardcoded stock story.
        assert "Acme" in graph.title and "Globex" in graph.title


class TestRobustnessLoop:
    """Live-hardening: empty-completion retries, requested shapes, citations,
    the thinking trace, and the sources-table guarantee."""

    def test_judge_empty_then_valid_recovers(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                "",
                _decision_json(
                    decision="clarify",
                    missing="metric choice",
                    suggested_options=["revenue"],
                ),
                _pipeline_json(
                    answer="",
                    insights=[],
                    summary="",
                    root_causes=[],
                    recommendations=[],
                    confidence=0.0,
                    clarification={
                        "question": "Which metric?",
                        "options": ["revenue"],
                    },
                ),
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="how are we doing?", db_data=ROWS)
        )
        assert output.clarification is not None
        assert output.clarification.question == "Which metric?"

    def test_narration_empty_retries_instead_of_fallback(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                "",
                _pipeline_json(
                    answer="Recovered on retry.",
                    visuals=[],
                    insights=[],
                    summary="",
                    root_causes=[],
                    recommendations=[],
                    confidence=0.6,
                ),
            ),
        )

        output = asyncio.run(run_pipeline(user_query="q", db_data=[]))
        assert output.answer == "Recovered on retry."
        assert output.clarification is None

    def test_requested_bar_shape_overrides_line_default(self, monkeypatch):
        # Date series default to line; "as a bar chart" must win.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="show revenue as a bar chart", db_data=ROWS)
        )
        graph = next(v for v in output.visuals if v.visual_type == "graph")
        assert graph.props["chart_type"] == "bar"
        assert graph.props["labels"] == ["2024-01-01", "2024-01-02", "2024-01-03"]

    def test_requested_table_shape_leads(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="give it to me in a table", db_data=ROWS)
        )
        assert output.visuals[0].visual_type == "table"

    def test_detect_preferred_visual_shapes(self):
        assert detect_preferred_visual("show as a bar chart") == "bar"
        assert detect_preferred_visual("bar graph of sales by region") == "bar"
        assert detect_preferred_visual("plot a line chart") == "line"
        assert detect_preferred_visual("pie chart please") == "pie"
        assert detect_preferred_visual("in a table") == "table"
        assert detect_preferred_visual("how is revenue?") is None

    def test_citations_keep_valid_drop_phantom(self):
        answer = "Raised $50M in 2024 [1] and hired a lot [9]."
        assert sanitize_citations(answer, 2) == "Raised $50M in 2024 [1] and hired a lot ."
        assert sanitize_citations("No markers here.", 2) == "No markers here."
        assert sanitize_citations("Claim [1].", 0) == "Claim ."

    def test_narration_citations_sanitized_live(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                _pipeline_json(
                    answer="Acme raised $50M [1] and Globex raised $70M [9].",
                    visuals=[],
                    confidence=0.7,
                ),
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="startup funding news",
                db_data=[],
                source_scope="live_web",
                news_context=["Acme funding snippet", "Globex snippet"],
            )
        )
        assert "[1]" in output.answer
        assert "[9]" not in output.answer

    def test_thinking_trace_present_on_answers(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="how is revenue?", db_data=ROWS)
        )
        assert output.thinking
        assert any("Judged" in step for step in output.thinking)
        assert any("Visuals out" in step for step in output.thinking)

    def test_no_sources_table_visual_for_web_answer(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )
        sources = [
            {"title": "Acme raises", "url": "https://a.example", "provider": "X"},
            {"title": "Globex launches", "url": "https://b.example", "provider": "Y"},
        ]

        output = asyncio.run(
            run_pipeline(
                user_query="startup news",
                db_data=[],
                source_scope="live_web",
                news_context=["snippet one", "snippet two"],
                web_sources=sources,
            )
        )
        tables = [v for v in output.visuals if v.visual_type == "table"]
        # No "Sources cited" table visual: sources surface once, via the
        # expandable sources section (web_sources), never as a duplicate card.
        assert all(table.title != "Sources cited" for table in tables)

    def test_model_drafted_sources_table_is_stripped(self, monkeypatch):
        # The model may still draft a sources table from old habits: the
        # pipeline must strip it — sources render once, expandable below.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                _pipeline_json(
                    visuals=[
                        {
                            "visual_type": "table",
                            "title": "Sources cited",
                            "props": {
                                "columns": ["Source"],
                                "values": [["Acme raises"], ["Globex launches"]],
                            },
                        }
                    ],
                    confidence=0.7,
                ),
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="startup news",
                db_data=[],
                source_scope="live_web",
                news_context=["snippet one", "snippet two"],
                web_sources=[
                    {"title": "Acme raises", "url": "https://a.example", "provider": "X"},
                    {"title": "Globex launches", "url": "https://b.example", "provider": "Y"},
                ],
            )
        )
        assert all(
            not (
                v.visual_type == "table"
                and str(v.title or "").strip().lower() == "sources cited"
            )
            for v in output.visuals
        )

    def test_empty_options_backfilled_from_judge(self, monkeypatch):
        # Both affordances, always: the narrator left options empty, so the
        # judge's evidence-grounded suggestions fill the pills.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(
                    decision="clarify",
                    missing="metric choice",
                    suggested_options=["total users", "active users"],
                ),
                _pipeline_json(
                    answer="",
                    insights=[],
                    summary="",
                    root_causes=[],
                    recommendations=[],
                    confidence=0.0,
                    clarification={
                        "question": "Which user metric?",
                        "options": [],
                    },
                ),
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="compare agents by users", db_data=[])
        )
        assert output.clarification is not None
        assert output.clarification.options == ["total users", "active users"]

    def test_empty_options_stays_type_only_when_judge_has_none(self, monkeypatch):
        # Genuinely open-ended: no suggestion anywhere keeps [] so the UI
        # renders the free-text box alone.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(decision="clarify", missing="free-form detail"),
                _pipeline_json(
                    answer="",
                    insights=[],
                    summary="",
                    root_causes=[],
                    recommendations=[],
                    confidence=0.0,
                    clarification={
                        "question": "Describe what you need?",
                        "options": [],
                    },
                ),
            ),
        )

        output = asyncio.run(run_pipeline(user_query="help me", db_data=[]))
        assert output.clarification is not None
        assert output.clarification.options == []


class TestFollowups:
    def test_followups_capped_cleaned(self):
        from app.services.llm.langchain_pipeline import normalize_pipeline_payload

        payload = normalize_pipeline_payload(
            {"followups": ["  drill down? ", "", 42, "compare regions?"]}
        )
        assert payload["followups"] == ["drill down?", "42", "compare regions?"][:3]

    def test_followups_non_list_becomes_empty(self):
        from app.services.llm.langchain_pipeline import normalize_pipeline_payload

        assert normalize_pipeline_payload({"followups": None})["followups"] == []
        assert normalize_pipeline_payload({})["followups"] == []

    def test_run_pipeline_carries_model_followups(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                _pipeline_json(
                    visuals=[],
                    confidence=0.7,
                    followups=["Break it down by region?", "Compare to last month?"],
                ),
            ),
        )

        output = asyncio.run(run_pipeline(user_query="how is revenue?", db_data=ROWS))
        assert output.followups == [
            "Break it down by region?",
            "Compare to last month?",
        ]

    def test_prose_rescue_answers_from_evidence(self, monkeypatch):
        # Structured narration fails but rows exist: plain-text rescue over
        # the real evidence instead of a dead-end fallback.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                "not json at all",
                "Revenue held steady across the three days.",
            ),
        )

        output = asyncio.run(
            run_pipeline(user_query="how is revenue?", db_data=ROWS)
        )
        assert output.answer == "Revenue held steady across the three days."
        assert output.confidence == 0.35
        assert output.clarification is None
        assert any("rescue" in step for step in output.thinking)

    def test_prose_rescue_refuses_json_blob(self, monkeypatch):
        # A rescue reply that is itself JSON must not be presented as prose.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(),
                "not json at all",
                '{"answer": "sneaky"}',
            ),
        )

        output = asyncio.run(run_pipeline(user_query="q", db_data=ROWS))
        assert output.confidence == 0.0
        assert output.answer != '{"answer": "sneaky"}'

    def test_prose_rescue_none_without_evidence(self, monkeypatch):
        from app.services.llm.langchain_pipeline import _narrate_prose_rescue

        async def scenario():
            return await _narrate_prose_rescue("q", [], [], [])

        assert asyncio.run(scenario()) is None

class TestEvidenceConfidence:
    def _answer_run(self, monkeypatch, narration, **kwargs):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(_decision_json(), narration),
        )
        return asyncio.run(run_pipeline(user_query="q", **kwargs))

    def test_thin_evidence_caps_high_confidence(self, monkeypatch):
        output = self._answer_run(
            monkeypatch,
            _pipeline_json(answer="One fact.", visuals=[], confidence=0.9),
            db_data=[],
            source_scope="live_web",
            news_context=["only snippet"],
        )
        assert output.confidence == 0.65

    def test_rich_evidence_keeps_confidence(self, monkeypatch):
        output = self._answer_run(
            monkeypatch,
            _pipeline_json(answer="Solid.", visuals=[], confidence=0.85),
            db_data=ROWS,
            computed_numbers=COMPUTED,
        )
        assert output.confidence == 0.85

    def test_no_evidence_caps_at_floor(self, monkeypatch):
        output = self._answer_run(
            monkeypatch,
            _pipeline_json(answer="Guessy.", visuals=[], confidence=0.8),
            db_data=[],
        )
        assert output.confidence == 0.35

    def test_stages_emitted_in_order(self, monkeypatch):
        stages: list[str] = []

        async def on_stage(stage: str) -> None:
            stages.append(stage)

        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )
        asyncio.run(
            run_pipeline(user_query="how is revenue?", db_data=ROWS, on_stage=on_stage)
        )
        assert stages == ["judging", "narrating", "visuals"]

    def test_failing_stage_callback_never_breaks_run(self, monkeypatch):
        async def boom(stage: str) -> None:
            raise RuntimeError("listener down")

        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )
        output = asyncio.run(
            run_pipeline(user_query="how is revenue?", db_data=ROWS, on_stage=boom)
        )
        assert output.answer


class TestCitedFigures:
    SNIPPETS = [
        "HeadshotPro earned $300k per month while solo.",
        "Headlime was sold for $1M just eight months after launch.",
        "Explore 30 practical ideas over 8 months of work in 2024.",
    ]

    def test_extracts_money_only_not_bare_numbers_or_years(self):
        from app.services.llm.langchain_pipeline import _figures_from_snippets

        figures = _figures_from_snippets(self.SNIPPETS)
        texts = [figure["text"] for figure in figures]
        assert "$300k" in texts
        assert "$1M" in texts
        # "30 ideas", "8 months", "2024" carry no unit and must not qualify.
        assert not any("30" in text and "$" not in text for text in texts)
        assert not any("2024" in text for text in texts)
        assert all(figure["unit"] == "money" for figure in figures)

    def test_extracts_percents(self):
        from app.services.llm.langchain_pipeline import _figures_from_snippets

        figures = _figures_from_snippets(["Growth hit 68% in Q1, up from 40%."])
        assert [(f["text"], f["value"]) for f in figures] == [
            ("68%", 68.0),
            ("40%", 40.0),
        ]

    def test_bar_normalizes_kilos_and_millions(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="ai revenue examples",
                db_data=[],
                source_scope="live_web",
                news_context=self.SNIPPETS,
                web_sources=[],
            )
        )
        kinds = [visual.visual_type for visual in output.visuals]
        assert "graph" in kinds
        graph = next(v for v in output.visuals if v.visual_type == "graph")
        assert graph.props["chart_type"] == "bar"
        assert graph.props["datasets"][0]["values"] == [300000.0, 1000000.0]
        tables = [v for v in output.visuals if v.visual_type == "table"]
        assert tables[0].title == "Figures cited"

    def test_no_figures_no_figures_visuals(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.6)
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="follower tools?",
                db_data=[],
                source_scope="live_web",
                news_context=["Free follower counter tools exist online."],
                web_sources=[
                    {"title": "Counter", "url": "https://c.example", "provider": "X"}
                ],
            )
        )
        # No plottable figures and no duplicate sources table: the answer
        # carries no visuals; sources surface via the expandable section.
        assert output.visuals == []

    def test_count_figures_produce_bar_and_table(self, monkeypatch):
        # Ranking-style answers whose numbers are counts (views) must still
        # chart: numbers present in evidence become visuals, never prose-only.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.7)
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="best youtube channels by views",
                db_data=[],
                source_scope="live_web",
                news_context=[
                    "Sourav Joshi Vlogs crossed 16 billion views in 2024",
                    "Techno Gamerz crossed 12 billion views in 2024",
                ],
                web_sources=[],
            )
        )
        kinds = [visual.visual_type for visual in output.visuals]
        assert "graph" in kinds
        graph = next(v for v in output.visuals if v.visual_type == "graph")
        assert graph.props["chart_type"] == "bar"
        assert graph.props["datasets"][0]["values"] == [16e9, 12e9]
        tables = [v for v in output.visuals if v.visual_type == "table"]
        assert tables and tables[0].title == "Figures cited"
    def test_headphone_budget_query_charts_attributed_in_budget(self, monkeypatch):
        # End-to-end rebuild check: product names as labels (never "Buy" /
        # "This"), over-budget prices out of the bar, full table kept.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.9)
            ),
        )
        snippets = [
            "Headphones Under 2000 in India (2025) 1. OneOdio Studio Pro 10 "
            "OneOdio Pro 10 Wired Over-Ear Headphones Price: \u20b91,999 "
            "Buy on Amazon",
            "Cosmic Byte Equinox Europa 7.1 (Black) Price: \u20b92,399 "
            "Buy on Amazon best gaming",
            "Ant Esports H707 HD RGB Wired Gaming Headset Price: \u20b91,499 "
            "Buy on Amazon",
        ]

        output = asyncio.run(
            run_pipeline(
                user_query="which headphones are best under 2000 rs india",
                db_data=[],
                source_scope="live_web",
                news_context=snippets,
                web_sources=[
                    {"title": "s", "url": "https://s.example", "provider": "X"}
                ],
            )
        )
        graphs = [v for v in output.visuals if v.visual_type == "graph"]
        assert graphs
        bar = next(v for v in graphs if v.props["chart_type"] == "bar")
        assert bar.props["datasets"][0]["values"] == [1999.0, 1499.0]
        labels = " | ".join(bar.props["labels"])
        assert "OneOdio" in labels and "Ant Esports" in labels
        assert "Buy" not in labels and "This" not in labels
        tables = [v for v in output.visuals if v.visual_type == "table"]
        assert tables and tables[0].title == "Figures cited"
        assert len(tables[0].props["values"]) == 3

    def test_books_query_yields_recommended_table(self, monkeypatch):
        # Recommendation answers surface quoted titles as a Recommended
        # table with citing sources — never invented items.
        monkeypatch.setattr(
            pipeline_mod,
            "generate_response",
            _sequenced_fake(
                _decision_json(), _pipeline_json(visuals=[], confidence=0.9)
            ),
        )

        output = asyncio.run(
            run_pipeline(
                user_query="what are best books to read for ai engineer role",
                db_data=[],
                source_scope="live_web",
                news_context=[
                    'Essential books for AI engineers include "The Hundred-Page Machine Learning Book" and more',
                    '"AI Engineering by Chip Huyen" This is the first book you should read on AI Eng',
                ],
                web_sources=[
                    {"title": "s1", "url": "https://s1.example", "provider": "X"},
                    {"title": "s2", "url": "https://s2.example", "provider": "Y"},
                ],
            )
        )
        tables = {
            v.title: v for v in output.visuals if v.visual_type == "table"
        }
        assert "Recommended" in tables
        rows = tables["Recommended"].props["values"]
        assert rows[0][0] == "The Hundred-Page Machine Learning Book"
        assert "[1]" in rows[0][1]
        assert rows[1][0] == "AI Engineering by Chip Huyen"
        assert "[2]" in rows[1][1]


class TestMaxSynthesizedVisuals:
    """Phase 2 (specs/06 FR9 hardening): ensure_visuals() honors the single
    tunable ceiling MAX_SYNTHESIZED_VISUALS instead of mixed literal caps."""

    QUERY = "headphones outlook, recommendations and news timeline"
    SNIPPETS = [
        "OneOdio Pro 10 price is $1999 with strong growth outlook, great gains",
        "Ant Esports price is $1499 with strong growth outlook, great gains",
        'Top books: "The Great AI Bet" and "Chip Wars Story" are must reads for outlook growth',
        'More: "Deep Learning Guide" and outlook remains strong with growth gains',
        "Update: headphones market shows growth and strong gains, outlook positive strong rise",
        "Another update: audio gear shows growth and gains, outlook positive strong",
    ]
    SOURCES = [
        {"title": "s1", "url": "https://a.example", "provider": "X", "published_date": "2026-09-01"},
        {"title": "s2", "url": "https://b.example", "provider": "X", "published_date": "2026-09-02"},
        {"title": "s3", "url": "https://c.example", "provider": "X", "published_date": "2026-09-03"},
        {"title": "s4", "url": "https://d.example", "provider": "X", "published_date": "2026-09-04"},
        {"title": "s5", "url": "https://e.example", "provider": "X", "published_date": "2026-09-05"},
        {"title": "s6", "url": "https://f.example", "provider": "X", "published_date": "2026-09-06"},
    ]
    FUNDAMENTALS = [
        {"entity": "OneOdio", "symbol": "ODD", "market_cap": 1e9, "currency": "USD"},
        {"entity": "Ant Esports", "symbol": "AES", "market_cap": 5e8, "currency": "USD"},
    ]

    def _run_ensure(self):
        from app.services.llm.langchain_pipeline import ensure_visuals

        output = PipelineOutput(
            answer="ans", visuals=[], insights=[], summary="",
            root_causes=[], recommendations=[], news_context=[],
            anomalies=[], confidence=0.8,
        )
        return ensure_visuals(
            output, rows=[], computed_numbers={}, market_data=[],
            web_sources=list(self.SOURCES), news_context=list(self.SNIPPETS),
            preferred_visual=None, query=self.QUERY,
            fundamentals=list(self.FUNDAMENTALS), macro_data=[], price_history=[],
            financial_history=[],
        )

    def test_publication_dates_alone_do_not_make_a_timeline(self):
        self.QUERY = "headphones outlook"
        assert all(v.title != "Timeline" for v in self._run_ensure().visuals)

    def test_web_only_fixture_reaches_seven_not_capped_at_six(self):
        from app.config import get_settings

        assert get_settings().MAX_SYNTHESIZED_VISUALS == 7
        output = self._run_ensure()
        assert len(output.visuals) == 7

    def test_ceiling_is_load_bearing_via_monkeypatch(self, monkeypatch):
        monkeypatch.setattr(
            pipeline_mod.get_settings(), "MAX_SYNTHESIZED_VISUALS", 2
        )
        output = self._run_ensure()
        assert len(output.visuals) == 2


class TestPricingComparisonVisuals:
    """Production repro: a model-pricing comparison shipped zero visuals and
    the narrator drew an ASCII chart in prose. Snippet money figures must
    become real component visuals (comparison/bar/table), never prose art."""

    QUERY = (
        "compare cost of top models input and output prize both - Compare input "
        "cost vs output price for top AI language models. show graphs"
    )
    SNIPPETS = [
        "Claude Fable 5 costs $10 input and $50 output per million tokens according to pricing page",
        "GPT-5.6Sol costs $5 input and $30 output per million tokens pricing details",
        "Claude Opus 4.6 costs $5 input and $25 output per million tokens latest pricing",
        "Grok 3 costs $2 input and $6 output per million tokens official pricing",
        "GPT-4.1 Nano costs $0.10 input and $0.40 output per million tokens budget tier",
        "Across providers output pricing is 3-8 times higher than input analysis 2026",
    ]
    SOURCES = [
        {"title": "s1", "url": "https://a.example", "provider": "X", "published_date": "2026-09-01"},
        {"title": "s2", "url": "https://b.example", "provider": "X", "published_date": "2026-09-02"},
        {"title": "s3", "url": "https://c.example", "provider": "X", "published_date": "2026-09-03"},
        {"title": "s4", "url": "https://d.example", "provider": "X", "published_date": "2026-09-04"},
        {"title": "s5", "url": "https://e.example", "provider": "X", "published_date": "2026-09-05"},
        {"title": "s6", "url": "https://f.example", "provider": "X", "published_date": "2026-09-06"},
    ]

    def _run_ensure(self, query=None, snippets=None):
        from app.services.llm.langchain_pipeline import ensure_visuals

        output = PipelineOutput(
            answer="ans", visuals=[], insights=[], summary="",
            root_causes=[], recommendations=[], news_context=[],
            anomalies=[], confidence=0.35,
        )
        return ensure_visuals(
            output, rows=[], computed_numbers={}, market_data=[],
            web_sources=list(self.SOURCES),
            news_context=list(snippets if snippets is not None else self.SNIPPETS),
            preferred_visual=None, query=query or self.QUERY,
            fundamentals=[], macro_data=[], price_history=[],
            financial_history=[],
        )

    def test_pricing_figures_become_component_visuals(self):
        output = self._run_ensure()
        kinds = [v.visual_type for v in output.visuals]
        assert len(output.visuals) >= 4
        assert "comparison" in kinds
        assert "graph" in kinds
        titles = [v.title for v in output.visuals]
        assert "Figures cited" in titles
        assert "Products compared" in titles

    def test_gate_without_history_never_fabricates_visuals(self):
        # Trust boundary pin: gate applies (two real entities) but zero
        # evidence exists anywhere -- the guarantee must stay naked and
        # honest, never invent a comparison from nothing (the fall-through
        # still ends at the shared provenance filter).
        output = self._run_ensure(
            query="Compare Tesla and Toyota on price",
            snippets=[
                "Tesla Model 3 price is $35000 according to listing",
                "Toyota Corolla price is $22000 according to listing",
            ],
        )
        kinds = [v.visual_type for v in output.visuals]
        assert "graph" not in kinds
        assert "comparison" not in kinds


class TestNarrationStreaming:
    """Token streaming: answer prose flows chunk by chunk while the final
    parse + validate contract stays identical (same output as non-streamed)."""

    def test_extract_answer_prefix_grows_with_chunks(self):
        from app.services.llm.langchain_pipeline import _extract_answer_prefix

        assert _extract_answer_prefix('{"ans') == ""
        assert _extract_answer_prefix('{"answer": "Rev') == "Rev"
        assert _extract_answer_prefix('{"answer": "Revenue grew 5%.", "conf') == (
            "Revenue grew 5%."
        )

    def test_extract_answer_prefix_handles_escapes(self):
        from app.services.llm.langchain_pipeline import _extract_answer_prefix

        assert _extract_answer_prefix('{"answer": "A \\"quoted\\" word') == (
            'A "quoted" word'
        )
        assert _extract_answer_prefix('{"answer": "line one\\nline two') == (
            "line one\nline two"
        )
        # Incomplete trailing escape: stop before it, keep what's decoded.
        assert _extract_answer_prefix('{"answer": "abc' + "\\") == "abc"
        assert _extract_answer_prefix('{"answer": "abc' + "\\u00") == "abc"
        assert _extract_answer_prefix('{"answer": "caf' + "\\u00e9 latt") == (
            "café latt"
        )

    def test_narrate_streams_tokens_then_returns_validated_output(self, monkeypatch):
        import json

        import app.services.llm.pipeline.run as run_mod

        payload = _pipeline_json(answer="Revenue grew 5%.", confidence=0.7)
        full = json.dumps(payload)
        chunks = [full[:15], full[15:40], full[40:]]

        async def fake_stream(**kwargs):
            for chunk in chunks:
                yield chunk

        tokens: list[str] = []

        async def on_token(text: str) -> None:
            tokens.append(text)

        async def boom(**kwargs):
            raise AssertionError("streamed narration must not call generate_response")

        monkeypatch.setattr(run_mod, "call_llm_stream", fake_stream)
        monkeypatch.setattr(pipeline_mod, "generate_response", boom)

        async def scenario():
            return await run_mod._narrate(
                user_query="q",
                db_data=ROWS,
                computed_numbers=COMPUTED,
                news_context=[],
                source_scope="own_data",
                company_name=None,
                decision=Decision(decision="answer"),
                prior_clarification=None,
                prior_data=None,
                market_data=[],
                forbid_clarify=False,
                on_token=on_token,
            )

        output = asyncio.run(scenario())
        assert "".join(tokens) == "Revenue grew 5%."
        assert output.answer == "Revenue grew 5%."
        assert len(tokens) >= 2

    def test_narrate_stream_failure_falls_back_to_non_streamed(self, monkeypatch):
        import app.services.llm.pipeline.run as run_mod

        async def failing_stream(**kwargs):
            raise RuntimeError("stream down")
            yield  # pragma: no cover — makes this an async generator

        monkeypatch.setattr(run_mod, "call_llm_stream", failing_stream)

        async def fake_generate(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            import json

            return {
                "content": json.dumps(_pipeline_json(answer="Fell back.")),
                "source": "groq",
                "usage": None,
            }

        monkeypatch.setattr(pipeline_mod, "generate_response", fake_generate)

        # on_token must be awaitable-callable; use a recording no-op.
        seen: list[str] = []

        async def on_token(text: str) -> None:
            seen.append(text)

        async def scenario2():
            return await run_mod._narrate(
                user_query="q",
                db_data=ROWS,
                computed_numbers=COMPUTED,
                news_context=[],
                source_scope="own_data",
                company_name=None,
                decision=Decision(decision="answer"),
                prior_clarification=None,
                prior_data=None,
                market_data=[],
                forbid_clarify=False,
                on_token=on_token,
            )

        output = asyncio.run(scenario2())
        assert output.answer == "Fell back."
        assert seen == []


class TestValidationRepair:
    """Phase 2 (reliability hardening): one targeted repair retry for narration
    payloads that fail Pydantic validation, before the existing fallback."""

    def test_invalid_then_valid_repairs_to_corrected_output(self, monkeypatch):
        import json

        prompts: list[str] = []
        calls = {"n": 0}
        invalid = _pipeline_json(confidence=1.4)
        valid = _pipeline_json(answer="Repaired answer.", confidence=0.7)

        async def fake(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            prompts.append(prompt)
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "content": json.dumps(_decision_json()),
                    "source": "groq",
                    "usage": None,
                }
            if calls["n"] == 2:
                return {"content": json.dumps(invalid), "source": "groq", "usage": None}
            return {"content": json.dumps(valid), "source": "groq", "usage": None}

        monkeypatch.setattr(pipeline_mod, "generate_response", fake)

        output = asyncio.run(run_pipeline(user_query="q", db_data=ROWS))
        assert output.answer == "Repaired answer."
        assert output.confidence == 0.7
        # The repair prompt carries the specific validation error, not a
        # generic "try again".
        assert len(prompts) == 3
        assert "failed validation" in prompts[2]
        assert "confidence" in prompts[2].lower()

    def test_repair_failure_falls_through_to_existing_fallback(self, monkeypatch):
        import json

        async def fake(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            if "plain sentences" in system_prompt:
                return {"content": "   ", "source": "groq", "usage": None}
            return {
                "content": json.dumps(_pipeline_json(confidence=9.9)),
                "source": "groq",
                "usage": None,
            }

        monkeypatch.setattr(pipeline_mod, "generate_response", fake)

        output = asyncio.run(run_pipeline(user_query="q", db_data=[{}]))
        assert output.confidence == 0.0
        assert output.visuals == []

    def test_happy_path_call_count_unchanged(self, monkeypatch):
        # The repair is failure-path only: a successful narration costs exactly
        # one judge call + one narration call, never a hidden extra call.
        import json

        calls = {"n": 0}

        async def fake(prompt, system_prompt, temperature=0.2, max_tokens=512, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "content": json.dumps(_decision_json()),
                    "source": "groq",
                    "usage": None,
                }
            return {
                "content": json.dumps(_pipeline_json()),
                "source": "groq",
                "usage": None,
            }

        monkeypatch.setattr(pipeline_mod, "generate_response", fake)

        output = asyncio.run(run_pipeline(user_query="q", db_data=[{"revenue": 1}]))
        assert output.answer
        assert calls["n"] == 2
