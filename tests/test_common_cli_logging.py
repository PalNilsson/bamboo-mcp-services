"""Tests for the shared logging helper in :mod:`bamboo_mcp_services.common.cli` (S-33.5).

The helper replaces seven private copies.  What it must guarantee:

* with a log file open, the file keeps ``--log-level`` and the console shows
  WARNING and above, unless ``--console-level`` says otherwise;
* without a file, or when the file cannot be opened, the console is the only
  record and keeps ``--log-level``;
* the supervisor's console keeps ``--log-level`` even with a file;
* a second call replaces its own handlers and leaves other handlers alone;
* every agent CLI exposes ``--console-level`` and uses the helper.
"""
from __future__ import annotations

import argparse
import importlib
import io
import logging
import logging.handlers
from pathlib import Path
from typing import Iterator

import pytest

from bamboo_mcp_services.common import cli as common_cli
from bamboo_mcp_services.common.cli import (
    LOG_BACKUP_COUNT,
    LOG_MAX_BYTES,
    add_console_level_argument,
    configure_logging,
)

_MARK = "_bamboo_managed_handler"


def _managed() -> list[logging.Handler]:
    """Return the root handlers the helper installed."""
    return [h for h in logging.getLogger().handlers if getattr(h, _MARK, False)]


@pytest.fixture(autouse=True)
def clean_root() -> Iterator[logging.Logger]:
    """Strip the helper's handlers and restore the root level around each test."""
    root = logging.getLogger()
    saved = root.level

    def _strip() -> None:
        for h in _managed():
            root.removeHandler(h)
            h.close()

    _strip()
    yield root
    _strip()
    root.setLevel(saved)


def _file_handlers() -> list[logging.handlers.RotatingFileHandler]:
    return [h for h in _managed() if isinstance(h, logging.handlers.RotatingFileHandler)]


