from datetime import datetime
import logging
from pathlib import Path
import subprocess

from ..tz import UTC, parse_iso_ts
from .base import IngestResult

log = logging.getLogger(__name__)


class GitSource:
    name = "git"

    def __init__(self, repos_root: str):
        self._repos_root = Path(repos_root) if repos_root else None

    def ingest(self, start: datetime, end: datetime) -> IngestResult:
        if not self._repos_root or not self._repos_root.is_dir():
            return IngestResult(events=[], coverage=[], error=False)

        repos = self._find_repos()
        events: list[dict] = []
        had_error = False
        for repo in repos:
            try:
                events.extend(self._fetch_commits(repo, start, end))
            except Exception as exc:
                had_error = True
                log.error("git error in %s: %s", repo.name, exc)

        coverage = [(start, end)] if (not had_error and end > start) else []
        return IngestResult(events=events, coverage=coverage, error=had_error)

    def _find_repos(self) -> list[Path]:
        repos: list[Path] = []
        for candidate in sorted(self._repos_root.iterdir()):
            if candidate.is_dir() and (candidate / ".git").exists():
                repos.append(candidate)
        return repos

    def _fetch_commits(self, repo: Path, start: datetime, end: datetime) -> list[dict]:
        result = subprocess.run(
            [
                "git",
                "log",
                f"--after={start.isoformat()}",
                f"--before={end.isoformat()}",
                "--all",
                "--format=%H\x1f%ai\x1f%an\x1f%s",
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())

        events: list[dict] = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("\x1f", 3)
            if len(parts) != 4:
                continue
            sha, ts_str, author, subject = parts
            ts = parse_iso_ts(ts_str)
            if not ts:
                continue
            ts_utc = ts.astimezone(UTC)
            if not (start <= ts_utc < end):
                continue
            events.append({
                "start": ts_utc,
                "end": ts_utc,
                "kind": "commit",
                "identifier": repo.name,
                "metadata": {
                    "sha": sha,
                    "author": author,
                    "message": subject,
                    "repo_name": repo.name,
                    "repo_path": str(repo),
                },
                "fts_text": f"{repo.name}: {subject} ({author})",
            })
        return events
