from datetime import datetime
import json

from blackbox.sources.claude_code import ClaudeCodeSource
from blackbox.tz import UTC


def test_claude_code_skips_subagents_and_uses_summarizer(tmp_path):
    proj = tmp_path / "C--Users-test-Blackbox"
    proj.mkdir()
    sub = proj / "subagents"
    sub.mkdir()

    s_file = proj / "sess1.jsonl"
    s_file.write_text(
        "\n".join([
            json.dumps({"type": "user", "timestamp": "2026-07-01T15:00:00Z", "cwd": "C:\\Users\\test\\Blackbox", "message": {"content": "Refactor db"}}),
            json.dumps({"type": "assistant", "timestamp": "2026-07-01T15:20:00Z", "message": {"content": [{"type": "text", "text": "Done refactoring."}]}}),
        ]),
        encoding="utf-8",
    )
    (sub / "sub1.jsonl").write_text(
        json.dumps({"type": "user", "timestamp": "2026-07-01T15:05:00Z", "message": {"content": "subagent"}}),
        encoding="utf-8",
    )

    src = ClaudeCodeSource(str(tmp_path), summarizer=lambda txt: "Refactored SQLite schema.")
    res = src.ingest(datetime(2026, 7, 1, 4, 0, tzinfo=UTC), datetime(2026, 7, 2, 4, 0, tzinfo=UTC))
    assert not res.error
    assert len(res.events) == 1
    ev = res.events[0]
    assert ev["identifier"] == "Blackbox"
    assert ev["kind"] == "ai_session"
    assert ev["metadata"]["summary"] == "Refactored SQLite schema."
    assert len(res.coverage) == 1
