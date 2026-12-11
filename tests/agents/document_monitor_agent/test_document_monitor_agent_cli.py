"""Unit tests for document_monitor_agent CLI helpers.

Covers:
- :func:`~bamboo_mcp_services.agents.document_monitor_agent.cli.build_parser`:
  default values, ``--log-file`` argument present and stored.
- :func:`~bamboo_mcp_services.agents.document_monitor_agent.cli._setup_logging`:
  document-monitor's use of the shared helper (S-33.5): console only without a
  file; file plus a WARNING console with one; the separator after the logger
  name (S-33.4); ``_SuppressNameAtInfo`` on both handlers.
- :func:`~bamboo_mcp_services.agents.document_monitor_agent.cli._resolve_watches`:
  ``--watch`` pairs, legacy ``--dir``/``--collection`` deprecation, missing
  watch exits.
- :func:`~bamboo_mcp_services.agents.document_monitor_agent.cli._checkpoint_path`:
  deterministic filename derivation.
- :class:`~bamboo_mcp_services.agents.document_monitor_agent.cli._SuppressNameAtInfo`:
  blanks name at INFO, preserves it at WARNING+.
"""

from __future__ import annotations

import logging
import warnings
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import SimpleNamespace

import pytest

from bamboo_mcp_services.agents.document_monitor_agent.cli import (
    _SuppressNameAtInfo,
    _checkpoint_path,
    _resolve_watches,
    _setup_logging,
    build_parser,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_args(**kwargs) -> SimpleNamespace:
    """Return a minimal argparse-like namespace for _resolve_watches."""
    defaults = dict(watches=None, legacy_dir=None, legacy_collection="atlas_docs")
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


# ===========================================================================
# build_parser
# ===========================================================================


class TestBuildParser:
    """Smoke-test the argument parser defaults and --log-file registration."""

    def test_log_file_default_is_none(self):
        parser = build_parser()
        args = parser.parse_args(["--watch", "/data/docs", "atlas_docs"])
        assert args.log_file is None

    def test_log_file_is_stored(self, tmp_path):
        parser = build_parser()
        log_path = str(tmp_path / "monitor.log")
        args = parser.parse_args([
            "--watch", "/data/docs", "atlas_docs",
            "--log-file", log_path,
        ])
        assert args.log_file == log_path

    def test_once_default_is_false(self):
        parser = build_parser()
        args = parser.parse_args(["--watch", "/data/docs", "atlas_docs"])
        assert args.once is False

    def test_poll_interval_default(self):
        parser = build_parser()
        args = parser.parse_args(["--watch", "/data/docs", "atlas_docs"])
        assert args.poll_interval == 10

    def test_chroma_dir_default(self):
        parser = build_parser()
        args = parser.parse_args(["--watch", "/data/docs", "atlas_docs"])
        assert args.chroma_dir == ".chromadb"

    def test_model_path_default_is_none(self):
        parser = build_parser()
        args = parser.parse_args(["--watch", "/data/docs", "atlas_docs"])
        assert args.model_path is None


# ===========================================================================
# _SuppressNameAtInfo
# ===========================================================================


class TestSuppressNameAtInfo:
    """The filter must blank name at INFO and leave it intact at WARNING+."""

    def _record(self, level: int, name: str = "some.logger") -> logging.LogRecord:
        r = logging.LogRecord(
            name=name, level=level, pathname="", lineno=0,
            msg="msg", args=(), exc_info=None,
        )
        return r

    def test_blanks_name_at_info(self):
        f = _SuppressNameAtInfo()
        record = self._record(logging.INFO)
        f.filter(record)
        assert record.name == ""

    def test_preserves_name_at_warning(self):
        f = _SuppressNameAtInfo()
        record = self._record(logging.WARNING)
        f.filter(record)
        assert record.name == "some.logger"

    def test_preserves_name_at_error(self):
        f = _SuppressNameAtInfo()
        record = self._record(logging.ERROR)
        f.filter(record)
        assert record.name == "some.logger"

    def test_always_returns_true(self):
        f = _SuppressNameAtInfo()
        for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR):
            assert f.filter(self._record(level)) is True


# ===========================================================================
# _setup_logging (S-33.4, S-33.5)
# ===========================================================================


@pytest.fixture
def clean_root():
    """Remove the handlers the shared helper installs, before and after each test."""
    root = logging.getLogger()
    saved_level = root.level

    def _strip() -> None:
        for h in [h for h in root.handlers if getattr(h, "_bamboo_managed_handler", False)]:
            root.removeHandler(h)
            h.close()

    _strip()
    yield root
    _strip()
    root.setLevel(saved_level)


def _parse(*extra: str):
    """Parse a minimal document-monitor command line plus *extra*."""
    return build_parser().parse_args(["--watch", "/data/docs", "atlas_docs", *extra])


def _managed(root: logging.Logger) -> list[logging.Handler]:
    return [h for h in root.handlers if getattr(h, "_bamboo_managed_handler", False)]


