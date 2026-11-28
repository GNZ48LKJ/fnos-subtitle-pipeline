from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__
from .config import Config
from .pipeline import PipelineError, SubtitlePipeline
from .watcher import run_once, run_watch


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fnos-subtitle-pipeline",
        description=(
            "Watch a NAS folder, extract audio, call cloud ASR and an LLM, "
            "then write bilingual SRT files."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="Watch WATCH_DIR continuously (default)")
    mode.add_argument("--web", action="store_true", help="Start the web management UI")
    mode.add_argument("--once", action="store_true", help="Process stable files once and exit")
    mode.add_argument("--file", type=Path, help="Process one specific file and exit")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Process even if the file is not stable or was already processed",
    )
    parser.add_argument(
        "--no-delete",
        action="store_true",
        help="Do not delete the source video, even if DELETE_SOURCE=true",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate configuration and print the effective endpoints, then exit",
    )
    parser.add_argument("--host", help="Override WEB_HOST for --web")
    parser.add_argument("--port", type=int, help="Override WEB_PORT for --web")
    return parser


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        config = Config.from_env()
    except (ValueError, OSError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.no_delete:
        config = config.with_delete_source(False)
    _setup_logging(config.log_level)
    logging.getLogger(__name__).info("fnos-subtitle-pipeline %s", __version__)
    logging.getLogger(__name__).info("Configuration: %s", config.summary())

    if args.check:
        if not config.asr_api_key:
            logging.getLogger(__name__).warning("ASR_API_KEY is empty")
        if not config.llm_api_key:
            logging.getLogger(__name__).warning("LLM_API_KEY is empty")
        if not config.web_password:
            logging.getLogger(__name__).warning("WEB_PASSWORD is empty; --web will refuse to start")
        logging.getLogger(__name__).info("Configuration is valid")
        return 0

    if args.web:
        if args.host or args.port:
            config = replace(
                config,
                web_host=args.host or config.web_host,
                web_port=args.port or config.web_port,
            )
        from .web import run_web

        try:
            run_web(config)
        except RuntimeError as exc:
            logging.getLogger(__name__).error("%s", exc)
            return 2
        return 0

    if args.file:
        pipeline = SubtitlePipeline(config)
        try:
            pipeline.process_file(args.file, force=True)
            return 0
        except PipelineError as exc:
            logging.getLogger(__name__).error("%s", exc)
            return 1
        finally:
            pipeline.close()

    if args.once:
        return 0 if run_once(config, force=args.force) == 0 else 1

    run_watch(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
