from datetime import datetime, timedelta

from blackbox.db import replace_window
from blackbox.subjects import ensure_subject, upsert_alias
from blackbox.activities import rebuild_day_activities
from blackbox.pipeline import Pipeline
from blackbox.tz import UTC


def test_activities_keep_brief_interruption_and_split_sustained_switch(db_conn, test_config):
    tz = test_config.tz
    with db_conn:
        code_id = ensure_subject(db_conn, "VS Code", "app", "coding")
        discord_id = ensure_subject(db_conn, "Discord", "app", "communication")
        elden_id = ensure_subject(db_conn, "Elden Ring", "game", "gaming")
        upsert_alias(db_conn, "Code.exe", code_id, "rule")
        upsert_alias(db_conn, "Discord.exe", discord_id, "rule")
        upsert_alias(db_conn, "EldenRing.exe", elden_id, "rule")

    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    events = [
        {"start": t0, "end": t0 + timedelta(minutes=25), "kind": "window", "identifier": "Code.exe", "metadata": {}},
        {"start": t0 + timedelta(minutes=25), "end": t0 + timedelta(minutes=26), "kind": "window", "identifier": "Discord.exe", "metadata": {}},
        {"start": t0 + timedelta(minutes=26), "end": t0 + timedelta(minutes=45), "kind": "window", "identifier": "Code.exe", "metadata": {}},
        {"start": t0 + timedelta(minutes=45), "end": t0 + timedelta(minutes=75), "kind": "window", "identifier": "EldenRing.exe", "metadata": {}},
    ]
    replace_window(db_conn, "activitywatch", t0, t0 + timedelta(hours=2), events, [(t0, t0 + timedelta(hours=2))], tz, 4)

    rebuild_day_activities(db_conn, "2026-07-01", tz, 4)
    acts = db_conn.execute("SELECT * FROM v_activities WHERE logical_day = '2026-07-01' ORDER BY start").fetchall()
    assert len(acts) == 2
    assert acts[0]["main_subject"] == "VS Code"
    assert acts[0]["focused_secs"] == 2700.0
    assert acts[1]["main_subject"] == "Elden Ring"
    assert acts[1]["focused_secs"] == 1800.0

    with db_conn:
        db_conn.execute("UPDATE activities SET title = 'Custom coding work', title_source = 'user' WHERE id = ?", (acts[0]["id"],))

    rebuild_day_activities(db_conn, "2026-07-01", tz, 4)
    acts_after = db_conn.execute("SELECT * FROM v_activities WHERE logical_day = '2026-07-01' ORDER BY start").fetchall()
    assert acts_after[0]["title"] == "Custom coding work"
    assert acts_after[0]["title_source"] == "user"


def test_sleep_crossing_the_day_boundary_is_one_activity_on_the_wake_day(db_conn, test_config):
    tz = test_config.tz
    with db_conn:
        sleep_id = ensure_subject(db_conn, "Sleep", "sleep", "sleep")
        upsert_alias(db_conn, "apple_health_sleep", sleep_id, "rule")

    s1 = datetime(2026, 7, 2, 6, 0, tzinfo=UTC)
    s2 = datetime(2026, 7, 2, 9, 0, tzinfo=UTC)
    s3 = datetime(2026, 7, 2, 13, 30, tzinfo=UTC)
    events = [
        {"start": s1, "end": s2, "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "core"}},
        {"start": s2, "end": s3, "kind": "sleep", "identifier": "apple_health_sleep", "metadata": {"stage": "rem"}},
    ]
    replace_window(db_conn, "iphone_health", s1, s3, events, [(s1, s3)], tz, 4)

    rebuild_day_activities(db_conn, "2026-07-01", tz, 4)
    rebuild_day_activities(db_conn, "2026-07-02", tz, 4)

    day1 = db_conn.execute("SELECT * FROM v_activities WHERE logical_day = '2026-07-01' AND category = 'sleep'").fetchall()
    day2 = db_conn.execute("SELECT * FROM v_activities WHERE logical_day = '2026-07-02' AND category = 'sleep'").fetchall()
    assert len(day1) == 0
    assert len(day2) == 1
    assert day2[0]["focused_secs"] == 27000.0


class _RecordingLLM:
    def __init__(self, conn):
        self.conn = conn
        self.activities_when_classifying: list[int] = []

    def classify_identifier(self, identifier, sources, sample_titles, existing_subjects):
        self.activities_when_classifying.append(self.conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0])
        return {"name": "VS Code", "type": "app", "category": "coding", "confidence": 0.9}

    def title_activity(self, context):
        return "Editing db.py"


