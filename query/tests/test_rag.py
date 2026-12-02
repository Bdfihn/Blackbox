from datetime import date
from unittest.mock import MagicMock

import rag

_CHUNK = {
    "text": "[2026-07-01 09:00] PC activity for 5 minutes. Top apps: chrome(4.2m).",
    "window_start": "2026-07-01T09:00:00-04:00",
    "apps": ["chrome"],
    "source": "activitywatch",
}


def _search_returning(chunks):
    return lambda question, **kwargs: chunks


def test_answer_sends_instructions_as_system_message(monkeypatch):
    mock_ollama = MagicMock()
    mock_ollama.chat.return_value = {"message": {"content": "You browsed."}}
    monkeypatch.setattr(rag, "ollama_client", mock_ollama)
    monkeypatch.setattr(rag, "search", _search_returning([_CHUNK]))

    rag.answer("What did I do?")

    messages = mock_ollama.chat.call_args[1]["messages"]
    assert messages[0]["role"] == "system"
    assert "ONLY the context" in messages[0]["content"]
    assert messages[1]["role"] == "user"
    assert "What did I do?" in messages[1]["content"]
    assert "PC activity" in messages[1]["content"]
    assert "ONLY the context" not in messages[1]["content"]


def test_answer_sets_num_ctx_to_avoid_truncation(monkeypatch):
    mock_ollama = MagicMock()
    mock_ollama.chat.return_value = {"message": {"content": "You browsed."}}
    monkeypatch.setattr(rag, "ollama_client", mock_ollama)
    monkeypatch.setattr(rag, "search", _search_returning([_CHUNK]))

    rag.answer("What did I do?")

    assert mock_ollama.chat.call_args[1]["options"] == {"num_ctx": 32768}


def test_answer_returns_fallback_when_no_chunks(monkeypatch):
    mock_ollama = MagicMock()
    monkeypatch.setattr(rag, "ollama_client", mock_ollama)
    monkeypatch.setattr(rag, "search", _search_returning([]))

    result = rag.answer("What did I do?")

    assert result["sources"] == []
    assert result["retrieved_chunks"] == []
    mock_ollama.chat.assert_not_called()


def test_answer_reports_sources_of_retrieved_chunks(monkeypatch):
    mock_ollama = MagicMock()
    mock_ollama.chat.return_value = {"message": {"content": "You browsed."}}
    monkeypatch.setattr(rag, "ollama_client", mock_ollama)
    monkeypatch.setattr(rag, "search", _search_returning([_CHUNK]))

    result = rag.answer("What did I do?")

    assert result["answer"] == "You browsed."
    assert result["sources"] == ["activitywatch"]
    assert result["retrieved_chunks"] == [_CHUNK]


def test_resolve_date_range_relative_and_named_dates():
    today = date(2026, 12, 2)  # Wednesday
    assert rag.resolve_date_range("what did I do yesterday?", today=today) == ("2026-12-01", "2026-12-01")
    assert rag.resolve_date_range("what did I do today?", today=today) == ("2026-12-02", "2026-12-02")
    assert rag.resolve_date_range("what did I work on last Tuesday?", today=today) == ("2026-12-01", "2026-12-01")
    assert rag.resolve_date_range("summarize last week", today=today) == ("2026-11-23", "2026-11-29")
    assert rag.resolve_date_range("steps in the last 7 days", today=today) == ("2026-11-25", "2026-12-02")
    assert rag.resolve_date_range("what happened on November 8?", today=today) == ("2026-11-08", "2026-11-08")
    assert rag.resolve_date_range("workouts in November", today=today) == ("2026-11-01", "2026-11-30")
    assert rag.resolve_date_range("when did I last debug Qdrant?", today=today) == (None, None)
    assert rag.resolve_date_range("what may happen next?", today=today) == (None, None)


def _fake_point(payload):
    p = MagicMock()
    p.payload = payload
    return p


def test_search_uses_chronological_scroll_for_narrow_date_range(monkeypatch):
    mock_qdrant = MagicMock()
    p_late = _fake_point({"window_start": "2026-12-01T15:00:00", "text": "Afternoon", "source": "activitywatch"})
    p_early = _fake_point({"window_start": "2026-12-01T08:00:00", "text": "Morning", "source": "iphone_health"})
    mock_qdrant.scroll.return_value = ([p_late, p_early], None)
    mock_embed = MagicMock()

    monkeypatch.setattr(rag, "qdrant", mock_qdrant)
    monkeypatch.setattr(rag, "embed", mock_embed)
    monkeypatch.setattr(rag, "_local_today", lambda: date(2026, 12, 2))

    chunks = rag.search("What did I do yesterday?")

    mock_embed.assert_not_called()
    mock_qdrant.search.assert_not_called()
    assert [c["text"] for c in chunks] == ["Morning", "Afternoon"]


def test_search_narrows_large_aggregate_scroll_by_source_hint(monkeypatch):
    mock_qdrant = MagicMock()
    aw_pts = [
        _fake_point({"window_start": f"2026-11-{i%28+1:02d}T10:00:00", "text": "AW", "source": "activitywatch"})
        for i in range(130)
    ]
    sleep_pt = _fake_point({"window_start": "2026-11-24T05:00:00", "text": "Sleep: 7h", "source": "iphone_health"})
    mock_qdrant.scroll.return_value = (aw_pts + [sleep_pt], None)

    monkeypatch.setattr(rag, "qdrant", mock_qdrant)
    monkeypatch.setattr(rag, "_local_today", lambda: date(2026, 12, 2))

    chunks = rag.search("How much sleep did I get last week?")

    mock_qdrant.search.assert_not_called()
    assert chunks == [sleep_pt.payload]


def test_search_uses_semantic_vector_search_without_dates(monkeypatch):
    mock_qdrant = MagicMock()
    mock_qdrant.search.return_value = [_fake_point(_CHUNK)]
    mock_embed = MagicMock(return_value=[0.1, 0.2])

    monkeypatch.setattr(rag, "qdrant", mock_qdrant)
    monkeypatch.setattr(rag, "embed", mock_embed)

    chunks = rag.search("When did I debug Qdrant?")

    mock_embed.assert_called_once_with("When did I debug Qdrant?")
    mock_qdrant.search.assert_called_once()
    assert chunks == [_CHUNK]


def test_answer_includes_today_and_resolved_filter(monkeypatch):
    mock_ollama = MagicMock()
    mock_ollama.chat.return_value = {"message": {"content": "Worked on Blackbox."}}
    monkeypatch.setattr(rag, "ollama_client", mock_ollama)
    monkeypatch.setattr(rag, "search", _search_returning([_CHUNK]))
    monkeypatch.setattr(rag, "_local_today", lambda: date(2026, 12, 2))

    result = rag.answer("What did I do yesterday?")

    system_msg = mock_ollama.chat.call_args[1]["messages"][0]["content"]
    assert "2026-12-02" in system_msg
    assert "2026-12-01" in system_msg
    assert result["resolved_filter"] == {
        "date_from": "2026-12-01",
        "date_to": "2026-12-01",
        "mode": "chronological",
    }
