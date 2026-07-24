from pathlib import Path

import pytest

from caac_tender_crawler.cli import build_parser


def test_cli_accepts_days_scope() -> None:
    args = build_parser().parse_args(["crawl", "--days", "30"])
    assert args.days == 30
    assert args.limit is None


def test_cli_rejects_limit_and_days_together() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["crawl", "--limit", "100", "--days", "30"])


def test_sync_defaults_match_daily_plan() -> None:
    args = build_parser().parse_args(["sync"])
    assert args.bootstrap_days == 30
    assert args.overlap_days == 7
    assert args.db_path == Path("data") / "caac_tenders.sqlite3"
    assert args.output_dir == Path("output") / "daily"


def test_sync_all_defaults_to_all_manual_sources() -> None:
    args = build_parser().parse_args(["sync-all"])
    assert args.source == "all"
    assert args.caac_bootstrap_days == 30
    assert args.zhaobiao_bootstrap_days == 10
    assert args.bootstrap_days is None
    assert args.days is None
    assert args.overlap_days == 7
    assert args.relevance == Path("config") / "relevance.toml"

    recovery = build_parser().parse_args(["sync-all", "--source", "zhaobiao"])
    assert recovery.source == "zhaobiao"

    compatibility = build_parser().parse_args(
        ["sync-all", "--bootstrap-days", "14"]
    )
    assert compatibility.bootstrap_days == 14

    one_day = build_parser().parse_args(["sync-all", "--days", "1"])
    assert one_day.days == 1


def test_import_cache_and_export_commands_parse() -> None:
    imported = build_parser().parse_args(["import-cache"])
    assert imported.cache_path == Path("data") / "announcement_cache.jsonl"
    exported = build_parser().parse_args(["export", "--run-id", "12", "--format", "jsonl"])
    assert exported.run_id == 12
    assert exported.format == "jsonl"
