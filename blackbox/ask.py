from datetime import datetime
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from typing import Iterator

from .config import AppConfig
from .db import connect_ro, execute_readonly, validate_readonly_sql
from .days import compare

log = logging.getLogger(__name__)

_MAX_TOOL_ROUNDS = 6

SCHEMA_DOC = """
SQLite Views (read-only; timestamps are UTC in start/end, local in start_local/end_local, logical_day is YYYY-MM-DD and starts at the day boundary hour given above):

1. v_days(
     logical_day TEXT,
     sleep_secs REAL, sleep_deep_secs REAL, sleep_rem_secs REAL, sleep_core_secs REAL,
     sleep_start_local TEXT, sleep_end_local TEXT, bedtime_hour REAL, wake_hour REAL,
     active_secs REAL, late_screen_secs REAL, late_gaming_secs REAL, coding_secs REAL, gaming_secs REAL, browsing_secs REAL,
     media_secs REAL, communication_secs REAL, productivity_secs REAL, other_secs REAL,
     commits INTEGER, ai_sessions INTEGER, steps INTEGER,
     resting_hr REAL, hrv_ms REAL, walking_hr REAL, exercise_min REAL, daylight_min REAL,
     workouts INTEGER, messages INTEGER, calls INTEGER, emails INTEGER,
     aw_covered_hours REAL, git_covered_hours REAL, claude_code_covered_hours REAL,
     agy_covered_hours REAL, iphone_health_covered_hours REAL, iphone_social_covered_hours REAL
   )
   Note: A source's metrics are NULL (not 0) on days it did not cover. sleep_secs is the night's sleep starting on that logical_day.
   bedtime_hour and wake_hour are hours since 00:00 of logical_day for that night's main sleep (25.5 means 01:30 the next morning).
   late_screen_secs and late_gaming_secs count PC time from 22:00 on.

2. v_events(
     id INTEGER, start TEXT, end TEXT, start_local TEXT, end_local TEXT, logical_day TEXT,
     duration_secs REAL, source TEXT, kind TEXT, identifier TEXT,
     subject_id INTEGER, subject TEXT, subject_type TEXT, category TEXT, metadata TEXT
   )
   Sources: activitywatch (kind='window'), git (kind='commit'), claude_code/agy (kind='ai_session'),
   iphone_health (kind in 'sleep','sleep_awake','sleep_in_bed','steps','heart_rate','resting_hr','hrv','walking_hr','vo2_max','exercise_min','daylight_min','workout'),
   iphone_social (kind in 'message','call','email'; identifier is the person or group conversation; metadata has app, direction 'in'/'out', person, and subject_line for email).
   Use json_extract(metadata, '$.title') for window titles, '$.message' for commits, '$.summary' for AI sessions.

3. v_activities(
     id INTEGER, start TEXT, end TEXT, start_local TEXT, end_local TEXT, logical_day TEXT,
     duration_secs REAL, focused_secs REAL, event_count INTEGER,
     main_subject_id INTEGER, main_subject TEXT, main_subject_type TEXT, category TEXT,
     side_subjects TEXT, details TEXT, title TEXT, title_source TEXT
   )
   An activity is a continuous stretch of time spent mostly on main_subject. side_subjects is a JSON list of {subject_id, name, category, duration_secs}. details holds deep_secs, rem_secs, core_secs, awake_secs for sleep activities.

4. v_coverage(
     id INTEGER, source TEXT, start TEXT, end TEXT, start_local TEXT, end_local TEXT,
     logical_day TEXT, covered_secs REAL, covered_hours REAL
   )
"""