def test_activities_exist_before_slow_llm_resolution_and_titles_survive_rebuilds(db_conn, test_config):
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    replace_window(
        db_conn, "activitywatch", t0, t0 + timedelta(hours=1),
        [{"start": t0, "end": t0 + timedelta(minutes=40), "kind": "window", "identifier": "Code.exe", "metadata": {"title": "db.py"}}],
        [(t0, t0 + timedelta(hours=1))], test_config.tz, 4,
    )
    llm = _RecordingLLM(db_conn)
    pipeline = Pipeline(test_config, llm=llm)

    pipeline.build_days(["2026-07-01"])
    assert llm.activities_when_classifying == [1]
    row = db_conn.execute("SELECT main_subject, title, title_source FROM v_activities").fetchone()
    assert (row["main_subject"], row["title"], row["title_source"]) == ("VS Code", "Editing db.py", "llm")

    llm.title_activity = lambda context: (_ for _ in ()).throw(AssertionError("unchanged activity was re-titled"))
    pipeline.build_days(["2026-07-01"])
    assert db_conn.execute("SELECT title FROM activities").fetchone()["title"] == "Editing db.py"


def test_a_day_ingested_but_never_built_is_built_on_the_next_pass(db_conn, test_config, monkeypatch):
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    replace_window(
        db_conn, "activitywatch", t0, t0 + timedelta(hours=1),
        [{"start": t0, "end": t0 + timedelta(minutes=40), "kind": "window", "identifier": "Code.exe", "metadata": {}}],
        [(t0, t0 + timedelta(hours=1))], test_config.tz, 4,
    )
    assert db_conn.execute("SELECT logical_day FROM stale_days").fetchall()[0][0] == "2026-07-01"

    pipeline = Pipeline(test_config, llm=_RecordingLLM(db_conn))
    monkeypatch.setattr(pipeline, "_build_sources", lambda only=None: [])
    pipeline.run_incremental()

    assert db_conn.execute("SELECT COUNT(*) FROM activities WHERE logical_day = '2026-07-01'").fetchone()[0] == 1
    assert db_conn.execute("SELECT COUNT(*) FROM stale_days").fetchone()[0] == 0


def test_titles_that_failed_while_the_model_was_down_are_retried_on_later_passes(db_conn, test_config, monkeypatch):
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    replace_window(
        db_conn, "activitywatch", t0, t0 + timedelta(hours=1),
        [{"start": t0, "end": t0 + timedelta(minutes=40), "kind": "window", "identifier": "Code.exe", "metadata": {"title": "db.py"}}],
        [(t0, t0 + timedelta(hours=1))], test_config.tz, 4,
    )
    llm = _RecordingLLM(db_conn)
    llm.title_activity = lambda context: None
    pipeline = Pipeline(test_config, llm=llm)
    monkeypatch.setattr(pipeline, "_build_sources", lambda only=None: [])
    pipeline.run_incremental()
    assert db_conn.execute("SELECT title_source FROM activities").fetchone()[0] == "pending"

    llm.title_activity = lambda context: "Editing db.py"
    pipeline.run_incremental()
    row = db_conn.execute("SELECT title, title_source FROM activities").fetchone()
    assert (row["title"], row["title_source"]) == ("Editing db.py", "llm")


