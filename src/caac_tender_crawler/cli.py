from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import (
    KeywordConfigError,
    RelevanceConfigError,
    load_keyword_rules,
    load_relevance_rules,
)
from .crawler import crawl
from .exporters import ExcelExportError, export_excel, export_jsonl
from .http_client import CaacClient, CaacRequestError
from .sqlite_storage import SQLiteStore
from .storage import atomic_write_json
from .sync_service import (
    SyncAlreadyRunningError,
    import_jsonl_cache,
    process_lock,
    run_batch,
    sync_to_database,
)
from .zhaobiao import (
    ZhaobiaoBrowserClient,
    ZhaobiaoError,
    sync_zhaobiao_to_database,
)


LOGGER = logging.getLogger("caac_tender_crawler")
CHINA_TZ = ZoneInfo("Asia/Shanghai")


def _positive_limit(value: str) -> int:
    parsed = int(value)
    if not 1 <= parsed <= 500:
        raise argparse.ArgumentTypeError("必须在 1 到 500 之间")
    return parsed


def _positive_days(value: str) -> int:
    parsed = int(value)
    if not 1 <= parsed <= 365:
        raise argparse.ArgumentTypeError("必须在 1 到 365 之间")
    return parsed


def _non_negative_float(value: str) -> float:
    parsed = float(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("不能小于 0")
    return parsed


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="民航招标公告关键词爬虫")
    subparsers = parser.add_subparsers(dest="command", required=True)
    crawl_parser = subparsers.add_parser("crawl", help="抓取并导出关键词匹配结果")
    scope_group = crawl_parser.add_mutually_exclusive_group()
    scope_group.add_argument("--limit", type=_positive_limit, help="检查最新公告数；未指定范围时默认 100")
    scope_group.add_argument("--days", type=_positive_days, help="抓取最近指定天数内的全部公告，例如 30")
    crawl_parser.add_argument(
        "--keywords",
        type=Path,
        default=Path("config/keywords.toml"),
        help="关键词 TOML 配置",
    )
    crawl_parser.add_argument("--output-dir", type=Path, default=Path("output"), help="结果目录")
    crawl_parser.add_argument(
        "--cache-path",
        type=Path,
        default=Path("data/announcement_cache.jsonl"),
        help="详情缓存路径",
    )
    crawl_parser.add_argument(
        "--checkpoint-path",
        type=Path,
        default=Path("data/checkpoint.json"),
        help="检查点路径",
    )
    crawl_parser.add_argument("--delay", type=_non_negative_float, default=1.0, help="请求最小间隔秒数")
    crawl_parser.add_argument("--timeout", type=_positive_float, default=60.0, help="单请求超时秒数")
    crawl_parser.add_argument("--refresh-existing", action="store_true", help="忽略缓存并刷新已有详情")
    crawl_parser.add_argument("--node-bin", help="Node.js 可执行文件路径")
    crawl_parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )

    import_parser = subparsers.add_parser(
        "import-cache", help="把现有 JSONL 详情缓存幂等迁移到 SQLite"
    )
    import_parser.add_argument(
        "--cache-path", type=Path, default=Path("data/announcement_cache.jsonl")
    )
    import_parser.add_argument(
        "--db-path", type=Path, default=Path("data/caac_tenders.sqlite3")
    )
    import_parser.add_argument(
        "--keywords", type=Path, default=Path("config/keywords.toml")
    )
    import_parser.add_argument(
        "--lock-path", type=Path, default=Path("data/caac_tender_sync.lock")
    )

    sync_parser = subparsers.add_parser("sync", help="增量抓取并写入 SQLite")
    sync_parser.add_argument(
        "--db-path", type=Path, default=Path("data/caac_tenders.sqlite3")
    )
    sync_parser.add_argument(
        "--keywords", type=Path, default=Path("config/keywords.toml")
    )
    sync_parser.add_argument(
        "--bootstrap-days", type=_positive_days, default=30, help="首次同步天数"
    )
    sync_parser.add_argument(
        "--overlap-days", type=_positive_days, default=7, help="日常重叠检查天数"
    )
    sync_parser.add_argument(
        "--output-dir", type=Path, default=Path("output/daily")
    )
    sync_parser.add_argument(
        "--lock-path", type=Path, default=Path("data/caac_tender_sync.lock")
    )
    sync_parser.add_argument("--delay", type=_non_negative_float, default=1.0)
    sync_parser.add_argument("--timeout", type=_positive_float, default=60.0)
    sync_parser.add_argument("--node-bin", help="Node.js 可执行文件路径")
    sync_parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )

    sync_all_parser = subparsers.add_parser(
        "sync-all", help="手动统一抓取 CAAC 和中国招标网"
    )
    sync_all_parser.add_argument(
        "--source",
        choices=["all", "caac", "zhaobiao"],
        default="all",
        help="默认抓取全部来源；单来源仅用于故障恢复",
    )
    sync_all_parser.add_argument(
        "--db-path", type=Path, default=Path("data/caac_tenders.sqlite3")
    )
    sync_all_parser.add_argument(
        "--keywords", type=Path, default=Path("config/keywords.toml")
    )
    sync_all_parser.add_argument(
        "--relevance", type=Path, default=Path("config/relevance.toml")
    )
    sync_all_parser.add_argument(
        "--caac-bootstrap-days",
        type=_positive_days,
        default=30,
        help="CAAC 首次同步天数（默认 30）",
    )
    sync_all_parser.add_argument(
        "--zhaobiao-bootstrap-days",
        type=_positive_days,
        default=10,
        help="中国招标网首次同步天数（默认 10）",
    )
    sync_all_parser.add_argument(
        "--bootstrap-days",
        type=_positive_days,
        default=None,
        help="兼容旧参数：同时覆盖两个来源的首次同步天数",
    )
    sync_all_parser.add_argument(
        "--overlap-days", type=_positive_days, default=7
    )
    sync_all_parser.add_argument(
        "--output-dir", type=Path, default=Path("output/daily")
    )
    sync_all_parser.add_argument(
        "--lock-path", type=Path, default=Path("data/caac_tender_sync.lock")
    )
    sync_all_parser.add_argument("--delay", type=_non_negative_float, default=1.0)
    sync_all_parser.add_argument("--timeout", type=_positive_float, default=60.0)
    sync_all_parser.add_argument("--node-bin", help="Node.js 可执行文件路径")
    sync_all_parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )

    export_parser = subparsers.add_parser("export", help="从 SQLite 导出匹配公告")
    export_parser.add_argument(
        "--db-path", type=Path, default=Path("data/caac_tenders.sqlite3")
    )
    export_parser.add_argument(
        "--keywords", type=Path, default=Path("config/keywords.toml")
    )
    export_parser.add_argument("--run-id", type=int, help="仅导出指定同步批次的增量")
    export_parser.add_argument(
        "--format", choices=["both", "jsonl", "xlsx"], default="both"
    )
    export_parser.add_argument(
        "--output-dir", type=Path, default=Path("output/export")
    )
    export_parser.add_argument("--node-bin", help="Node.js 可执行文件路径")
    return parser