def _console() -> logging.Handler:
    consoles = [h for h in _managed() if not isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(consoles) == 1
    return consoles[0]


# ---------------------------------------------------------------------------
# Level resolution
# ---------------------------------------------------------------------------


def test_file_open_console_defaults_to_warning(tmp_path: Path) -> None:
    setup = configure_logging(str(tmp_path / "a.log"), "INFO", stream=io.StringIO())
    assert setup.log_level == logging.INFO
    assert setup.console_level == logging.WARNING
    assert _console().level == logging.WARNING
    assert _file_handlers()[0].level == logging.INFO


def test_root_level_lets_file_records_through(tmp_path: Path, clean_root: logging.Logger) -> None:
    """The root must sit at the lower of the two levels, or the file loses INFO."""
    configure_logging(str(tmp_path / "a.log"), "INFO", stream=io.StringIO())
    assert clean_root.level == logging.INFO


def test_no_file_console_keeps_log_level() -> None:
    setup = configure_logging(None, "INFO", stream=io.StringIO())
    assert setup.log_file is None
    assert setup.console_level == logging.INFO
    assert _file_handlers() == []


@pytest.mark.parametrize("value", ["", "/dev/null"])
def test_empty_and_devnull_mean_no_file(value: str) -> None:
    setup = configure_logging(value, "DEBUG", stream=io.StringIO())
    assert setup.log_file is None
    assert setup.console_level == logging.DEBUG
    assert _file_handlers() == []


def test_unopenable_file_falls_back_to_full_console(tmp_path: Path) -> None:
    """With no file open the console is the only record, so it must not drop INFO."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    stream = io.StringIO()
    setup = configure_logging(str(blocker / "a.log"), "INFO", stream=stream)
    assert setup.log_file is None
    assert setup.console_level == logging.INFO
    assert "Could not open log file" in stream.getvalue()


def test_explicit_console_level_wins(tmp_path: Path, clean_root: logging.Logger) -> None:
    setup = configure_logging(str(tmp_path / "a.log"), "INFO", console_level="DEBUG", stream=io.StringIO())
    assert setup.console_level == logging.DEBUG
    assert clean_root.level == logging.DEBUG
    assert _file_handlers()[0].level == logging.INFO


def test_explicit_console_level_without_file() -> None:
    setup = configure_logging(None, "INFO", console_level="ERROR", stream=io.StringIO())
    assert setup.console_level == logging.ERROR


def test_supervisor_console_follows_log_level(tmp_path: Path) -> None:
    setup = configure_logging(
        str(tmp_path / "s.log"), "INFO", console_follows_log_level=True, stream=io.StringIO(),
    )
    assert setup.console_level == logging.INFO


def test_console_never_below_log_level_by_default(tmp_path: Path) -> None:
    """--log-level ERROR with a file must not *raise* console verbosity to WARNING."""
    setup = configure_logging(str(tmp_path / "a.log"), "ERROR", stream=io.StringIO())
    assert setup.console_level == logging.ERROR


def test_unknown_level_name_falls_back_to_info() -> None:
    setup = configure_logging(None, "LOUD", stream=io.StringIO())
    assert setup.log_level == logging.INFO


# ---------------------------------------------------------------------------
# What actually reaches each destination
# ---------------------------------------------------------------------------


def test_info_goes_to_file_only_warning_to_both(tmp_path: Path) -> None:
    log_path = tmp_path / "a.log"
    stream = io.StringIO()
    configure_logging(str(log_path), "INFO", stream=stream)
    log = logging.getLogger("bamboo.test")
    log.info("routine detail")
    log.warning("needs attention")
    for h in _managed():
        h.flush()
    file_text = log_path.read_text(encoding="utf-8")
    assert "routine detail" in file_text and "needs attention" in file_text
    assert "routine detail" not in stream.getvalue()
    assert "needs attention" in stream.getvalue()


def test_format_separates_name_and_message(tmp_path: Path) -> None:
    log_path = tmp_path / "a.log"
    configure_logging(str(log_path), "INFO", stream=io.StringIO())
    logging.getLogger("some.module").warning("hello")
    for h in _managed():
        h.flush()
    assert "some.module  hello" in log_path.read_text(encoding="utf-8")


def test_file_handler_rotation_and_parent_dirs(tmp_path: Path) -> None:
    nested = tmp_path / "x" / "y" / "a.log"
    setup = configure_logging(str(nested), "INFO", stream=io.StringIO())
    assert nested.parent.is_dir()
    assert setup.log_file == str(nested)
    handler = _file_handlers()[0]
    assert handler.maxBytes == LOG_MAX_BYTES == 10 * 1024 * 1024
    assert handler.backupCount == LOG_BACKUP_COUNT == 5


def test_logging_to_file_line_names_both_levels(tmp_path: Path) -> None:
    log_path = tmp_path / "a.log"
    configure_logging(str(log_path), "INFO", stream=io.StringIO())
    for h in _managed():
        h.flush()
    text = log_path.read_text(encoding="utf-8")
    assert "Logging to file:" in text and "console at WARNING" in text


def test_filters_attached_to_both_handlers(tmp_path: Path) -> None:
    flt = logging.Filter("nothing-matches-this")
    configure_logging(str(tmp_path / "a.log"), "INFO", filters=(flt,), stream=io.StringIO())
    assert len(_managed()) == 2
    for h in _managed():
        assert flt in h.filters


def test_quiet_loggers_raised_to_warning() -> None:
    logging.getLogger("some.chatty.lib").setLevel(logging.NOTSET)
    configure_logging(None, "DEBUG", quiet_loggers=("some.chatty.lib",), stream=io.StringIO())
    assert logging.getLogger("some.chatty.lib").level == logging.WARNING


# ---------------------------------------------------------------------------
# Idempotence
# ---------------------------------------------------------------------------


def test_second_call_replaces_own_handlers(tmp_path: Path) -> None:
    configure_logging(str(tmp_path / "a.log"), "INFO", stream=io.StringIO())
    configure_logging(str(tmp_path / "b.log"), "INFO", stream=io.StringIO())
    assert len(_managed()) == 2
    assert _file_handlers()[0].baseFilename == str(tmp_path / "b.log")


def test_foreign_handlers_left_alone(clean_root: logging.Logger) -> None:
    foreign = logging.NullHandler()
    clean_root.addHandler(foreign)
    try:
        configure_logging(None, "INFO", stream=io.StringIO())
        configure_logging(None, "INFO", stream=io.StringIO())
        assert foreign in clean_root.handlers
    finally:
        clean_root.removeHandler(foreign)


# ---------------------------------------------------------------------------
# Every agent CLI uses it
# ---------------------------------------------------------------------------

_AGENT_CLIS = [
    ("bamboo_mcp_services.agents.cric_agent.cli", ["--data", "/d"]),
    ("bamboo_mcp_services.agents.ingestion_agent.cli", []),
    ("bamboo_mcp_services.agents.dashboard_agent.cli", []),
    ("bamboo_mcp_services.agents.core_reaper_agent.cli", []),
    ("bamboo_mcp_services.agents.github_doc_sync_agent.cli", []),
    ("bamboo_mcp_services.agents.supervisor_agent.cli", []),
    ("bamboo_mcp_services.agents.document_monitor_agent.cli", ["--watch", "/d", "c"]),
]


@pytest.mark.parametrize("module_name,base_args", _AGENT_CLIS)
def test_every_cli_has_console_level(module_name: str, base_args: list[str]) -> None:
    module = importlib.import_module(module_name)
    parser = module.build_parser()
    assert parser.parse_args(base_args).console_level is None
    assert parser.parse_args([*base_args, "--console-level", "DEBUG"]).console_level == "DEBUG"


@pytest.mark.parametrize("module_name,base_args", _AGENT_CLIS)
def test_no_private_copy_left(module_name: str, base_args: list[str]) -> None:
    module = importlib.import_module(module_name)
    assert not hasattr(module, "_configure_logging")
    assert module.configure_logging is common_cli.configure_logging


def test_supervisor_main_keeps_info_on_console(tmp_path: Path) -> None:
    """The supervisor's start/exit/restart lines are the docker-logs timeline."""
    from unittest.mock import patch

    from bamboo_mcp_services.agents.supervisor_agent import cli as sup_cli

    with patch.object(sup_cli, "configure_logging") as cfg, \
            patch.object(sup_cli, "_load_config", return_value=None):
        sup_cli.main(["--config", str(tmp_path / "missing.yaml"), "--log-file", ""])
    assert cfg.call_args.kwargs.get("console_follows_log_level") is True


def test_add_console_level_rejects_unknown_level() -> None:
    parser = argparse.ArgumentParser()
    add_console_level_argument(parser)
    with pytest.raises(SystemExit):
        parser.parse_args(["--console-level", "LOUD"])
