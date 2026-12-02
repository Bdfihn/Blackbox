"""
etl.py — Nightly ETL for Blackbox.
Pulls all data sources, embeds chunks via nomic-embed-text,
upserts to Qdrant, writes a diary .md file.
"""

import os
import hashlib
import logging
import math
import zoneinfo
from datetime import datetime, timedelta
from pathlib import Path

import ollama
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue

from sources import (
    ActivityWatchSource,
    AgySource,
    ClaudeCodeSource,
    DataSource,
    GitSource,
    IPhoneHealthSource,
    IPhoneSocialSource,
    find_backup,
    day_bounds,
    Chunk,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────
LOCAL_TZ           = zoneinfo.ZoneInfo(os.getenv("TIMEZONE", "America/New_York"))
AW_BASE            = f"http://{os.getenv('ACTIVITYWATCH_HOST', 'host.docker.internal')}:{os.getenv('ACTIVITYWATCH_PORT', 5600)}/api/0"
GIT_REPOS_ROOT     = os.getenv("GIT_REPOS_ROOT", "")
CLAUDE_TRANSCRIPTS = os.getenv("CLAUDE_TRANSCRIPTS", "")
AGY_ROOT           = os.getenv("AGY_ROOT", "")
SELF_PHONE         = os.getenv("SELF_PHONE", "")
QDRANT_HOST        = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT        = int(os.getenv("QDRANT_PORT", 6333))
OLLAMA_HOST        = os.getenv("OLLAMA_HOST", "localhost")
OLLAMA_PORT        = int(os.getenv("OLLAMA_PORT", 11434))
DIARY_DIR          = Path(os.getenv("DIARY_DIR", "/app/diary"))
COLLECTION         = "blackbox"
EMBED_MODEL        = "nomic-embed-text"
LLM_MODEL          = "gemma4:e4b"
LLM_NUM_CTX        = 32768  # Ollama defaults to 4096 and silently truncates the front of the prompt

# ── Clients ───────────────────────────────────────────────────────────────────
qdrant = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)
ollama_client = ollama.Client(host=f"http://{OLLAMA_HOST}:{OLLAMA_PORT}")


def ensure_collection():
    if not qdrant.collection_exists(COLLECTION):
        qdrant.create_collection(
            collection_name=COLLECTION,
            vectors_config=VectorParams(size=768, distance=Distance.COSINE),
        )
        log.info(f"Created Qdrant collection '{COLLECTION}'")


