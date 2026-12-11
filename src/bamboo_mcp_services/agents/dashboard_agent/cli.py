"""Command-line interface for the dashboard agent."""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from typing import Optional, Sequence

from bamboo_mcp_services.agents.dashboard_agent.agent import DashboardAgent, DashboardConfig
from bamboo_mcp_services.common.cli import (
    QUIET_LOGGERS,
    add_console_level_argument,
    configure_logging,
    log_startup_banner,
)

logger = logging.getLogger(__name__)

_DEFAULT_LOG_FILE = "dashboard-agent.log"


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser.

    Returns:
        Configured ArgumentParser instance.
    """
    p = argparse.ArgumentParser(
        prog="bamboo-dashboard",
        description="Bamboo monitoring dashboard — serves a web UI for job and queue metrics.",
    )
    p.add_argument(
        "--jobs-db",
        default="jobs.duckdb",
        metavar="PATH",
        help="Path to jobs.duckdb (default: %(default)s)",
    )
    p.add_argument(
        "--cric-db",
        default="cric.duckdb",
        metavar="PATH",
        help="Path to CRIC DuckDB file (default: %(default)s)",
    )
    p.add_argument(
        "--host",
        default="0.0.0.0",
        metavar="ADDR",
        help="HTTP server bind address (default: %(default)s)",
    )
    p.add_argument(
        "--port",
        default=8080,
        type=int,
        metavar="PORT",
        help="HTTP server port (default: %(default)s)",
    )
    p.add_argument(
        "--refresh",
        default=30,
        type=int,
        metavar="SECONDS",
        help="Dashboard auto-refresh interval in seconds (default: %(default)s)",
    )
    p.add_argument(
        "--tick-interval",
        default=15.0,
        type=float,
        metavar="SECONDS",
        help="Agent health-check interval in seconds (default: %(default)s)",
    )
    p.add_argument(
        "--log-file",
        default=_DEFAULT_LOG_FILE,
        metavar="PATH",
        help="Rotating log file path (default: %(default)s). Pass '' to disable.",
    )
    p.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help=(
            "Minimum level written to the log file, and to the console when no "
            "file is open; see --console-level (default: %(default)s)"
        ),
    )
    p.add_argument(
        "--once",
        action="store_true",
        help="Start server, verify it is running, print URL, then exit.",
    )
    add_console_level_argument(p)
    return p


def _make_signal_handler(agent: DashboardAgent):
    """Return a SIGTERM handler that stops the agent gracefully.

    Args:
        agent: The running agent instance.

    Returns:
        Signal handler callable.
    """
    def _handler(signum, frame):
        logger.info("Signal %d received — stopping agent.", signum)
        try:
            agent.stop()
        except Exception:
            logger.exception("Error while stopping agent on signal.")
        sys.exit(0)
    return _handler


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point for the dashboard agent.

    Args:
        argv: Command-line arguments. If None, uses sys.argv.

    Returns:
        Exit code (0 for success, 1 for error).
    """
    args = build_parser().parse_args(argv)
    configure_logging(
        args.log_file, args.log_level, console_level=args.console_level, quiet_loggers=(*QUIET_LOGGERS, "uvicorn"),
    )
    log_startup_banner(logger, "bamboo-dashboard")

    config = DashboardConfig(
        jobs_db=args.jobs_db,
        cric_db=args.cric_db,
        host=args.host,
        port=args.port,
        refresh_interval_s=args.refresh,
    )
    logger.info(
        "Configuration: jobs_db=%s  cric_db=%s  host=%s  port=%d  refresh=%ds",
        config.jobs_db,
        config.cric_db,
        config.host,
        config.port,
        config.refresh_interval_s,
    )

    agent = DashboardAgent(config=config)
    signal.signal(signal.SIGTERM, _make_signal_handler(agent))

    try:
        agent.start()
        logger.info("Agent started — dashboard at http://%s:%d", config.host, config.port)

        if args.once:
            logger.info("--once flag set: verifying server is up then exiting.")
            time.sleep(1.0)
            agent.tick()
            print(f"Dashboard running at http://{config.host}:{config.port}", flush=True)
        else:
            logger.info(
                "Serving dashboard (tick_interval=%.1fs). Press Ctrl-C or SIGTERM to stop.",
                args.tick_interval,
            )
            while True:
                agent.tick()
                time.sleep(args.tick_interval)

    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt — shutting down.")
    except Exception:
        logger.exception("Unhandled exception in agent run loop.")
        return 1
    finally:
        try:
            agent.stop()
            logger.info("Agent stopped cleanly (state=%s)", agent.state.value)
        except Exception:
            logger.exception("Error while stopping agent.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
