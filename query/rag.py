"""
rag.py — Core RAG logic.
Resolves time references into date-range filters, retrieves chronological or
semantic chunks from Qdrant, and feeds them to gemma4:e4b for grounded answers.
"""

import calendar
import logging
import os
import re
import zoneinfo
from datetime import date, datetime, timedelta

import ollama
from qdrant_client import QdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

log = logging.getLogger(__name__)

QDRANT_HOST   = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT   = int(os.getenv("QDRANT_PORT", 6333))
OLLAMA_HOST   = os.getenv("OLLAMA_HOST", "localhost")
OLLAMA_PORT   = int(os.getenv("OLLAMA_PORT", 11434))
LOCAL_TZ      = zoneinfo.ZoneInfo(os.getenv("TIMEZONE", "America/Chicago"))
COLLECTION    = "blackbox"
EMBED_MODEL   = "nomic-embed-text"
LLM_MODEL     = "gemma4:e4b"
LLM_NUM_CTX   = 32768  # Ollama defaults to 4096 and silently truncates the front of the prompt
TOP_K         = 15
CHRONO_MAX_DAYS = 3
SCROLL_MAX_CHUNKS = 120
MAX_DATE_RANGE_DAYS = 120

qdrant        = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)
ollama_client = ollama.Client(host=f"http://{OLLAMA_HOST}:{OLLAMA_PORT}")

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_DAYS_AGO_RE = re.compile(r"\b(\d+)\s+days?\s+ago\b", re.IGNORECASE)
_LAST_N_DAYS_RE = re.compile(r"\b(?:last|past)\s+(\d+)\s+days?\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(
    r"\b(?:(last|this\s+past|this|on)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_MONTH_DAY_RE = re.compile(
    r"\b(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sept|sep|october|oct|november|nov|december|dec)"
    r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b",
    re.IGNORECASE,
)
_IN_MONTH_RE = re.compile(
    r"\b(?:in|during|for|of|from)\s+"
    r"(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sept|sep|october|oct|november|nov|december|dec)"
    r"(?:\s+(\d{4}))?\b",
    re.IGNORECASE,
)

_AGGREGATE_RE = re.compile(
    r"\b(how much|how many|total|average|avg|sum|count|summarize|summary|"
    r"overview|recap|timeline|chronological|everything|all my|walk me through)\b",
    re.IGNORECASE,
)

_SOURCE_KEYWORDS: list[tuple[re.Pattern, tuple[str, ...]]] = [
    (
        re.compile(r"\b(sleep|slept|rem|deep sleep|hrv|resting hr|steps|walked|workout|workouts|exercise|ran|run|gym|calories|heart rate|vitals|vo2|daylight)\b", re.IGNORECASE),
        ("iphone_health",),
    ),
    (
        re.compile(r"\b(commit|commits|git|pushed|repo|repository)\b", re.IGNORECASE),
        ("git",),
    ),
    (
        re.compile(r"\b(claude|antigravity|agy|ai session|ai sessions|coding session)\b", re.IGNORECASE),
        ("agy", "claude_code"),
    ),
    (
        re.compile(r"\b(text|texted|message|messages|call|called|facetime|social|contact|contacts)\b", re.IGNORECASE),
        ("iphone_social",),
    ),
    (
        re.compile(r"\b(screen time|browser|youtube|chrome|window|app|apps)\b", re.IGNORECASE),
        ("activitywatch",),
    ),
]


def _local_today() -> date:
    return datetime.now(LOCAL_TZ).date()


def build_date_filter(date_str: str) -> Filter:
    return Filter(must=[FieldCondition(key="date", match=MatchValue(value=date_str))])


def build_date_range_filter(date_from: str, date_to: str) -> Filter:
    """Build a Qdrant Filter covering [date_from, date_to] inclusive."""
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    if start > end:
        start, end = end, start
    if start == end:
        return build_date_filter(start.isoformat())

    span = min((end - start).days + 1, MAX_DATE_RANGE_DAYS)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(span)]
    return Filter(must=[FieldCondition(key="date", match=MatchAny(any=dates))])