def _run_crawl(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    rules = load_keyword_rules(args.keywords)
    limit = args.limit if args.limit is not None else (None if args.days is not None else 100)
    scope_label = f"近 {args.days} 天" if args.days is not None else f"最新 {limit} 条"
    LOGGER.info("已加载 %d 组关键词，准备检查%s公告", len(rules), scope_label)

    with CaacClient(delay_seconds=args.delay, timeout_seconds=args.timeout) as client:
        result = crawl(
            client,
            rules=rules,
            limit=limit,
            days=args.days,
            cache_path=args.cache_path,
            checkpoint_path=args.checkpoint_path,
            refresh_existing=args.refresh_existing,
        )

    timestamp = datetime.now(CHINA_TZ).strftime("%Y%m%d_%H%M%S")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = args.output_dir / f"caac_tender_matches_{timestamp}.jsonl"
    xlsx_path = args.output_dir / f"caac_tender_matches_{timestamp}.xlsx"
    export_jsonl(result, jsonl_path)
    qa_env = os.environ.get("CAAC_EXCEL_QA_DIR")
    qa_dir = Path(qa_env) if qa_env else None
    export_excel(result, rules, xlsx_path, node_bin=args.node_bin, qa_dir=qa_dir)

    if result.errors:
        error_path = args.output_dir / f"caac_tender_errors_{timestamp}.json"
        atomic_write_json(error_path, result.errors)
        LOGGER.warning("%d 条详情失败，错误记录：%s", len(result.errors), error_path)

    print(f"扫描公告：{result.stats['scanned']}")
    print(f"匹配公告：{result.stats['matched']}")
    print(f"JSONL：{jsonl_path.resolve()}")
    print(f"Excel：{xlsx_path.resolve()}")
    return 2 if result.errors else 0


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s %(levelname)s %(message)s",
    )