def test_the_activity_still_in_progress_is_not_titled_until_it_settles(db_conn):
    from blackbox.activities import title_pending_activities
    from blackbox.tz import format_utc

    now = datetime.now(UTC)
    with db_conn:
        for name, end in [("ongoing", now), ("finished", now - timedelta(hours=1))]:
            db_conn.execute(
                "INSERT INTO activities (start, end, logical_day, category, title, title_source) VALUES (?, ?, ?, 'coding', ?, 'pending')",
                (format_utc(end - timedelta(minutes=30)), format_utc(end), now.date().isoformat(), name),
            )

    class _LLM:
        def title_activity(self, context):
            return "Titled"

    assert title_pending_activities(db_conn, _LLM()) == 1
    pending = [r[0] for r in db_conn.execute("SELECT title FROM activities WHERE title_source = 'pending'")]
    assert pending == ["ongoing"]


def test_an_activity_keeps_its_id_when_its_day_is_rebuilt(db_conn, test_config):
    tz = test_config.tz
    with db_conn:
        code_id = ensure_subject(db_conn, "VS Code", "app", "coding")
        upsert_alias(db_conn, "Code.exe", code_id, "rule")
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    window = (t0, t0 + timedelta(hours=2))

    def ingest(minutes):
        replace_window(
            db_conn, "activitywatch", *window,
            [{"start": t0, "end": t0 + timedelta(minutes=minutes), "kind": "window", "identifier": "Code.exe", "metadata": {}}],
            [window], tz, 4,
        )
        rebuild_day_activities(db_conn, "2026-07-01", tz, 4)
        return [r[0] for r in db_conn.execute("SELECT id FROM activities WHERE logical_day = '2026-07-01'")]

    first = ingest(30)
    with db_conn:
        db_conn.execute(
            "INSERT INTO activities (start, end, logical_day, category, title, title_source) "
            "VALUES ('2026-07-02T15:00:00Z', '2026-07-02T16:00:00Z', '2026-07-02', 'coding', 'Later', 'user')"
        )
    assert ingest(45) == first


def test_title_accepts_plain_text_when_the_model_ignores_json(test_config):
    from blackbox.llm import OllamaGateway

    class _Client:
        def __init__(self, content):
            self.content = content

        def chat(self, **kwargs):
            return {"message": {"content": self.content}}

    gateway = OllamaGateway(test_config)
    for content, expected in [
        ('{"title": "League of Legends ranked grind"}', "League of Legends ranked grind"),
        ("League of Legends client session", "League of Legends client session"),
        ("", None),
    ]:
        gateway._client = _Client(content)
        assert gateway.title_activity({"main_subject": "League of Legends"}) == expected


def test_your_time_is_the_window_in_front_and_agent_sessions_never_add_to_it(db_conn, test_config):
    import json
    from blackbox.activities import get_activity_detail, title_pending_activities

    tz = test_config.tz
    with db_conn:
        term = ensure_subject(db_conn, "Windows Terminal", "app", "coding")
        game = ensure_subject(db_conn, "Detroit: Become Human", "game", "gaming")
        blackbox = ensure_subject(db_conn, "Blackbox", "project", "coding")
        other = ensure_subject(db_conn, "Other Repo", "project", "coding")
        upsert_alias(db_conn, "WindowsTerminal.exe", term, "rule")
        upsert_alias(db_conn, "Detroit.exe", game, "rule")
        upsert_alias(db_conn, "Blackbox", blackbox, "rule")
        upsert_alias(db_conn, "OtherRepo", other, "rule")

    t0 = datetime(2026, 7, 3, 15, 0, tzinfo=UTC)
    m = lambda n: t0 + timedelta(minutes=n)
    window = lambda a, b, ident, title: {"start": m(a), "end": m(b), "kind": "window", "identifier": ident, "metadata": {"title": title}}
    replace_window(db_conn, "activitywatch", m(0), m(80), [
        window(0, 10, "WindowsTerminal.exe", "claude"),
        window(10, 50, "Detroit.exe", "Detroit"),
        window(50, 55, "WindowsTerminal.exe", "claude"),
    ], [(m(0), m(80))], tz, 4)
    session = lambda a, b, ident: {"start": m(a), "end": m(b), "kind": "ai_session", "identifier": ident, "metadata": {"summary": f"refactored {ident}"}}
    replace_window(db_conn, "claude_code", m(0), m(120), [
        session(0, 60, "Blackbox"),
        session(40, 70, "OtherRepo"),
        session(90, 100, "Blackbox"),
    ], [(m(0), m(120))], tz, 4)

    subjects = [r["subject"] for r in db_conn.execute("SELECT subject FROM v_events WHERE kind = 'window' ORDER BY start")]
    assert subjects == ["Windows Terminal", "Detroit: Become Human", "Windows Terminal"]

    rebuild_day_activities(db_conn, "2026-07-03", tz, 4)
    acts = db_conn.execute("SELECT * FROM v_activities WHERE logical_day = '2026-07-03' ORDER BY start").fetchall()
    for act in acts:
        side = sum(s["duration_secs"] for s in json.loads(act["side_subjects"]))
        assert side <= act["focused_secs"]
    assert sum(a["focused_secs"] for a in acts) == (55 + 10) * 60

    for act in acts:
        detail = get_activity_detail(db_conn, act["id"])
        counted = sum(ev["counted_secs"] for ev in detail["events"])
        assert abs(counted - act["focused_secs"]) < 1

    contexts = []

    class _TitleLLM:
        def title_activity(self, context):
            contexts.append(context)
            return "titled"

    title_pending_activities(db_conn, _TitleLLM())
    assert any(c["ai_summaries"] for c in contexts if c["category"] == "coding")
    assert not any(c["ai_summaries"] for c in contexts if c["category"] != "coding")


