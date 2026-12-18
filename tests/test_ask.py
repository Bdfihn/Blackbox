from datetime import datetime, timedelta
import pytest

from blackbox.ask import compare_tool, infer_chart, query_tool, search_tool, stream_ask
from blackbox.db import replace_window, validate_readonly_sql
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


def test_query_compare_and_search_tools(db_conn, test_config):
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

    res = query_tool(test_config.db_path, "SELECT logical_day, active_secs FROM v_days ORDER BY logical_day")
    assert res["ok"] is True
    assert res["row_count"] == 10
    assert res["chart"]["type"] == "bar"

    split = compare_tool(test_config.db_path, "active_secs > 5400", "sleep_secs")
    assert split["ok"] is True
    assert split["condition_true"]["n"] + split["condition_false"]["n"] == 10
    assert split["chart"]["type"] == "compare"

    broken = compare_tool(test_config.db_path, "no_such_column > 1", "sleep_secs")
    assert broken["ok"] is False and "no_such_column" in broken["error"]

    fts = search_tool(test_config.db_path, "Blackbox")
    assert fts["ok"] is True
    assert fts["row_count"] >= 1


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
                    "tool_calls": [{"function": {"name": "query", "arguments": {"sql": "SELECT nonexistent FROM v_days"}}}],
                }
            }])
        if self.round == 2:
            assert "no such column" in messages[-1]["content"].lower()
            return iter([{
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "query", "arguments": {"sql": "SELECT COUNT(*) AS cnt FROM v_days"}}}],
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