ASK_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "query",
            "description": "Run a read-only SQLite SELECT against v_days, v_events, v_activities, or v_coverage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "Single SQLite SELECT or WITH...SELECT query."},
                },
                "required": ["sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare",
            "description": (
                "Split days by a condition and compare an outcome between the days where it held and the days where it did not. "
                "Reports each group's size, mean and median, and the difference, and flags groups too small to trust."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "condition": {"type": "string", "description": "SQL boolean expression over v_days columns, e.g. late_gaming_secs > 3600."},
                    "outcome": {"type": "string", "description": "A v_days column or numeric SQL expression over v_days columns, e.g. sleep_secs."},
                    "lag": {"type": "integer", "description": "Days after the condition day to read the outcome (0 = same logical_day, 1 = next day).", "default": 0},
                },
                "required": ["condition", "outcome"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Full-text search over activity titles, AI session summaries, commits, and window titles.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Keywords to search for."},
                    "limit": {"type": "integer", "description": "Maximum results (default 15).", "default": 15},
                },
                "required": ["text"],
            },
        },
    },
]


def _is_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_date_like(col_name: str, values: list) -> bool:
    name = col_name.lower()
    if any(k in name for k in ("day", "date", "week", "month")):
        return True
    sample = [v for v in values if v is not None][:5]
    return bool(sample) and all(isinstance(v, str) and bool(re.match(r"^\d{4}-\d{2}", v)) for v in sample)


def infer_chart(columns: list[str], rows: list[list]) -> dict | None:
    if len(rows) < 2 or len(columns) < 2:
        return None

    numeric_cols: list[int] = []
    for idx in range(1, len(columns)):
        vals = [r[idx] for r in rows if r[idx] is not None]
        if vals and all(_is_number(v) for v in vals):
            numeric_cols.append(idx)

    if not numeric_cols:
        return None

    col0_vals = [r[0] for r in rows]
    if _is_date_like(columns[0], col0_vals):
        chart_type = "line" if len(rows) > 10 else "bar"
        return {
            "type": chart_type,
            "x": columns[0],
            "y": columns[numeric_cols[0]],
            "series": [columns[i] for i in numeric_cols[:3]],
        }

    if all(isinstance(v, str) or v is None for v in col0_vals):
        return {
            "type": "hbar",
            "x": columns[numeric_cols[0]],
            "y": columns[0],
        }

    return None


def query_tool(db_path: Path, sql: str) -> dict:
    try:
        columns, rows, row_count = execute_readonly(db_path, sql)
        chart = infer_chart(columns, rows)
        return {
            "ok": True,
            "sql": sql,
            "columns": columns,
            "rows": rows,
            "row_count": row_count,
            "chart": chart,
        }
    except Exception as exc:
        return {
            "ok": False,
            "sql": sql,
            "error": str(exc),
        }


def compare_tool(db_path: Path, condition: str, outcome: str, lag: int = 0) -> dict:
    try:
        result = compare(db_path, condition, outcome, lag=int(lag))
        return {"ok": True, "row_count": len(result["points"]), "chart": {"type": "compare"}, **result}
    except Exception as exc:
        return {"ok": False, "condition": condition, "outcome": outcome, "lag": lag, "error": str(exc)}


def _sanitize_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", query)
    if not tokens:
        return '""'
    return " ".join(f'"{t}"' for t in tokens)


def search_tool(db_path: Path, query: str, limit: int = 15) -> dict:
    safe_limit = max(1, min(int(limit), 50))
    fts_query = _sanitize_fts_query(query)
    conn = connect_ro(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                doc_type,
                logical_day,
                source,
                title,
                snippet(fts_search, 5, '[', ']', '...', 24) AS snippet
            FROM fts_search
            WHERE fts_search MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (fts_query, safe_limit),
        ).fetchall()
        items = [dict(r) for r in rows]
        return {
            "ok": True,
            "query": query,
            "row_count": len(items),
            "results": items,
        }
    except Exception as exc:
        return {
            "ok": False,
            "query": query,
            "error": str(exc),
        }
    finally:
        conn.close()


