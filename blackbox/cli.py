import argparse
from datetime import date, datetime, timedelta
import logging

from .config import load_config
from .db import connect_rw, init_db
from .llm import OllamaGateway
from .scheduler import PipelineRunner
from .tz import UTC, logical_day_for_dt


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="blackbox")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest")
    p_ingest.add_argument("--date", help="Logical day YYYY-MM-DD (defaults to yesterday)")

    p_rebuild = sub.add_parser("rebuild")
    p_rebuild.add_argument("--date", help="Logical day YYYY-MM-DD (defaults to yesterday)")
    p_rebuild.add_argument("--diary", action="store_true")

    args = parser.parse_args(argv)
    cfg = load_config()
    conn = connect_rw(cfg.db_path)
    try:
        init_db(conn, cfg.tz, cfg.day_boundary_hour)
    finally:
        conn.close()

    runner = PipelineRunner(cfg, llm=OllamaGateway(cfg))
    today_str = logical_day_for_dt(datetime.now(UTC), cfg.tz, cfg.day_boundary_hour)
    default_day = (date.fromisoformat(today_str) - timedelta(days=1)).isoformat()
    target_day = date.fromisoformat(args.date).isoformat() if args.date else default_day

    if args.command == "ingest":
        touched = runner.ingest_day(target_day)
        print(f"Ingested {target_day}; touched days: {', '.join(touched)}")
        return 0

    if args.command == "rebuild":
        ids = runner.rebuild_day(target_day, write_diaries=args.diary)
        print(f"Rebuilt {len(ids)} segments for {target_day}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