class TestSetupLogging:
    """document-monitor goes through the shared helper with its own filter."""

    def test_defaults(self):
        args = _parse()
        assert args.log_level == "INFO"
        assert args.console_level is None

    def test_console_only_without_log_file(self, clean_root):
        setup = _setup_logging(_parse())
        assert setup.log_file is None
        assert setup.console_level == logging.INFO
        assert not any(isinstance(h, RotatingFileHandler) for h in _managed(clean_root))

    def test_log_file_lowers_console_to_warning(self, clean_root, tmp_path):
        setup = _setup_logging(_parse("--log-file", str(tmp_path / "a" / "dm.log")))
        assert setup.log_file == str(tmp_path / "a" / "dm.log")
        assert setup.log_level == logging.INFO
        assert setup.console_level == logging.WARNING

    def test_filter_on_both_handlers(self, clean_root, tmp_path):
        _setup_logging(_parse("--log-file", str(tmp_path / "dm.log")))
        handlers = _managed(clean_root)
        assert len(handlers) == 2
        for h in handlers:
            assert any(isinstance(f, _SuppressNameAtInfo) for f in h.filters)

    def test_warning_line_separates_name_from_message(self, clean_root, tmp_path):
        """S-33.4: the old format ran the logger name into the message."""
        log_path = tmp_path / "dm.log"
        _setup_logging(_parse("--log-file", str(log_path)))
        logging.getLogger("mymodule").warning("something wrong")
        for h in _managed(clean_root):
            h.flush()
        line = Path(log_path).read_text(encoding="utf-8").splitlines()[-1]
        assert "mymodule  something wrong" in line

    def test_info_name_suppressed_in_file(self, clean_root, tmp_path):
        log_path = tmp_path / "dm.log"
        _setup_logging(_parse("--log-file", str(log_path)))
        logging.getLogger("mymodule").info("test message")
        for h in _managed(clean_root):
            h.flush()
        content = Path(log_path).read_text(encoding="utf-8")
        assert "mymodule" not in content
        assert "test message" in content

    def test_model_libraries_quieted(self, clean_root):
        _setup_logging(_parse())
        for name in ("huggingface_hub", "sentence_transformers", "urllib3"):
            assert logging.getLogger(name).level == logging.WARNING


# ===========================================================================
# _resolve_watches
# ===========================================================================


class TestResolveWatches:
    """_resolve_watches must merge --watch and legacy --dir/--collection."""

    def test_single_watch_pair(self):
        args = _make_args(watches=[["/data/docs", "atlas_docs"]])
        result = _resolve_watches(args)
        assert result == [("/data/docs", "atlas_docs")]

    def test_multiple_watch_pairs(self):
        args = _make_args(watches=[
            ["/data/panda", "panda_docs"],
            ["/data/bamboo", "bamboo_docs"],
        ])
        result = _resolve_watches(args)
        assert ("/data/panda", "panda_docs") in result
        assert ("/data/bamboo", "bamboo_docs") in result
        assert len(result) == 2

    def test_legacy_dir_emits_deprecation_warning(self):
        args = _make_args(legacy_dir="/old/dir", legacy_collection="atlas_docs")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = _resolve_watches(args)
        assert any(issubclass(w.category, DeprecationWarning) for w in caught)
        assert result == [("/old/dir", "atlas_docs")]

    def test_legacy_merged_with_watch(self):
        args = _make_args(
            watches=[["/data/panda", "panda_docs"]],
            legacy_dir="/old/atlas",
            legacy_collection="atlas_docs",
        )
        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            result = _resolve_watches(args)
        assert ("/data/panda", "panda_docs") in result
        assert ("/old/atlas", "atlas_docs") in result

    def test_no_watches_exits(self):
        args = _make_args()
        with pytest.raises(SystemExit):
            _resolve_watches(args)


# ===========================================================================
# _checkpoint_path
# ===========================================================================


class TestCheckpointPath:
    """_checkpoint_path must produce deterministic, unique filenames."""

    def test_basic_derivation(self):
        result = _checkpoint_path(".document_monitor", "/data/bamboo/rag/panda_docs", "panda_docs")
        assert result == ".document_monitor/checkpoints_panda_docs_panda_docs.json"

    def test_uses_last_path_component(self):
        result = _checkpoint_path(".ckpt", "/some/deep/path/my_dir", "my_col")
        assert "my_dir" in result
        assert "path" not in result

    def test_spaces_replaced_with_underscores(self):
        result = _checkpoint_path(".ckpt", "/data/my docs", "col")
        assert " " not in result
        assert "my_docs" in result

    def test_different_dirs_same_collection_differ(self):
        r1 = _checkpoint_path(".ckpt", "/data/dirA", "docs")
        r2 = _checkpoint_path(".ckpt", "/data/dirB", "docs")
        assert r1 != r2

    def test_same_dir_different_collections_differ(self):
        r1 = _checkpoint_path(".ckpt", "/data/docs", "col_a")
        r2 = _checkpoint_path(".ckpt", "/data/docs", "col_b")
        assert r1 != r2
