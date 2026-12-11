"""document-monitor's per-file lines are DEBUG; the cycle summary is INFO (S-33.4).

A full re-embed of a few hundred files used to print two INFO lines per file
("New file detected", "Processed file"), and every github-sync update added
"File changed, re-ingesting" per changed file.  These tests run real cycles
against ChromaDB in ``tmp_path``, reusing the S-11 test environment, and check
what each level shows.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from tests.agents.document_monitor_agent.test_document_monitor_incremental import Env, _doc

_LOGGER = "bamboo_mcp_services.agents.document_monitor_agent.agent"
_SOURCE = str(Path("document_monitor_agent") / "agent.py")

_PER_FILE = ("New file detected", "File changed, re-ingesting", "Processed file")


def _messages(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """Messages at *level* from the agent module.

    Matched by source file rather than ``record.name``: document-monitor's
    ``_SuppressNameAtInfo`` blanks the name of INFO records in place, and a
    handler left on the root by an earlier CLI test would apply it before
    caplog sees the record.
    """
    return [
        r.getMessage() for r in caplog.records
        if r.pathname.endswith(_SOURCE) and r.levelno == level
    ]


def test_first_cycle_per_file_lines_are_debug(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    env = Env(tmp_path)
    for n in range(3):
        env.write(f"d{n}.md", _doc(n))
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    env.cycle()
    info = _messages(caplog, logging.INFO)
    debug = _messages(caplog, logging.DEBUG)
    assert not any(m.startswith(_PER_FILE) for m in info)
    assert sum(m.startswith("New file detected") for m in debug) == 3
    assert sum(m.startswith("Processed file") for m in debug) == 3
    summaries = [m for m in info if m.startswith("Poll cycle complete")]
    assert len(summaries) == 1 and "3 file(s) embedded" in summaries[0]


def test_changed_file_line_is_debug(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    env = Env(tmp_path)
    env.write("a.md", _doc(1))
    env.write("b.md", _doc(2))
    env.cycle()
    env.write("a.md", _doc(1, "edited"))
    caplog.clear()
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    env.cycle()
    info = _messages(caplog, logging.INFO)
    debug = _messages(caplog, logging.DEBUG)
    assert not any(m.startswith(_PER_FILE) for m in info)
    assert sum(m.startswith("File changed, re-ingesting") for m in debug) == 1
    assert any(m.startswith("Poll cycle complete") and "1 carried over" in m for m in info)


def test_removed_file_stays_info(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A removal is rare and changes what readers can find, so it stays visible."""
    env = Env(tmp_path)
    env.write("a.md", _doc(1))
    env.write("b.md", _doc(2))
    env.cycle()
    (env.docs / "b.md").unlink()
    caplog.clear()
    caplog.set_level(logging.INFO, logger=_LOGGER)
    env.cycle()
    assert any(m.startswith("File removed or no longer yields text") for m in _messages(caplog, logging.INFO))
