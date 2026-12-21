from datetime import datetime
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Iterator

from .config import AppConfig
from .db import connect_ro
from .stats import align_series, compute_correlation

log = logging.getLogger(__name__)

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)
_MAX_ROWS = 500
_QUERY_TIMEOUT_SECS = 3.0
_MAX_TOOL_ROUNDS = 6
_MAX_HISTORY_TURNS = 6
_LLM_ROWS = 120

SCHEMA_DOC = """
SQLite Views (read-only; timestamps are UTC in start/end, local in start_local/end_local, logical_day is YYYY-MM-DD and starts at the day boundary hour given above):

1. v_days(
     logical_day TEXT,
     sleep_secs REAL, sleep_deep_secs REAL, sleep_rem_secs REAL, sleep_core_secs REAL,
     sleep_start_local TEXT, sleep_end_local TEXT,
     active_secs REAL, coding_secs REAL, gaming_secs REAL, browsing_secs REAL,
     media_secs REAL, communication_secs REAL, productivity_secs REAL, other_secs REAL,
     commits INTEGER, ai_sessions INTEGER, steps INTEGER,
     resting_hr REAL, hrv_ms REAL, walking_hr REAL, exercise_min REAL, daylight_min REAL,
     workouts INTEGER, messages INTEGER, calls INTEGER, emails INTEGER,
     aw_covered_hours REAL, git_covered_hours REAL, claude_code_covered_hours REAL,
     agy_covered_hours REAL, iphone_health_covered_hours REAL, iphone_social_covered_hours REAL
   )
   Note: A source's metrics are NULL (not 0) on days it did not cover. sleep_secs is the sleep you woke up from on that logical_day (the night before it).
   The *_secs activity columns are whole-category totals (gaming_secs is every game together). For time on one game, app, site, or project, sum window rows: SUM(duration_secs) FROM v_events WHERE kind = 'window' AND subject = 'League of Legends'.
   Only window and note rows are the user's own time. ai_session rows are an AI agent working, often while the user did something else: report them as agent time, never add them to the user's time.

2. v_events(
     id INTEGER, start TEXT, end TEXT, start_local TEXT, end_local TEXT, logical_day TEXT,
     duration_secs REAL, source TEXT, kind TEXT, identifier TEXT,
     subject_id INTEGER, subject TEXT, subject_type TEXT, category TEXT, metadata TEXT
   )
   Sources: activitywatch (kind='window'), git (kind='commit'), claude_code/agy (kind='ai_session'),
   iphone_health (kind in 'sleep','sleep_awake','sleep_in_bed','steps','heart_rate','resting_hr','hrv','walking_hr','vo2_max','exercise_min','daylight_min','workout'),
   iphone_social (kind in 'message','call','email'; identifier is the person or group conversation; metadata has app, direction 'in'/'out', person, and subject_line for email).
   note (kind='note'): something the user said they did while away from the PC; subject is the generic activity (subject_type 'activity', like Driving or Cooking), metadata has title (what specifically happened) and text (their own words for the whole time away). kind='note_skipped' rows are questions the user dismissed and kind='note_draft' rows are unsaved answers; neither is time.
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
            "name": "run_sql",
            "description": "Execute a read-only SQLite SELECT query against v_days, v_events, v_activities, or v_coverage.",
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
            "name": "correlate",
            "description": "Compute Pearson and Spearman correlation between two daily series returned by SQL queries of (day, value).",
            "parameters": {
                "type": "object",
                "properties": {
                    "series_a_sql": {"type": "string", "description": "SQL returning two columns: (logical_day, numeric_value)."},
                    "series_b_sql": {"type": "string", "description": "SQL returning two columns: (logical_day, numeric_value)."},
                    "lag": {"type": "integer", "description": "Day offset applied to series_b relative to series_a (0 = same logical_day, 1 = next day).", "default": 0},
                    "label_a": {"type": "string", "description": "Human label for series A."},
                    "label_b": {"type": "string", "description": "Human label for series B."},
                },
                "required": ["series_a_sql", "series_b_sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "Full-text search over activity titles, AI session summaries, commits, and window titles.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords to search for."},
                    "limit": {"type": "integer", "description": "Maximum results (default 15).", "default": 15},
                },
                "required": ["query"],
            },
        },
    },
]


def validate_readonly_sql(sql: str) -> str:
    cleaned = (sql or "").strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        raise ValueError("Empty SQL query")
    if ";" in cleaned:
        raise ValueError("Multiple SQL statements are not allowed")
    upper = cleaned.lstrip("(").upper()
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        raise ValueError("Only SELECT or WITH queries are allowed")
    if _FORBIDDEN_SQL_RE.search(cleaned):
        raise ValueError("Write or administrative SQL keywords are not allowed")
    return cleaned


def _execute_readonly(db_path: Path, sql: str) -> tuple[list[str], list[list], int]:
    validated = validate_readonly_sql(sql)
    conn = connect_ro(db_path)
    deadline = time.monotonic() + _QUERY_TIMEOUT_SECS
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
    try:
        cur = conn.execute(validated)
        columns = [desc[0] for desc in cur.description] if cur.description else []
        all_rows = cur.fetchmany(_MAX_ROWS + 1)
        truncated = len(all_rows) > _MAX_ROWS
        rows = [list(r) for r in all_rows[:_MAX_ROWS]]
        return columns, rows, (len(rows) if not truncated else _MAX_ROWS)
    finally:
        conn.close()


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


def run_sql_tool(db_path: Path, sql: str) -> dict:
    try:
        columns, rows, row_count = _execute_readonly(db_path, sql)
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


def correlate_tool(
    db_path: Path,
    series_a_sql: str,
    series_b_sql: str,
    lag: int = 0,
    label_a: str = "Series A",
    label_b: str = "Series B",
) -> dict:
    try:
        cols_a, rows_a, _ = _execute_readonly(db_path, series_a_sql)
        cols_b, rows_b, _ = _execute_readonly(db_path, series_b_sql)
        if len(cols_a) < 2 or len(cols_b) < 2:
            raise ValueError("Each series query must return at least two columns: (day, value)")

        pairs = align_series(
            [(r[0], r[1]) for r in rows_a],
            [(r[0], r[1]) for r in rows_b],
            lag_days=int(lag),
        )
        stats = compute_correlation(pairs)
        return {
            "ok": True,
            "series_a_sql": series_a_sql,
            "series_b_sql": series_b_sql,
            "lag": int(lag),
            "label_a": label_a,
            "label_b": label_b,
            "row_count": stats["n"],
            "stats": stats,
            "points": pairs,
            "chart": {
                "type": "scatter",
                "x_label": label_a,
                "y_label": label_b,
                "lag": int(lag),
                "stats": stats,
            },
        }
    except Exception as exc:
        return {
            "ok": False,
            "series_a_sql": series_a_sql,
            "series_b_sql": series_b_sql,
            "lag": lag,
            "error": str(exc),
        }


def _sanitize_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", query)
    if not tokens:
        return '""'
    return " ".join(f'"{t}"' for t in tokens)


def search_text_tool(db_path: Path, query: str, limit: int = 15) -> dict:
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


def _duration(secs: float) -> str:
    hours, mins = divmod(round(secs / 60), 60)
    if hours:
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    return f"{mins}m" if mins or not secs else "under 1m"


def _compact_tool_payload_for_llm(tool_name: str, result: dict) -> str:
    if not result.get("ok"):
        return json.dumps(result, ensure_ascii=False)
    if tool_name == "run_sql":
        secs_cols = [i for i, c in enumerate(result["columns"]) if re.search(r"secs|seconds", c, re.IGNORECASE)]
        rows = [
            [_duration(v) if i in secs_cols and _is_number(v) else v for i, v in enumerate(row)]
            for row in result["rows"][:_LLM_ROWS]
        ]
        trimmed = {
            "ok": True,
            "columns": [f"{c} (duration)" if i in secs_cols else c for i, c in enumerate(result["columns"])],
            "row_count": result["row_count"],
            "rows": rows,
            "truncated_for_llm": result["row_count"] > _LLM_ROWS,
        }
        return json.dumps(trimmed, ensure_ascii=False)
    if tool_name == "correlate":
        trimmed = {
            "ok": True,
            "lag": result["lag"],
            "label_a": result["label_a"],
            "label_b": result["label_b"],
            "stats": result["stats"],
            "sample_points": result["points"][:10],
        }
        return json.dumps(trimmed, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False)


def _top_subjects(db_path: Path) -> list[str]:
    conn = connect_ro(db_path)
    try:
        return [
            r[0]
            for r in conn.execute(
                """
                SELECT subject FROM v_events
                WHERE kind = 'window' AND subject_id IS NOT NULL AND start >= date('now', '-90 days')
                GROUP BY subject_id
                ORDER BY SUM(duration_secs) DESC
                LIMIT 40
                """
            )
        ]
    finally:
        conn.close()


def _system_prompt(cfg: AppConfig) -> str:
    today_local = datetime.now(cfg.tz).date().isoformat()
    subjects = _top_subjects(cfg.db_path)
    subject_note = (
        "The user's most-used subjects (exact values of v_events.subject; filter with subject = '...', "
        f"never with source or category): {json.dumps(subjects, ensure_ascii=False)}\n"
        if subjects
        else ""
    )
    return (
        "You are Blackbox, a grounded personal data assistant.\n"
        f"Today's local date is {today_local} (timezone: {cfg.timezone}, logical day starts at {cfg.day_boundary_hour:02d}:00).\n"
        "Never guess or invent numbers. Always use the tools (run_sql, correlate, search_text) to inspect the user's SQLite views before answering.\n"
        "If a SQL query returns an error, inspect the error and call run_sql again with fixed SQL.\n"
        "For correlation questions (e.g. gaming vs sleep), use correlate(series_a_sql, series_b_sql, lag). "
        "Note that sleep_secs in v_days is the night before logical_day, so lag=0 tests the sleep before that day and lag=1 tests the sleep after it. "
        "Always report n, effect size (r), p-value, and state honestly when there is no reliable relationship.\n"
        "Keep your answer concise, factual, and mindful of partial coverage (covered_hours < 24 or NULL values).\n"
        "Write durations as hours and minutes (e.g. 2h 10m), never as seconds, and dates like Dec 14.\n"
        + subject_note
        + "\n"
        + SCHEMA_DOC
    )


QUESTION_SLOTS = {
    "time": "What did I spend the most time on last week?",
    "sleep": "How is my sleep over the past 14 days?",
    "relationship": "Is there a correlation between gaming hours and sleep duration?",
    "projects": "Which git repos did I commit to most this month?",
}


def suggestion_context(conn: sqlite3.Connection, today: str) -> dict:
    top = conn.execute(
        """
        SELECT subject, category FROM v_events
        WHERE source = 'activitywatch' AND logical_day > date(?, '-7 days')
        GROUP BY subject_id, subject ORDER BY SUM(duration_secs) DESC LIMIT 6
        """,
        (today,),
    ).fetchall()
    repos = conn.execute(
        """
        SELECT subject FROM v_events
        WHERE kind = 'commit' AND logical_day > date(?, '-30 days')
        GROUP BY subject ORDER BY COUNT(*) DESC LIMIT 4
        """,
        (today,),
    ).fetchall()
    nights = conn.execute(
        "SELECT COUNT(*) FROM v_days WHERE sleep_secs IS NOT NULL AND logical_day > date(?, '-14 days')",
        (today,),
    ).fetchone()[0]
    return {
        "top_subjects_this_week": [f"{r['subject']} ({r['category']})" for r in top],
        "repos_with_recent_commits": [r["subject"] for r in repos],
        "nights_with_sleep_data_last_two_weeks": nights,
    }


def _usable_question(text: str) -> bool:
    return 10 <= len(text) <= 120 and text.endswith("?") and "\n" not in text


class DailySuggestions:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._day: str | None = None
        self._questions: list[str] = []

    def get(self, db_path: Path, llm, today: str) -> list[str]:
        with self._lock:
            if self._day == today:
                return self._questions
            conn = connect_ro(db_path)
            try:
                context = suggestion_context(conn, today)
            finally:
                conn.close()
            proposed = llm.suggest_questions(context, QUESTION_SLOTS) if llm else None
            if not proposed:
                return list(QUESTION_SLOTS.values())
            self._questions = [
                proposed[slot] if _usable_question(proposed.get(slot, "")) else fallback
                for slot, fallback in QUESTION_SLOTS.items()
            ]
            self._day = today
            return self._questions


def _history_messages(history: list[dict]) -> list[dict]:
    messages: list[dict] = []
    for turn in history[-_MAX_HISTORY_TURNS:]:
        answer = str(turn.get("answer") or "")[:2000]
        queries = [str(q) for q in turn.get("queries") or []][:3]
        if queries:
            answer += "\n\nQueries I ran for this answer:\n" + "\n".join(queries)
        messages.append({"role": "user", "content": str(turn.get("question") or "")})
        messages.append({"role": "assistant", "content": answer})
    return messages


def stream_ask(cfg: AppConfig, llm_client, question: str, history: list[dict] | None = None) -> Iterator[dict]:
    messages: list[dict] = [
        {"role": "system", "content": _system_prompt(cfg)},
        *_history_messages(history or []),
        {"role": "user", "content": question},
    ]

    for _ in range(_MAX_TOOL_ROUNDS):
        tool_calls: list[dict] = []
        stream = llm_client.chat(
            model=cfg.models.ask,
            messages=messages,
            tools=ASK_TOOLS,
            stream=True,
            options={"num_ctx": cfg.ollama_num_ctx, "temperature": 0.2},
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

            if name == "run_sql":
                res = run_sql_tool(cfg.db_path, str(args.get("sql", "")))
            elif name == "correlate":
                res = correlate_tool(
                    cfg.db_path,
                    str(args.get("series_a_sql", "")),
                    str(args.get("series_b_sql", "")),
                    lag=int(args.get("lag", 0)),
                    label_a=str(args.get("label_a", "Series A")),
                    label_b=str(args.get("label_b", "Series B")),
                )
            elif name == "search_text":
                res = search_text_tool(
                    cfg.db_path,
                    str(args.get("query", "")),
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
        options={"num_ctx": cfg.ollama_num_ctx, "temperature": 0.2},
    )
    for chunk in final_stream:
        token = (chunk.get("message") or {}).get("content") or ""
        if token:
            yield {"type": "token", "text": token}
    yield {"type": "done"}
