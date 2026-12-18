from datetime import datetime, timedelta

from blackbox.db import replace_window
from blackbox.pipeline import Pipeline
from blackbox.subjects import ensure_subject, upsert_alias
from blackbox.summary import stream_summary
from blackbox.tz import UTC


class _RecordingClient:
    def __init__(self):
        self.prompts: list[str] = []

    def chat(self, model, messages, stream=False, options=None):
        self.prompts.append(messages[-1]["content"])
        return iter([{"message": {"content": "You played a lot."}}])


def _seed(db_conn, test_config):
    with db_conn:
        upsert_alias(db_conn, "Game.exe", ensure_subject(db_conn, "Game", "game", "gaming"), "rule")
    t0 = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    replace_window(
        db_conn, "activitywatch", t0, t0 + timedelta(hours=4),
        [{"start": t0, "end": t0 + timedelta(hours=2, minutes=30), "kind": "window", "identifier": "Game.exe", "metadata": {}}],
        [(t0, t0 + timedelta(hours=4))], test_config.tz, 4,
    )
    Pipeline(test_config, llm=None).build_stale()


def test_summary_prompt_carries_code_computed_figures_and_unknowns(db_conn, test_config):
    _seed(db_conn, test_config)
    client = _RecordingClient()

    events = list(stream_summary(test_config, client, "2026-07-01", "2026-07-02"))

    facts = events[0]
    assert facts["type"] == "facts"
    prompt = client.prompts[0]
    assert "Game: 2h 30m" in prompt
    assert "gaming: 2h 30m" in prompt
    assert "Thu Jul 02; PC not tracked; sleep not tracked" in prompt
    assert "not enough history" in prompt
    assert "".join(e["text"] for e in events if e["type"] == "token") == "You played a lot."


def test_empty_range_is_said_plainly_without_calling_the_model(db_conn, test_config):
    client = _RecordingClient()
    events = list(stream_summary(test_config, client, "2026-07-01", "2026-07-07"))
    assert client.prompts == []
    assert "Nothing was recorded" in "".join(e["text"] for e in events if e["type"] == "token")