def _chunk_text_for_embedding(text: str, chunk_size: int = 2500, overlap: int = 200) -> list[str]:
    """Split text into overlapping windows without cutting mid-word when possible."""
    if len(text) <= chunk_size:
        return [text]
    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        if end < len(text):
            break_pt = text.rfind("\n", start + chunk_size // 2, end)
            if break_pt == -1:
                break_pt = text.rfind(". ", start + chunk_size // 2, end)
                if break_pt != -1:
                    break_pt += 1
            if break_pt == -1:
                break_pt = text.rfind(" ", start + chunk_size // 2, end)
            if break_pt != -1:
                end = break_pt
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks or [text]


def embed(text: str) -> list[float]:
    """Embed a string using nomic-embed-text via Ollama.

    If text exceeds the embedding model's context window, splits it into
    overlapping sub-chunks, embeds each, and mean-pools (averages and normalizes)
    the vectors so NO information is truncated or dropped.
    """
    if len(text) <= 2500:
        try:
            response = ollama_client.embeddings(model=EMBED_MODEL, prompt=text)
            return response["embedding"]
        except Exception as exc:
            if "exceeds the context length" not in str(exc).lower():
                raise

    sub_chunks = _chunk_text_for_embedding(text, chunk_size=2000, overlap=200)
    vectors: list[list[float]] = []
    for sc in sub_chunks:
        res = ollama_client.embeddings(model=EMBED_MODEL, prompt=sc)
        vectors.append(res["embedding"])

    dim = len(vectors[0])
    avg_vec = [sum(v[i] for v in vectors) / len(vectors) for i in range(dim)]
    norm = math.sqrt(sum(x * x for x in avg_vec))
    if norm > 0:
        avg_vec = [x / norm for x in avg_vec]
    return avg_vec


def upsert_chunks(chunks: list[Chunk], date_str: str):
    """Delete all existing chunks for date_str, then embed and insert fresh ones."""
    qdrant.delete(
        collection_name=COLLECTION,
        points_selector=Filter(must=[FieldCondition(key="date", match=MatchValue(value=date_str))]),
    )
    log.info(f"Cleared existing chunks for {date_str}.")

    if not chunks:
        log.info("No chunks to upsert.")
        return

    points = []
    for idx, chunk in enumerate(chunks):
        key = f"{chunk.source}|{chunk.window_start}|{idx}|{chunk.text}"
        chunk_id = hashlib.md5(key.encode()).hexdigest()
        vector = embed(chunk.text)
        points.append(PointStruct(
            id=chunk_id,
            vector=vector,
            payload={
                "text":         chunk.text,
                "window_start": chunk.window_start,
                "apps":         chunk.apps,
                "total_secs":   chunk.total_secs,
                "source":       chunk.source,
                "date":         date_str,
                "metadata":     chunk.metadata,
            }
        ))

    qdrant.upsert(collection_name=COLLECTION, points=points)
    log.info(f"Upserted {len(points)} chunks into Qdrant.")


def select_diary_chunks(chunks: list[Chunk]) -> list[Chunk]:
    """Chunks that belong in the diary prompt; everything is still upserted to Qdrant."""
    return [c for c in chunks if c.metadata.get("diary", True)]


# ── Diary generation ──────────────────────────────────────────────────────────
def generate_diary_entry(date: str, chunks: list[Chunk]) -> str:
    """Use Gemma to write a human-readable diary entry from the day's chunks."""
    if not chunks:
        return f"# {date}\n\nNo activity recorded.\n"

    timeline = "\n".join(c.text for c in chunks)

    # Only include instructions about health data that is actually in the timeline
    kinds = {c.metadata.get("kind") for c in chunks}
    health_rules = []
    if "vitals" in kinds:
        health_rules.append("- For daily vitals (resting HR, HRV): mention briefly, especially if out of the ordinary. HRV is a proxy for recovery — low HRV after a hard workout or late night is worth noting.")
    if "workout" in kinds:
        health_rules.append("- For workouts: always mention. Include the type, duration, and calories if available.")
    health_rules.append(
        "- Open the entry with the sleep chunk — lead with total sleep and mention the stage breakdown (Deep, REM, Core) only if the numbers are interesting (e.g., unusually low deep sleep)."
        if "sleep" in kinds
        else "- Open the entry with the first meaningful activity of the day."
    )
    health_rules_text = "\n".join(health_rules)

    instructions = f"""You are writing a personal daily diary entry from automatically logged activity data.

Write in first person, past tense, in a natural and honest voice — like a real diary, not a report. Length should match the day: quiet days get 2 paragraphs, busy days get 4-5. Never pad or summarize vaguely just to hit a length target.

Rules:
- Plain text only. No markdown, no bullet points, no headers.
- No advice, editorializing, or filler phrases like "it was a productive day."
- The timeline is an event log with exact titles. Name the specific things — the matchup, the game, the video's subject, the project, the person — never just the app or the category.
- The test for every sentence: reading it in a year, it should say what the day was about, not which apps were open.
- Long unfocused stretches are part of the day — characterize them honestly, in proportion to the time they took.
- Follow the timeline chronologically and group related activity into natural blocks.
- Use 12-hour AM/PM time format, but only anchor specific times when they matter.
- For social activity: describe who you spent time with and how (texting, calls, in person) — don't list every individual message. Names are better than phone numbers.
- For coding/work, Claude Code, and Antigravity sessions: describe what was being built or fixed at a high level, in plain language. Do NOT reproduce commit messages verbatim.
{health_rules_text}
- Allocate paragraph space proportional to how much time was actually spent on each activity."""

    user_content = f"""TIMELINE:
{timeline}
TIMELINE END
"""

    response = ollama_client.chat(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": instructions},
            {"role": "user", "content": user_content},
        ],
        options={"num_ctx": LLM_NUM_CTX},
    )
    return f"# {date}\n\n{response['message']['content']}\n"


def write_diary(date: str, content: str):
    DIARY_DIR.mkdir(parents=True, exist_ok=True)
    path = DIARY_DIR / f"{date}.md"
    path.write_text(content, encoding="utf-8")
    log.info(f"Diary written: {path}")


# ── Main ETL run ──────────────────────────────────────────────────────────────
def run_etl(target_date: datetime | None = None):
    """
    Run the full ETL for a given date (defaults to yesterday,
    since the nightly job runs just after the 04:00 day boundary).
    """
    if target_date is None:
        date_env = os.getenv("ETL_DATE")
        target_date = (
            datetime.strptime(date_env, "%Y-%m-%d").replace(tzinfo=LOCAL_TZ)
            if date_env
            else datetime.now(LOCAL_TZ) - timedelta(days=1)
        )

    date_str = target_date.strftime("%Y-%m-%d")
    log.info(f"Starting ETL for {date_str}")

    ensure_collection()

    start, end = day_bounds(target_date)

    sources: list[DataSource] = [ActivityWatchSource(AW_BASE, LOCAL_TZ)]
    if GIT_REPOS_ROOT:
        sources.append(GitSource(GIT_REPOS_ROOT, LOCAL_TZ))
    if CLAUDE_TRANSCRIPTS:
        sources.append(ClaudeCodeSource(CLAUDE_TRANSCRIPTS, LOCAL_TZ, ollama_client, LLM_MODEL, LLM_NUM_CTX))
    if AGY_ROOT:
        sources.append(AgySource(AGY_ROOT, LOCAL_TZ, ollama_client, LLM_MODEL, LLM_NUM_CTX))

    try:
        from iOSbackup import iOSbackup as IOSBackup
        backup_info = find_backup()
        if backup_info:
            backuproot, udid = backup_info
            password = os.getenv("IPHONE_BACKUP_PASSWORD", "")
            backup = IOSBackup(udid=udid, cleartextpassword=password, backuproot=backuproot)
            log.info(f"iPhone backup found: {udid} at {backuproot}")
            sources.append(IPhoneHealthSource(backup, LOCAL_TZ))
            sources.append(IPhoneSocialSource(backup, LOCAL_TZ, SELF_PHONE))
        else:
            log.info("No iPhone backup found — skipping iPhone data.")
    except Exception as e:
        log.warning(f"iPhone ingestion failed, continuing without it: {e}")

    all_chunks: list[Chunk] = []
    source_failed = False
    for source in sources:
        try:
            all_chunks.extend(source.get_chunks(start, end))
            if getattr(source, "last_error", False):
                source_failed = True
        except Exception as exc:
            source_failed = True
            log.error(f"Source {type(source).__name__} failed: {exc}")

    all_chunks.sort(key=lambda c: c.window_start)

    if not all_chunks and source_failed:
        log.warning(f"Skipping overwrite for {date_str}: 0 chunks collected and at least one source failed.")
        return

    upsert_chunks(all_chunks, date_str)

    log.info("Generating diary entry...")
    diary_chunks = select_diary_chunks(all_chunks)
    log.info(f"{len(diary_chunks)} of {len(all_chunks)} chunks selected for diary.")
    diary_content = generate_diary_entry(date_str, diary_chunks)
    write_diary(date_str, diary_content)

    log.info(f"ETL complete for {date_str}. {len(all_chunks)} chunks processed.")


if __name__ == "__main__":
    run_etl()