def _export_result(
    result,
    rules,
    output_dir: Path,
    *,
    stem: str,
    output_format: str = "both",
    node_bin: str | None = None,
) -> list[Path]:
    if not result.records:
        return []
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    if output_format in {"both", "jsonl"}:
        jsonl_path = output_dir / f"{stem}.jsonl"
        export_jsonl(result, jsonl_path)
        paths.append(jsonl_path)
    if output_format in {"both", "xlsx"}:
        xlsx_path = output_dir / f"{stem}.xlsx"
        export_excel(result, rules, xlsx_path, node_bin=node_bin)
        paths.append(xlsx_path)
    return paths


def _export_pending_runs(
    store: SQLiteStore,
    rules,
    output_dir: Path,
    *,
    node_bin: str | None,
) -> list[Path]:
    exported: list[Path] = []
    for run_id in store.pending_export_run_ids():
        result = store.result_for_run(run_id)
        if not result.records:
            store.set_export_status(run_id, "skipped")
            continue
        timestamp = datetime.now(CHINA_TZ).strftime("%Y%m%d_%H%M%S")
        try:
            paths = _export_result(
                result,
                rules,
                output_dir,
                stem=f"caac_tender_delta_run_{run_id}_{timestamp}",
                node_bin=node_bin,
            )
        except Exception as exc:
            store.set_export_status(run_id, "failed", str(exc))
            raise
        store.set_export_status(run_id, "completed")
        exported.extend(paths)
    return exported


def _export_batch(
    store: SQLiteStore,
    rules,
    batch_id: str,
    output_dir: Path,
    *,
    node_bin: str | None,
) -> list[Path]:
    run_ids = store.pending_export_run_ids(batch_id=batch_id)
    if not run_ids:
        return []
    result = store.result_for_batch(batch_id)
    if not result.records:
        for run_id in run_ids:
            store.set_export_status(run_id, "skipped")
        return []
    timestamp = datetime.now(CHINA_TZ).strftime("%Y%m%d_%H%M%S")
    try:
        paths = _export_result(
            result,
            rules,
            output_dir,
            stem=f"aviation_tender_delta_batch_{batch_id[:12]}_{timestamp}",
            node_bin=node_bin,
        )
    except Exception as exc:
        for run_id in run_ids:
            store.set_export_status(run_id, "failed", str(exc))
        raise
    for run_id in run_ids:
        store.set_export_status(run_id, "completed")
    return paths


def _run_import_cache(args: argparse.Namespace) -> int:
    if not args.cache_path.exists():
        raise ValueError(f"缓存文件不存在：{args.cache_path}")
    rules = load_keyword_rules(args.keywords)
    with process_lock(args.lock_path), SQLiteStore(args.db_path) as store:
        outcome = import_jsonl_cache(store, cache_path=args.cache_path, rules=rules)
    print(f"迁移批次：{outcome.run_id}")
    print(f"扫描缓存：{outcome.result.stats['scanned']}")
    print(f"新增公告：{outcome.result.stats['new']}")
    print(f"更新公告：{outcome.result.stats['updated']}")
    print(f"SQLite：{args.db_path.resolve()}")
    return 2 if outcome.result.errors else 0


def _run_sync(args: argparse.Namespace) -> int:
    _configure_logging(args.log_level)
    rules = load_keyword_rules(args.keywords)
    with process_lock(args.lock_path), SQLiteStore(args.db_path) as store:
        with CaacClient(delay_seconds=args.delay, timeout_seconds=args.timeout) as client:
            outcome = sync_to_database(
                client,
                store,
                rules=rules,
                bootstrap_days=args.bootstrap_days,
                overlap_days=args.overlap_days,
            )
        exported = _export_pending_runs(
            store, rules, args.output_dir, node_bin=args.node_bin
        )
    stats = outcome.result.stats
    print(f"同步批次：{outcome.run_id}")
    print(f"扫描公告：{stats['scanned']}")
    print(f"新增公告：{stats['new']}")
    print(f"更新公告：{stats['updated']}")
    print(f"失败公告：{stats['failed']}")
    print(f"SQLite：{args.db_path.resolve()}")
    if exported:
        for path in exported:
            print(f"增量导出：{path.resolve()}")
    else:
        print("本轮没有需要导出的新增或更新命中公告。")
    return 2 if outcome.status != "completed" else 0