def test_the_model_runs_once_at_startup_and_catches_up_on_what_the_day_left_behind(db_conn, test_config, tmp_path, monkeypatch):
    import dataclasses
    import json

    from blackbox.config import SourceConfig

    transcripts = tmp_path / "transcripts" / "C--Users-test-Blackbox"
    transcripts.mkdir(parents=True)
    now = datetime.now(UTC).replace(microsecond=0)
    s, e = now - timedelta(hours=3), now - timedelta(hours=2)
    (transcripts / "sess1.jsonl").write_text(
        "\n".join([
            json.dumps({"type": "user", "timestamp": s.strftime("%Y-%m-%dT%H:%M:%SZ"), "cwd": "C:\\Users\\test\\Blackbox", "message": {"content": "Refactor db"}}),
            json.dumps({"type": "assistant", "timestamp": e.strftime("%Y-%m-%dT%H:%M:%SZ"), "message": {"content": [{"type": "text", "text": "Done."}]}}),
        ]),
        encoding="utf-8",
    )
    cfg = dataclasses.replace(test_config, claude_code=SourceConfig(transcripts_root=str(tmp_path / "transcripts")))
    replace_window(
        db_conn, "claude_code", s, e + timedelta(seconds=1),
        [{"start": s, "end": e, "kind": "ai_session", "identifier": "Blackbox",
          "metadata": {"session_uuid": "sess1", "summary": "Claude Code session in Blackbox (1h, 2 messages)."},
          "fts_text": "Claude Code Blackbox: fallback"}],
        [(s, e + timedelta(seconds=1))], cfg.tz, 4,
    )

    calls: list[str] = []

    class _LLM:
        def wait_until_ready(self):
            return True

        def summarize_session(self, transcript):
            calls.append("summarize")
            return "Refactored the database layer."

        def classify_identifier(self, *args):
            calls.append("classify")
            return {"name": "VS Code", "type": "app", "category": "coding", "confidence": 0.9}

        def title_activity(self, context):
            calls.append("title")
            return "Titled"

    pipeline = Pipeline(cfg, llm=_LLM())
    monkeypatch.setattr(pipeline, "_build_sources", lambda only=None, real=pipeline._build_sources: [
        src for src in real(only) if src.name in {"claude_code", "agy"}
    ])
    pipeline.startup_pass()

    meta = json.loads(db_conn.execute("SELECT metadata FROM events WHERE source = 'claude_code'").fetchone()[0])
    assert meta["summary"] == "Refactored the database layer."
    assert db_conn.execute("SELECT body FROM fts_search WHERE doc_type = 'event'").fetchone()[0] == "Claude Code Blackbox: Refactored the database layer."
    assert "summarize" in calls

    calls.clear()
    t0 = now - timedelta(hours=1)
    replace_window(
        db_conn, "activitywatch", t0, now,
        [{"start": t0, "end": t0 + timedelta(minutes=20), "kind": "window", "identifier": "Code.exe", "metadata": {"title": "db.py"}}],
        [(t0, now)], cfg.tz, 4,
    )
    (transcripts / "sess2.jsonl").write_text(
        "\n".join([
            json.dumps({"type": "user", "timestamp": (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"), "cwd": "C:\\Users\\test\\Blackbox", "message": {"content": "More"}}),
            json.dumps({"type": "assistant", "timestamp": (now - timedelta(minutes=29)).strftime("%Y-%m-%dT%H:%M:%SZ"), "message": {"content": [{"type": "text", "text": "Ok."}]}}),
        ]),
        encoding="utf-8",
    )
    pipeline.run_incremental()
    assert calls == []
    assert db_conn.execute("SELECT COUNT(*) FROM activities WHERE title_source = 'pending'").fetchone()[0] >= 1


def test_iphone_backup_is_only_opened_when_a_newer_one_appears(db_conn, test_config, tmp_path, monkeypatch):
    import dataclasses
    import os
    import sys
    import types

    manifest = tmp_path / "backups" / "UDID" / "Manifest.db"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"")
    backup_time = datetime.now(UTC) - timedelta(hours=2)
    os.utime(manifest, (backup_time.timestamp(), backup_time.timestamp()))

    opened = []

    class _Backup:
        def __init__(self, **kwargs):
            opened.append(kwargs["udid"])

        def getFileDecryptedCopy(self, **kwargs):
            return None

    monkeypatch.setitem(sys.modules, "iOSbackup", types.SimpleNamespace(iOSbackup=_Backup))
    cfg = dataclasses.replace(test_config, iphone=dataclasses.replace(test_config.iphone, backup_paths=(str(tmp_path / "backups"),)))
    for source in ("iphone_health", "iphone_social"):
        replace_window(db_conn, source, backup_time - timedelta(days=1), backup_time, [], [(backup_time - timedelta(days=1), backup_time)], cfg.tz, 4)

    pipeline = Pipeline(cfg, llm=_RecordingLLM(db_conn))
    pipeline.run_incremental({"iphone_health", "iphone_social"})
    assert opened == []

    newer = backup_time + timedelta(hours=1)
    os.utime(manifest, (newer.timestamp(), newer.timestamp()))
    pipeline.run_incremental({"iphone_health", "iphone_social"})
    assert opened == ["UDID"]


def test_a_new_phone_backup_is_read_once_it_settles_and_a_failed_one_is_not_retried_every_poll(db_conn, test_config, tmp_path, monkeypatch):
    import dataclasses
    import os

    from blackbox.config import SourceConfig
    from blackbox.pipeline import IPHONE_SOURCES

    manifest = tmp_path / "backup" / "device" / "Manifest.db"
    manifest.parent.mkdir(parents=True)
    manifest.touch()
    cfg = dataclasses.replace(
        test_config, iphone=SourceConfig(backup_paths=(str(tmp_path / "backup"),), poll_interval_seconds=900)
    )
    pipeline = Pipeline(cfg, llm=object())
    runs = []
    monkeypatch.setattr(pipeline, "run_incremental", runs.append)

    def finished(seconds_ago):
        ts = (datetime.now(UTC) - timedelta(seconds=seconds_ago)).timestamp()
        os.utime(manifest, (ts, ts))

    finished(5)
    pipeline.poll_phone()
    assert runs == []

    finished(500)
    pipeline.poll_phone()
    pipeline.poll_phone()
    assert runs == [IPHONE_SOURCES]

    finished(90)
    pipeline.poll_phone()
    assert len(runs) == 2

    tried_ts, tried_at = pipeline._phone_attempt
    pipeline._phone_attempt = (tried_ts, tried_at - timedelta(seconds=901))
    pipeline.poll_phone()
    assert len(runs) == 3