def resolve_date_range(question: str, today: date | None = None) -> tuple[str | None, str | None]:
    """Infer an optional (date_from, date_to) ISO date range from natural language."""
    today = today or _local_today()
    q = question.strip()
    lower = q.lower()

    # 1. Explicit YYYY-MM-DD dates in the question
    iso_matches = _ISO_DATE_RE.findall(q)
    if iso_matches:
        parsed = sorted(iso_matches)
        return parsed[0], parsed[-1]

    # 2. Month + Day (e.g., "November 8", "Nov 8th", "May 5, 2026")
    m = _MONTH_DAY_RE.search(q)
    if m:
        month = _MONTHS[m.group(1).lower()]
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else today.year
        try:
            target = date(year, month, day)
            if not m.group(3) and target > today:
                target = date(year - 1, month, day)
            iso = target.isoformat()
            return iso, iso
        except ValueError:
            pass

    # 3. Relative single-day expressions
    if "day before yesterday" in lower:
        d = (today - timedelta(days=2)).isoformat()
        return d, d
    if re.search(r"\byesterday\b", lower):
        d = (today - timedelta(days=1)).isoformat()
        return d, d
    if re.search(r"\btoday\b", lower):
        d = today.isoformat()
        return d, d
    if re.search(r"\b(?:a\s+)?couple(?:\s+of)?\s+days\s+ago\b", lower):
        d = (today - timedelta(days=2)).isoformat()
        return d, d
    m = _DAYS_AGO_RE.search(lower)
    if m:
        d = (today - timedelta(days=int(m.group(1)))).isoformat()
        return d, d

    # 4. Relative multi-day ranges
    m = _LAST_N_DAYS_RE.search(lower)
    if m:
        n = max(1, min(int(m.group(1)), MAX_DATE_RANGE_DAYS - 1))
        return (today - timedelta(days=n)).isoformat(), today.isoformat()

    if re.search(r"\bthis\s+week\b", lower):
        start = today - timedelta(days=today.weekday())
        return start.isoformat(), today.isoformat()

    if re.search(r"\blast\s+week\b", lower):
        this_monday = today - timedelta(days=today.weekday())
        start = this_monday - timedelta(days=7)
        end = start + timedelta(days=6)
        return start.isoformat(), end.isoformat()

    if re.search(r"\blast\s+weekend\b", lower):
        # Most recent completed Sat-Sun strictly before today's week (or last Sat-Sun if Mon-Sat)
        days_since_sun = (today.weekday() + 1) % 7
        last_sun = today - timedelta(days=days_since_sun or 7)
        return (last_sun - timedelta(days=1)).isoformat(), last_sun.isoformat()

    if re.search(r"\bthis\s+weekend\b", lower):
        if today.weekday() >= 5:  # Sat or Sun
            sat = today - timedelta(days=today.weekday() - 5)
            return sat.isoformat(), today.isoformat()
        days_since_sun = (today.weekday() + 1) % 7
        last_sun = today - timedelta(days=days_since_sun or 7)
        return (last_sun - timedelta(days=1)).isoformat(), last_sun.isoformat()

    if re.search(r"\bthis\s+month\b", lower):
        return today.replace(day=1).isoformat(), today.isoformat()

    if re.search(r"\blast\s+month\b", lower):
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1).isoformat(), last_prev.isoformat()

    # 5. Weekday references (e.g., "last Tuesday", "on Friday", "Tuesday")
    m = _WEEKDAY_RE.search(lower)
    if m:
        target_wd = _WEEKDAYS[m.group(2).lower()]
        delta = (today.weekday() - target_wd) % 7
        if delta == 0:
            delta = 7
        d = (today - timedelta(days=delta)).isoformat()
        return d, d

    # 6. Whole month ("in November", "during Oct 2026")
    m = _IN_MONTH_RE.search(lower)
    if m:
        month = _MONTHS[m.group(1).lower()]
        year = int(m.group(2)) if m.group(2) else today.year
        if not m.group(2) and month > today.month:
            year -= 1
        last_day = calendar.monthrange(year, month)[1]
        start = date(year, month, 1)
        end = min(date(year, month, last_day), today)
        return start.isoformat(), end.isoformat()

    return None, None


def is_aggregate_query(question: str) -> bool:
    return bool(_AGGREGATE_RE.search(question))


def infer_source_hints(question: str) -> tuple[str, ...]:
    hints: list[str] = []
    for pattern, sources in _SOURCE_KEYWORDS:
        if pattern.search(question):
            hints.extend(sources)
    return tuple(dict.fromkeys(hints))


def _effective_dates(
    question: str,
    date_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    today: date | None = None,
) -> tuple[str | None, str | None]:
    if date_from or date_to:
        eff_from = date_from or date_to
        eff_to = date_to or date_from
        return eff_from, eff_to
    if date_filter:
        return date_filter, date_filter
    return resolve_date_range(question, today=today)


def _retrieval_mode(question: str, eff_from: str | None, eff_to: str | None) -> str:
    if eff_from and eff_to:
        span = abs((date.fromisoformat(eff_to) - date.fromisoformat(eff_from)).days) + 1
        if span <= CHRONO_MAX_DAYS or is_aggregate_query(question):
            return "chronological"
    return "semantic"