def _run_sync_all(args: argparse.Namespace) -> int:
    _configure_logging(args.log_level)
    keyword_rules = load_keyword_rules(args.keywords)
    relevance_rules = load_relevance_rules(args.relevance)
    sources = (
        ["caac", "zhaobiao"] if args.source == "all" else [args.source]
    )
    caac_bootstrap_days = args.bootstrap_days or args.caac_bootstrap_days
    zhaobiao_bootstrap_days = args.bootstrap_days or args.zhaobiao_bootstrap_days
    with process_lock(args.lock_path), SQLiteStore(args.db_path) as store:
        def run_caac(batch_id: str):
            print("\n[1/2] 开始抓取 CAAC 民航招标网……")
            with CaacClient(
                delay_seconds=args.delay,
                timeout_seconds=args.timeout,
            ) as client:
                return sync_to_database(
                    client,
                    store,
                    rules=keyword_rules,
                    bootstrap_days=caac_bootstrap_days,
                    overlap_days=args.overlap_days,
                    batch_id=batch_id,
                )

        def run_zhaobiao(batch_id: str):
            step = "[2/2]" if len(sources) == 2 else "[1/1]"
            print(f"\n{step} 准备抓取中国招标网……")
            with ZhaobiaoBrowserClient(
                delay_seconds=args.delay,
                timeout_seconds=args.timeout,
            ) as client:
                return sync_zhaobiao_to_database(
                    client,
                    store,
                    keyword_rules=keyword_rules,
                    relevance_rules=relevance_rules,
                    batch_id=batch_id,
                    bootstrap_days=zhaobiao_bootstrap_days,
                    overlap_days=args.overlap_days,
                )

        batch = run_batch(
            store,
            sources=sources,
            runners={"caac": run_caac, "zhaobiao": run_zhaobiao},
        )
        exported = _export_batch(
            store,
            keyword_rules,
            batch.batch_id,
            args.output_dir,
            node_bin=args.node_bin,
        )

    print(f"\n统一批次：{batch.batch_id}")
    print(f"批次状态：{batch.status}")
    for source in sources:
        outcome = batch.outcomes.get(source)
        if outcome is None:
            error = next(
                (item["error"] for item in batch.errors if item["source"] == source),
                "未执行",
            )
            print(f"{source}：失败（{error}）")
            continue
        stats = outcome.result.stats
        print(
            f"{source}：{outcome.status}，扫描 {stats.get('scanned', 0)}，"
            f"新增 {stats.get('new', 0)}，更新 {stats.get('updated', 0)}，"
            f"过滤 {stats.get('rejected', 0)}，失败 {stats.get('failed', 0)}"
        )
    print(f"SQLite：{args.db_path.resolve()}")
    if exported:
        for path in exported:
            print(f"统一增量导出：{path.resolve()}")
    else:
        print("本轮没有需要导出的新增或更新命中公告。")
    return 0 if batch.status == "success" else 2


def _run_export(args: argparse.Namespace) -> int:
    if not args.db_path.exists():
        raise ValueError(f"SQLite 数据库不存在：{args.db_path}")
    rules = load_keyword_rules(args.keywords)
    with SQLiteStore(args.db_path) as store:
        result = (
            store.result_for_run(args.run_id)
            if args.run_id is not None
            else store.full_result()
        )
    timestamp = datetime.now(CHINA_TZ).strftime("%Y%m%d_%H%M%S")
    scope = f"run_{args.run_id}" if args.run_id is not None else "all"
    paths = _export_result(
        result,
        rules,
        args.output_dir,
        stem=f"caac_tender_{scope}_{timestamp}",
        output_format=args.format,
        node_bin=args.node_bin,
    )
    if not paths:
        print("没有符合条件的命中公告，未生成文件。")
    else:
        for path in paths:
            print(path.resolve())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "crawl":
            return _run_crawl(args)
        if args.command == "import-cache":
            return _run_import_cache(args)
        if args.command == "sync":
            return _run_sync(args)
        if args.command == "sync-all":
            return _run_sync_all(args)
        if args.command == "export":
            return _run_export(args)
    except (
        KeywordConfigError,
        RelevanceConfigError,
        CaacRequestError,
        ExcelExportError,
        SyncAlreadyRunningError,
        sqlite3.Error,
        OSError,
        ValueError,
        ZhaobiaoError,
    ) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 1
