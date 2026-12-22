from dataclasses import dataclass, field, replace
import os
from pathlib import Path
import tomllib
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class SourceConfig:
    poll_interval_seconds: int = 300
    url: str = ""
    repos_root: str = ""
    transcripts_root: str = ""
    root: str = ""
    backup_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class OllamaModels:
    summarize: str = "gemma4:e4b"
    classify: str = "gemma4:e4b"
    title: str = "gemma4:e4b"
    ask: str = "gemma4:e4b"


@dataclass(frozen=True)
class AppConfig:
    timezone: str = "America/Chicago"
    day_boundary_hour: int = 4
    initial_lookback_days: int = 7
    db_path: Path = Path("/data/blackbox.db")
    static_dir: Path = Path("/app/static")
    backup_dir: Path | None = None
    ollama_host: str = "http://host.docker.internal:11434"
    ollama_num_ctx: int = 32768
    models: OllamaModels = field(default_factory=OllamaModels)
    activitywatch: SourceConfig = field(default_factory=SourceConfig)
    git: SourceConfig = field(default_factory=SourceConfig)
    claude_code: SourceConfig = field(default_factory=SourceConfig)
    agy: SourceConfig = field(default_factory=SourceConfig)
    iphone: SourceConfig = field(default_factory=SourceConfig)
    iphone_backup_password: str = ""
    self_phone: str = ""

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def photos_dir(self) -> Path:
        return Path(self.db_path).parent / "photos"


def load_config(config_path: str | Path | None = None) -> AppConfig:
    path = Path(config_path or os.getenv("BLACKBOX_CONFIG", "/app/config.toml"))
    raw: dict = {}
    if path.is_file():
        with path.open("rb") as f:
            raw = tomllib.load(f)

    sources = raw.get("sources", {})
    aw_raw = sources.get("activitywatch", {})
    git_raw = sources.get("git", {})
    cc_raw = sources.get("claude_code", {})
    agy_raw = sources.get("agy", {})
    iphone_raw = sources.get("iphone", {})
    ollama_raw = raw.get("ollama", {})
    models_raw = ollama_raw.get("models", {})
    storage_raw = raw.get("storage", {})

    db_path = Path(os.getenv("BLACKBOX_DB_PATH") or storage_raw.get("db_path", "/data/blackbox.db"))
    static_dir = Path(os.getenv("BLACKBOX_STATIC_DIR") or storage_raw.get("static_dir", "/app/static"))

    backup_paths = tuple(
        p for p in (
            iphone_raw.get("backup_paths")
            or [os.getenv("IPHONE_BACKUP_PATH", "/app/iphone_backup")]
        )
        if p
    )

    return AppConfig(
        timezone=os.getenv("TIMEZONE") or raw.get("timezone", "America/Chicago"),
        day_boundary_hour=int(raw.get("day_boundary_hour", 4)),
        initial_lookback_days=int(raw.get("initial_lookback_days", 7)),
        db_path=db_path,
        static_dir=static_dir,
        backup_dir=Path(storage_raw["backup_dir"]) if storage_raw.get("backup_dir") else None,
        ollama_host=os.getenv("OLLAMA_HOST_URL") or ollama_raw.get("host", "http://host.docker.internal:11434"),
        ollama_num_ctx=int(ollama_raw.get("num_ctx", 32768)),
        models=OllamaModels(
            summarize=models_raw.get("summarize", "gemma4:e4b"),
            classify=models_raw.get("classify", "gemma4:e4b"),
            title=models_raw.get("title", "gemma4:e4b"),
            ask=models_raw.get("ask", "gemma4:e4b"),
        ),
        activitywatch=SourceConfig(
            url=aw_raw.get("url", "http://host.docker.internal:5600/api/0"),
            poll_interval_seconds=int(aw_raw.get("poll_interval_seconds", 300)),
        ),
        git=SourceConfig(
            repos_root=git_raw.get("repos_root", "/app/git_repos"),
            poll_interval_seconds=int(git_raw.get("poll_interval_seconds", 300)),
        ),
        claude_code=SourceConfig(
            transcripts_root=cc_raw.get("transcripts_root", "/app/claude_transcripts"),
            poll_interval_seconds=int(cc_raw.get("poll_interval_seconds", 300)),
        ),
        agy=SourceConfig(
            root=agy_raw.get("root", "/app/agy"),
            poll_interval_seconds=int(agy_raw.get("poll_interval_seconds", 300)),
        ),
        iphone=SourceConfig(
            backup_paths=backup_paths,
            poll_interval_seconds=int(iphone_raw.get("poll_interval_seconds", 900)),
        ),
        iphone_backup_password=os.getenv("IPHONE_BACKUP_PASSWORD", ""),
        self_phone=os.getenv("SELF_PHONE", ""),
    )


MODEL_ROLES = ("title", "ask", "classify", "summarize")


def with_overrides(cfg: AppConfig, values: dict[str, str]) -> AppConfig:
    models = replace(cfg.models, **{role: values[f"models.{role}"] for role in MODEL_ROLES if values.get(f"models.{role}")})
    hour = int(values["day_boundary_hour"]) if "day_boundary_hour" in values else cfg.day_boundary_hour
    return replace(cfg, day_boundary_hour=hour, models=models)
