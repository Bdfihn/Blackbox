from datetime import datetime
import json
import sqlite3

from blackbox.sources.agy import AgySource
from blackbox.tz import UTC


def test_agy_source_reads_transcript_and_skips_subagents(tmp_path):
    brain = tmp_path / "brain"
    conv = brain / "conv-1" / ".system_generated" / "logs"
    conv.mkdir(parents=True)
    sub = brain / "sub-1" / ".system_generated" / "logs"
    sub.mkdir(parents=True)

    db = sqlite3.connect(tmp_path / "conversation_summaries.db")
    db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT, nesting_depth INTEGER, parent_conversation_id TEXT)")
    db.execute("INSERT INTO conversation_summaries VALUES ('conv-1', '[\"file:///C:/Code/Blackbox\"]', 0, NULL)")
    db.execute("INSERT INTO conversation_summaries VALUES ('sub-1', '[\"file:///C:/Code/Blackbox\"]', 1, 'conv-1')")
    db.commit()
    db.close()

    (conv / "transcript.jsonl").write_text(
        "\n".join([
            json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-07-01T16:00:00Z", "content": "<USER_REQUEST>Build API</USER_REQUEST>"}),
            json.dumps({"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": "2026-07-01T16:30:00Z", "content": "Built FastAPI server."}),
        ]),
        encoding="utf-8",
    )
    (sub / "transcript.jsonl").write_text(
        json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-07-01T16:05:00Z", "content": "sub"}),
        encoding="utf-8",
    )

    src = AgySource(str(tmp_path), summarizer=lambda t: "Built FastAPI server.")
    res = src.ingest(datetime(2026, 7, 1, 4, 0, tzinfo=UTC), datetime(2026, 7, 2, 4, 0, tzinfo=UTC))
    assert not res.error
    assert len(res.events) == 1
    assert res.events[0]["identifier"] == "Blackbox"
    assert res.events[0]["metadata"]["summary"] == "Built FastAPI server."
