"""Shared CLI utilities for bamboo-mcp-services agents.

This module provides helpers that are used by every agent CLI entry point
to ensure consistent startup behaviour:

* :func:`log_startup_banner` — one identifying line per process.
* :func:`configure_logging` — the single logging setup every agent uses
  (S-33.5).  It replaces seven near-identical private copies.
* :func:`add_console_level_argument` — the ``--console-level`` option that
  goes with it.

Console and file levels
-----------------------
Under the supervisor, every agent's console output reaches the same stream:
the supervisor's terminal, or ``docker logs`` in the container.  Each agent
also writes its own rotating file.  Printing every INFO line in both places
stores each line twice and buries the warnings in the shared stream.

So when an agent logs to a file, the file keeps ``--log-level`` and the
console shows WARNING and above.  ``--console-level`` overrides that.  When no
file is open (none requested, or it could not be opened), the console is the
only record and keeps ``--log-level``.  The supervisor passes
``console_follows_log_level=True``: its start, exit and restart lines are the
useful timeline in ``docker logs``.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import logging
import logging.handlers
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Optional, TextIO

#: The distribution name as declared in ``pyproject.toml``.
_PACKAGE_NAME = "bamboo-mcp-services"

#: Log format shared by the console and file handlers of every agent.
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s  %(message)s"

#: Timestamp format for :data:`LOG_FORMAT`.
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

#: Rotating file handler limits: 10 MB per file, 5 backups.
LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUP_COUNT = 5

#: Accepted values for ``--log-level`` and ``--console-level``.
LOG_LEVEL_CHOICES: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR")

#: Console threshold when a log file is open and no override is given.
CONSOLE_LEVEL_WITH_FILE = logging.WARNING

#: Third-party loggers that are noisy at INFO; they are raised to WARNING.
QUIET_LOGGERS: tuple[str, ...] = ("urllib3", "requests", "httpx", "httpcore")

#: Attribute set on the handlers :func:`configure_logging` installs, so that a
#: second call replaces them instead of duplicating every line.
_HANDLER_MARK = "_bamboo_managed_handler"


@dataclass(frozen=True)
class LoggingSetup:
    """What :func:`configure_logging` actually installed.

    Attributes:
        log_level: Level of the file handler, or of the console when no file
            is open.
        console_level: Level of the console handler.
        log_file: Absolute path of the open log file, or ``None`` when file
            logging is off or the file could not be opened.
    """

    log_level: int
    console_level: int
    log_file: Optional[str]


def log_startup_banner(logger: logging.Logger, prog: str) -> None:
    """Emit a startup log line containing the program name, package version, and Python version.

    The version is resolved at runtime from the installed package metadata so
    it always reflects the version declared in ``pyproject.toml`` without
    requiring a hardcoded constant in source.

    Produces a log line of the form::

        bamboo-cric  version=0.1.0  python=3.12.3

    Args:
        logger: Logger to emit the banner on (typically the calling module's
            ``logging.getLogger(__name__)``).
        prog: Short program name, e.g. ``"bamboo-cric"``.  Used as the leading
            field in the banner so each agent is identifiable in aggregated logs.
    """
    try:
        version = importlib.metadata.version(_PACKAGE_NAME)
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"

    logger.info(
        "%s  version=%s  python=%d.%d.%d",
        prog,
        version,
        sys.version_info.major,
        sys.version_info.minor,
        sys.version_info.micro,
    )


def add_console_level_argument(parser: argparse.ArgumentParser) -> None:
    """Add ``--console-level`` to an agent's argument parser.

    Args:
        parser: The agent's parser.  It must not already define the option.
    """
    parser.add_argument(
        "--console-level",
        default=None,
        choices=list(LOG_LEVEL_CHOICES),
        help=(
            "Minimum level printed to the console.  Default: WARNING when a "
            "log file is open, otherwise the same as --log-level."
        ),
    )


def _parse_level(name: Optional[str], default: int) -> int:
    """Convert a level name to its number.

    Args:
        name: Level name such as ``"info"``, or ``None``.
        default: Value returned for ``None`` or an unknown name.

    Returns:
        The numeric logging level.
    """
    if not name:
        return default
    value = logging.getLevelName(name.upper())
    return value if isinstance(value, int) else default


def _open_file_handler(log_file: str, level: int) -> logging.Handler:
    """Open the rotating file handler, creating missing parent directories.

    Args:
        log_file: Path of the log file.
        level: Level of the handler.

    Returns:
        The new handler.

    Raises:
        OSError: If the directory or the file cannot be created.
    """
    parent = os.path.dirname(os.path.abspath(log_file))
    os.makedirs(parent, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setLevel(level)
    return handler


def configure_logging(
    log_file: Optional[str],
    log_level: str = "INFO",
    *,
    console_level: Optional[str] = None,
    console_follows_log_level: bool = False,
    quiet_loggers: Iterable[str] = QUIET_LOGGERS,
    filters: Sequence[logging.Filter] = (),
    stream: Optional[TextIO] = None,
) -> LoggingSetup:
    """Set up the root logger with a console handler and an optional rotating file.

    Calling it again replaces the handlers a previous call installed, so
    nothing is logged twice.  Handlers installed by other code (pytest's, for
    instance) are left alone.

    Args:
        log_file: Path of the rotating log file.  ``None``, ``""`` and
            ``/dev/null`` turn file logging off.
        log_level: Level of the file, and of the console when no file is open.
        console_level: Explicit console level (``--console-level``).  Overrides
            every default.
        console_follows_log_level: Keep the console at *log_level* even when a
            file is open.  The supervisor sets this.
        quiet_loggers: Loggers raised to WARNING because they are noisy at INFO.
        filters: Filters attached to both handlers.
        stream: Console stream.  Defaults to ``sys.stderr`` at call time.

    Returns:
        The levels and file actually in use.
    """
    level = _parse_level(log_level, logging.INFO)
    formatter = logging.Formatter(fmt=LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(old)
        old.close()

    file_handler: Optional[logging.Handler] = None
    file_error: Optional[OSError] = None
    if log_file and log_file != os.devnull:
        try:
            file_handler = _open_file_handler(log_file, level)
        except OSError as exc:
            file_error = exc

    if console_level is not None:
        console_lvl = _parse_level(console_level, level)
    elif file_handler is not None and not console_follows_log_level:
        console_lvl = max(level, CONSOLE_LEVEL_WITH_FILE)
    else:
        console_lvl = level

    console = logging.StreamHandler(stream if stream is not None else sys.stderr)
    console.setLevel(console_lvl)
    handlers: list[logging.Handler] = [console]
    if file_handler is not None:
        handlers.append(file_handler)
    for handler in handlers:
        handler.setFormatter(formatter)
        for flt in filters:
            handler.addFilter(flt)
        setattr(handler, _HANDLER_MARK, True)
        root.addHandler(handler)
    root.setLevel(min(console_lvl, level) if file_handler is not None else console_lvl)

    for name in quiet_loggers:
        logging.getLogger(name).setLevel(logging.WARNING)

    log = logging.getLogger(__name__)
    if file_error is not None:
        log.warning("Could not open log file %r: %s — file logging disabled.", log_file, file_error)
    resolved = os.path.abspath(log_file) if file_handler is not None and log_file else None
    if resolved is not None:
        log.info(
            "Logging to file: %s at %s (max %d MB, %d backups); console at %s",
            resolved,
            logging.getLevelName(level),
            LOG_MAX_BYTES // (1024 * 1024),
            LOG_BACKUP_COUNT,
            logging.getLevelName(console_lvl),
        )
    return LoggingSetup(log_level=level, console_level=console_lvl, log_file=resolved)
