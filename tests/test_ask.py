from datetime import datetime, timedelta
import pytest

from blackbox.ask import (
    correlate_tool,
    infer_chart,
    run_sql_tool,
    search_text_tool,
    stream_ask,
    validate_readonly_sql,
)
from blackbox.db import replace_window
from blackbox.tz import UTC


def test_validate_readonly_sql_blocks_mutations():
    assert validate_readonly_sql("SELECT * FROM v_days;") == "SELECT * FROM v_days"
    assert validate_readonly_sql("WITH x AS (SELECT 1) SELECT * FROM x")
    for bad in [
        "DELETE FROM events",
        "SELECT 1; DROP TABLE events",
        "PRAGMA writable_schema=ON",
        "ATTACH DATABASE '/tmp/x' AS x",
    ]:
        with pytest.raises(ValueError):
            validate_readonly_sql(bad)


def test_run_sql_correlate_and_fts(db_conn, test_config):
    tz = test_config.tz
    for i in range(10):
        day = datetime(2026, 7, 1 + i, 15, 0, tzinfo=UTC)
        replace_window(
            db_conn,
            "activitywatch",
            day,
            day + timedelta(hours=1 + (i % 3)),
            [{"start": day, "end": day + timedelta(hours=1 + (i % 3)), "kind": "window", "identifier": "Code.exe", "metadata": {"title": "Blackbox refactor"}, "fts_text": "Code.exe Blackbox refactor"}],
            [(day, day + timedelta(hours=8))],
            tz,
            4,
        )
        replace_window(
            db_conn,
            "iphone_health",
            day,
            day + timedelta(hours=8),
            [{"start": day + timedelta(hours=6), "end": day + timedelta(hours=13), "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}}],
            [(day, day + timedelta(hours=24))],
            tz,
            4,
        )

    res = run_sql_tool(test_config.db_path, "SELECT logical_day, active_secs FROM v_days ORDER BY logical_day")
    assert res["ok"] is True
    assert res["row_count"] == 10
    assert res["chart"]["type"] == "bar"

    corr = correlate_tool(
        test_config.db_path,
        "SELECT logical_day, active_secs FROM v_days",
        "SELECT logical_day, sleep_secs FROM v_days",
        lag=0,
    )
    assert corr["ok"] is True
    assert corr["stats"]["n"] == 10
    assert corr["chart"]["type"] == "scatter"

    fts = search_text_tool(test_config.db_path, "Blackbox")
    assert fts["ok"] is True
    assert fts["row_count"] >= 1


def test_llm_sees_seconds_as_readable_durations():
    from blackbox.ask import _compact_tool_payload_for_llm

    payload = _compact_tool_payload_for_llm(
        "run_sql",
        {
            "ok": True,
            "columns": ["logical_day", "SUM(duration_secs)", "commits"],
            "rows": [["2026-12-14", 7779.0, 3], ["2026-11-25", 1928, 0], ["2026-12-18", 20, 1], ["2026-12-13", 0, 0]],
            "row_count": 4,
        },
    )
    assert '"SUM(duration_secs) (duration)"' in payload
    assert '["2026-12-14", "2h 10m", 3]' in payload
    assert '["2026-11-25", "32m", 0]' in payload
    assert '"under 1m"' in payload and '"0m"' in payload


def test_infer_chart_hbar():
    chart = infer_chart(["subject", "hours"], [["VS Code", 10.5], ["Elden Ring", 4.0]])
    assert chart == {"type": "hbar", "x": "hours", "y": "subject"}


class _FakeAskOllama:
    def __init__(self):
        self.round = 0

    def chat(self, model, messages, tools=None, stream=False, options=None):
        self.round += 1
        if self.round == 1:
            return iter([{
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "run_sql", "arguments": {"sql": "SELECT nonexistent FROM v_days"}}}],
                }
            }])
        if self.round == 2:
            assert "no such column" in messages[-1]["content"].lower()
            return iter([{
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "run_sql", "arguments": {"sql": "SELECT COUNT(*) AS cnt FROM v_days"}}}],
                }
            }])
        return iter([
            {"message": {"content": "There are "}},
            {"message": {"content": "0 days."}},
        ])


def test_stream_ask_retries_sql_error_and_streams_answer(db_conn, test_config):
    events = list(stream_ask(test_config, _FakeAskOllama(), "How many days?"))
    tool_results = [e for e in events if e["type"] == "tool_result"]
    assert len(tool_results) == 2
    assert tool_results[0]["result"]["ok"] is False
    assert tool_results[1]["result"]["ok"] is True
    tokens = "".join(e["text"] for e in events if e["type"] == "token")
    assert tokens == "There are 0 days."


def test_follow_up_questions_see_earlier_turns(db_conn, test_config):
    class _Recorder:
        def __init__(self):
            self.messages = []

        def chat(self, model, messages, tools=None, stream=False, options=None):
            self.messages = messages
            return iter([{"message": {"content": "Same pattern."}}])

    llm = _Recorder()
    history = [{"question": "How much League this week?", "answer": "13h 35m.", "queries": ["SELECT 1"]}]
    list(stream_ask(test_config, llm, "And last week?", history))
    convo = [(m["role"], m["content"]) for m in llm.messages[1:]]
    assert convo[0] == ("user", "How much League this week?")
    assert convo[1][0] == "assistant" and convo[1][1].startswith("13h 35m.") and "SELECT 1" in convo[1][1]
    assert convo[2] == ("user", "And last week?")


class _FakeSuggester:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def suggest_questions(self, context, slots):
        self.calls += 1
        return self.replies.pop(0)


def test_daily_suggestions_cache_per_day_and_fall_back(db_conn, test_config):
    from blackbox.ask import QUESTION_SLOTS, DailySuggestions

    good = {slot: f"What about my {slot} lately?" for slot in QUESTION_SLOTS}
    junk = dict(good, sleep="sleep", projects="x" * 200 + "?")
    llm = _FakeSuggester([None, good, junk])
    daily = DailySuggestions()

    assert daily.get(test_config.db_path, llm, "2026-01-01") == list(QUESTION_SLOTS.values())
    assert daily.get(test_config.db_path, llm, "2026-01-01") == list(good.values())
    assert daily.get(test_config.db_path, llm, "2026-01-01") == list(good.values())
    assert llm.calls == 2

    mixed = daily.get(test_config.db_path, llm, "2026-01-02")
    assert mixed == [good["time"], QUESTION_SLOTS["sleep"], good["relationship"], QUESTION_SLOTS["projects"]]