def embed(text: str) -> list[float]:
    response = ollama_client.embeddings(model=EMBED_MODEL, prompt=text)
    return response["embedding"]


def _scroll_chunks(query_filter: Filter | None, limit: int = 1000) -> list[dict]:
    chunks: list[dict] = []
    offset = None
    while True:
        results, offset = qdrant.scroll(
            collection_name=COLLECTION,
            scroll_filter=query_filter,
            limit=limit,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        chunks.extend(r.payload for r in results if r.payload)
        if offset is None:
            break
    return chunks


def search(
    question: str,
    top_k: int = TOP_K,
    date_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[dict]:
    """
    Search Qdrant for chunks relevant to `question`.
    Uses chronological/aggregate scrolling for narrow or summary date ranges,
    and semantic vector search for open-ended queries.
    """
    eff_from, eff_to = _effective_dates(question, date_filter=date_filter, date_from=date_from, date_to=date_to)
    query_filter = build_date_range_filter(eff_from, eff_to) if (eff_from and eff_to) else None
    mode = _retrieval_mode(question, eff_from, eff_to)

    if mode == "chronological" and query_filter is not None:
        scrolled = _scroll_chunks(query_filter)
        scrolled.sort(key=lambda c: c.get("window_start", ""))

        if len(scrolled) <= SCROLL_MAX_CHUNKS:
            return scrolled

        # Narrow large ranges by matching source hints before falling back to semantic search
        search_filter = query_filter
        hints = infer_source_hints(question)
        if hints:
            narrowed = [c for c in scrolled if c.get("source") in hints]
            if narrowed and len(narrowed) <= SCROLL_MAX_CHUNKS:
                return narrowed
            if narrowed:
                search_filter = Filter(must=[
                    *query_filter.must,
                    FieldCondition(key="source", match=MatchAny(any=list(hints))),
                ])

        vector = embed(question)
        results = qdrant.search(
            collection_name=COLLECTION,
            query_vector=vector,
            limit=max(top_k, 30),
            query_filter=search_filter,
            with_payload=True,
        )
        hits = [r.payload for r in results if r.payload]
        hits.sort(key=lambda c: c.get("window_start", ""))
        return hits

    vector = embed(question)
    results = qdrant.search(
        collection_name=COLLECTION,
        query_vector=vector,
        limit=top_k,
        query_filter=query_filter,
        with_payload=True,
    )
    return [r.payload for r in results]


def answer(
    question: str,
    date_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """
    Full RAG pipeline: resolve date range, retrieve relevant chunks, then answer with Gemma.
    Returns {answer, sources, retrieved_chunks, resolved_filter}.
    """
    today = _local_today()
    eff_from, eff_to = _effective_dates(
        question, date_filter=date_filter, date_from=date_from, date_to=date_to, today=today
    )
    mode = _retrieval_mode(question, eff_from, eff_to)
    resolved_filter = {"date_from": eff_from, "date_to": eff_to, "mode": mode}

    chunks = search(
        question,
        date_filter=date_filter,
        date_from=date_from,
        date_to=date_to,
    )

    if not chunks:
        return {
            "answer": "I don't have any data relevant to that question yet. Make sure the ETL has run at least once.",
            "sources": [],
            "retrieved_chunks": [],
            "resolved_filter": resolved_filter,
        }

    context_parts = []
    for c in chunks:
        context_parts.append(
            f"[{c.get('window_start', 'unknown time')}] "
            f"Source: {c.get('source', 'unknown')} | "
            f"Apps: {', '.join(c.get('apps', []))} | "
            f"{c.get('text', '')}"
        )
    context = "\n\n".join(context_parts)

    date_note = (
        f"Filtered log dates: {eff_from} to {eff_to}."
        if eff_from and eff_to
        else "No date filter applied."
    )
    instructions = (
        "You are a personal life assistant with access to logged data about the user's daily activity.\n"
        f"Today's date is {today.isoformat()} ({today.strftime('%A')}). {date_note}\n"
        "Answer the user's question using ONLY the context provided. Be specific and cite timestamps when relevant.\n"
        "If the context doesn't contain enough information to answer fully, say so honestly."
    )

    user_content = f"""Context from activity logs:
{context}

User question: {question}"""

    response = ollama_client.chat(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": instructions},
            {"role": "user", "content": user_content},
        ],
        options={"num_ctx": LLM_NUM_CTX},
    )

    return {
        "answer": response["message"]["content"],
        "sources": list({c.get("source") for c in chunks}),
        "retrieved_chunks": chunks,
        "resolved_filter": resolved_filter,
    }
