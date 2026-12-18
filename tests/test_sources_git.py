from datetime import datetime, timedelta
import subprocess

from blackbox.sources.git import GitSource
from blackbox.tz import UTC


def test_git_source_ingests_commits_as_point_events(tmp_path):
    repo = tmp_path / "myrepo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("hi", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=repo, check=True, capture_output=True)

    now = datetime.now(UTC)
    src = GitSource(str(tmp_path))
    res = src.ingest(now - timedelta(hours=1), now + timedelta(hours=1))
    assert not res.error
    assert len(res.events) == 1
    ev = res.events[0]
    assert ev["start"] == ev["end"]
    assert ev["kind"] == "commit"
    assert ev["identifier"] == "myrepo"
    assert ev["metadata"]["message"] == "initial commit"
    assert len(res.coverage) == 1
