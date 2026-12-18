import os
import pytest

from blackbox.config import AppConfig, OllamaModels, SourceConfig
from blackbox.db import connect_rw, init_db

os.environ["BLACKBOX_DISABLE_SCHEDULER"] = "1"


@pytest.fixture
def test_config(tmp_path):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html><body>Blackbox</body></html>", encoding="utf-8")
    return AppConfig(
        timezone="America/Chicago",
        day_boundary_hour=4,
        initial_lookback_days=7,
        db_path=tmp_path / "blackbox.db",
        diary_dir=tmp_path / "diary",
        static_dir=static_dir,
        models=OllamaModels(),
        activitywatch=SourceConfig(),
        git=SourceConfig(),
        claude_code=SourceConfig(),
        agy=SourceConfig(),
        iphone=SourceConfig(),
    )


@pytest.fixture
def db_conn(test_config):
    conn = connect_rw(test_config.db_path)
    init_db(conn, test_config.tz, test_config.day_boundary_hour)
    yield conn
    conn.close()