def _compact_tool_payload_for_llm(tool_name: str, result: dict) -> str:
    if not result.get("ok"):
        return json.dumps(result, ensure_ascii=False)
    if tool_name == "query":
        trimmed = {
            "ok": True,
            "columns": result["columns"],
            "row_count": result["row_count"],
            "rows": result["rows"][:40],
            "truncated_for_llm": result["row_count"] > 40,
        }
        return json.dumps(trimmed, ensure_ascii=False)
    if tool_name == "compare":
        trimmed = {k: v for k, v in result.items() if k not in ("points", "chart")}
        return json.dumps(trimmed, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False)


def _system_prompt(cfg: AppConfig) -> str:
    today_local = datetime.now(cfg.tz).date().isoformat()
    return (
        "You are Blackbox, a grounded personal data assistant.\n"
        f"Today's local date is {today_local} (timezone: {cfg.timezone}, logical day starts at {cfg.day_boundary_hour:02d}:00).\n"
        "Never guess or invent numbers, and never do arithmetic yourself: every figure in your answer must come from a tool result.\n"
        "Use query for amounts and lists, search for finding things by name or text, and compare for whether one thing goes with another.\n"
        "If a query returns an error, read the error and call query again with fixed SQL.\n"
        "For relationship questions (e.g. does late gaming cut sleep), call compare(condition, outcome, lag). "
        "sleep_secs on a logical_day is that same night's sleep, so lag=0 tests the same night. "
        "Report both groups' sizes and values and the difference; if the result is not reliable, say the sample is too small to conclude anything.\n"
        "Keep your answer concise, factual, and mindful of partial coverage (covered_hours < 24 or NULL values). "
        "Write plain sentences with no Markdown: no asterisks, bullets, or headings.\n\n"
        + SCHEMA_DOC
    )


def stream_ask(cfg: AppConfig, llm_client, question: str) -> Iterator[dict]:
    messages: list[dict] = [
        {"role": "system", "content": _system_prompt(cfg)},
        {"role": "user", "content": question},
    ]

    for _ in range(_MAX_TOOL_ROUNDS):
        tool_calls: list[dict] = []
        stream = llm_client.chat(
            model=cfg.models.ask,
            messages=messages,
            tools=ASK_TOOLS,
            stream=True,
            options={"num_ctx": cfg.ollama_num_ctx},
        )
        assistant_content = ""
        for chunk in stream:
            msg = chunk.get("message") or {}
            token = msg.get("content") or ""
            if token:
                assistant_content += token
                yield {"type": "token", "text": token}
            if msg.get("tool_calls"):
                for tc in msg["tool_calls"]:
                    tool_calls.append(tc)

        if not tool_calls:
            yield {"type": "done"}
            return

        messages.append({
            "role": "assistant",
            "content": assistant_content,
            "tool_calls": tool_calls,
        })

        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            raw_args = fn.get("arguments") or {}
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            yield {"type": "tool_call", "name": name, "args": args}

            if name == "query":
                res = query_tool(cfg.db_path, str(args.get("sql", "")))
            elif name == "compare":
                res = compare_tool(
                    cfg.db_path,
                    str(args.get("condition", "")),
                    str(args.get("outcome", "")),
                    lag=int(args.get("lag", 0)),
                )
            elif name == "search":
                res = search_tool(
                    cfg.db_path,
                    str(args.get("text", "")),
                    limit=int(args.get("limit", 15)),
                )
            else:
                res = {"ok": False, "error": f"Unknown tool: {name}"}

            yield {"type": "tool_result", "name": name, "result": res}
            messages.append({
                "role": "tool",
                "content": _compact_tool_payload_for_llm(name, res),
            })

    final_stream = llm_client.chat(
        model=cfg.models.ask,
        messages=messages,
        stream=True,
        options={"num_ctx": cfg.ollama_num_ctx},
    )
    for chunk in final_stream:
        token = (chunk.get("message") or {}).get("content") or ""
        if token:
            yield {"type": "token", "text": token}
    yield {"type": "done"}
