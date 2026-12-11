"""Tests for the BigPanDA fetcher's output (S-33.1 – S-33.3).

* S-33.1: a failed queue is one WARNING line — the status and response
  excerpt for an HTTP error, the exception for anything else (traceback at
  DEBUG) — and every cycle ends with one summary line.
* S-33.2: after :data:`AUTH_FAILURE_LIMIT` consecutive 401/403 responses the
  cycle stops with one ERROR line.
* S-33.3: the queue list is a count at INFO and in full at DEBUG.

Responses are real :class:`requests.Response` objects, so the fetcher's own
``raise_for_status`` produces the :class:`requests.HTTPError` it handles in
production.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

import duckdb
import pytest
import requests

from bamboo_mcp_services.agents.ingestion_agent.agent import (
    BigPandaJobsConfig,
    IngestionAgent,
    IngestionAgentConfig,
)
from bamboo_mcp_services.agents.ingestion_agent.bigpanda_jobs_fetcher import (
    AUTH_FAILURE_LIMIT,
    BigPandaJobsFetcher,
    CycleSummary,
    failure_kind,
    http_status,
    response_excerpt,
)
from bamboo_mcp_services.common.storage.schema import apply_schema

_GET = "bamboo_mcp_services.agents.ingestion_agent.bigpanda_jobs_fetcher.requests.get"
_LOGGER = "bamboo_mcp_services.agents.ingestion_agent.bigpanda_jobs_fetcher"


def _response(status: int, body: str = '{"error": "No token provided"}',
              content_type: str = "application/json") -> requests.Response:
    """Build a real response object with *status* and *body*."""
    r = requests.Response()
    r.status_code = status
    r._content = body.encode()
    r.headers["Content-Type"] = content_type
    r.url = "https://bigpanda.cern.ch/jobs/?computingsite=Q&json&hours=1"
    return r


def _ok() -> requests.Response:
    return _response(200, json.dumps({"jobs": [], "selectionsummary": [], "errsByCount": []}))


@pytest.fixture
def conn() -> Iterator[duckdb.DuckDBPyConnection]:
    """In-memory DuckDB connection with the schema applied."""
    c = duckdb.connect(":memory:")
    apply_schema(c)
    yield c
    c.close()


def _fetcher(conn: duckdb.DuckDBPyConnection, n: int) -> BigPandaJobsFetcher:
    return BigPandaJobsFetcher(
        conn=conn, queues=[f"Q{i}" for i in range(n)], cycle_interval_s=1800, inter_queue_delay_s=0,
    )


def _run(fetcher: BigPandaJobsFetcher, outcomes: list[object]) -> list[str]:
    """Run one forced one-shot cycle where queue *i* gets ``outcomes[i]``.

    An outcome is a :class:`requests.Response` (returned) or an exception
    (raised).  Returns the queues that were requested.
    """
    requested: list[str] = []
    by_queue = dict(zip(fetcher.queues, outcomes))

    def fake_get(url: str, **_: object) -> requests.Response:
        queue = url.split("computingsite=")[1].split("&")[0]
        requested.append(queue)
        outcome = by_queue[queue]
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, requests.Response)
        return outcome

    with patch(_GET, side_effect=fake_get):
        fetcher.run_cycle(force=True, one_shot=True)
    return requested


def _records(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _LOGGER and r.levelno == level]


def _summary_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if "cycle complete" in r.getMessage()]


# ---------------------------------------------------------------------------
# S-33.1 — one line per failed queue, one summary per cycle
# ---------------------------------------------------------------------------


def test_http_error_is_one_warning_without_traceback(conn, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    _run(_fetcher(conn, 1), [_response(401)])
    warnings = [r for r in _records(caplog, logging.WARNING) if "failed:" in r.getMessage()]
    assert len(warnings) == 1
    assert warnings[0].getMessage() == "BigPandaJobsFetcher: queue Q0 failed: HTTP 401 (No token provided)"
    assert all(r.exc_info is None for r in caplog.records if r.name == _LOGGER)
    assert _records(caplog, logging.ERROR) == []


def test_http_error_with_empty_body_has_no_parentheses(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    _run(_fetcher(conn, 1), [_response(502, "")])
    warnings = [r.getMessage() for r in _records(caplog, logging.WARNING) if "failed:" in r.getMessage()]
    assert warnings == ["BigPandaJobsFetcher: queue Q0 failed: HTTP 502"]


def test_other_exception_is_one_warning_with_traceback_at_debug(conn, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    _run(_fetcher(conn, 1), [requests.ConnectionError("Name or service not known\nsecond line")])
    warnings = [r for r in _records(caplog, logging.WARNING) if "failed:" in r.getMessage()]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert msg == "BigPandaJobsFetcher: queue Q0 failed: ConnectionError: Name or service not known second line"
    assert warnings[0].exc_info is None
    tracebacks = [r for r in _records(caplog, logging.DEBUG) if r.exc_info]
    assert len(tracebacks) == 1


def test_traceback_not_shown_at_info(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    _run(_fetcher(conn, 1), [ValueError("bad payload")])
    assert all(r.exc_info is None for r in caplog.records)
    assert "Traceback" not in caplog.text


def test_summary_line_clean_cycle_is_info(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    fetcher = _fetcher(conn, 2)
    _run(fetcher, [_ok(), _ok()])
    summaries = _summary_lines(caplog)
    assert len(summaries) == 1
    assert summaries[0].levelno == logging.INFO
    assert summaries[0].getMessage().endswith("ok=2 failed=0")
    assert fetcher.last_cycle_summary is not None and fetcher.last_cycle_summary.ok == 2


def test_summary_line_counts_failures_by_kind(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    fetcher = _fetcher(conn, 4)
    _run(fetcher, [_ok(), _response(503, "busy"), _response(503, "busy"), requests.Timeout("t")])
    summaries = _summary_lines(caplog)
    assert len(summaries) == 1
    assert summaries[0].levelno == logging.WARNING
    assert summaries[0].getMessage().endswith("ok=1 failed=3 (HTTP 503: 2, Timeout: 1)")


def test_failed_queues_do_not_stop_the_cycle(conn) -> None:
    fetcher = _fetcher(conn, 3)
    requested = _run(fetcher, [_response(500, "x"), requests.ConnectionError("c"), _ok()])
    assert requested == ["Q0", "Q1", "Q2"]


# ---------------------------------------------------------------------------
# S-33.2 — stop after consecutive credential rejections
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_consecutive_auth_failures_stop_the_cycle(conn, caplog, status: int) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    fetcher = _fetcher(conn, AUTH_FAILURE_LIMIT + 3)
    requested = _run(fetcher, [_response(status)] * (AUTH_FAILURE_LIMIT + 3))
    assert len(requested) == AUTH_FAILURE_LIMIT
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    assert f"{AUTH_FAILURE_LIMIT} consecutive queues rejected with HTTP {status}" in errors[0].getMessage()
    assert "3 of 8 queues not attempted" in errors[0].getMessage()
    summary = fetcher.last_cycle_summary
    assert summary is not None
    assert summary.not_attempted == 3
    assert summary.stopped_on_status == status
    assert _summary_lines(caplog)[-1].getMessage().endswith(
        f"failed={AUTH_FAILURE_LIMIT} (HTTP {status}: {AUTH_FAILURE_LIMIT}) not_attempted=3"
    )


def test_one_below_the_limit_does_not_stop(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    fetcher = _fetcher(conn, AUTH_FAILURE_LIMIT)
    outcomes: list[object] = [*([_response(401)] * (AUTH_FAILURE_LIMIT - 1)), _ok()]
    requested = _run(fetcher, outcomes)
    assert len(requested) == AUTH_FAILURE_LIMIT
    assert _records(caplog, logging.ERROR) == []


def test_limit_reached_on_last_queue_stops_with_nothing_left(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    fetcher = _fetcher(conn, AUTH_FAILURE_LIMIT)
    _run(fetcher, [_response(401)] * AUTH_FAILURE_LIMIT)
    assert len(_records(caplog, logging.ERROR)) == 1
    assert fetcher.last_cycle_summary is not None
    assert fetcher.last_cycle_summary.not_attempted == 0


def test_other_http_errors_do_not_count(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    n = AUTH_FAILURE_LIMIT + 2
    requested = _run(_fetcher(conn, n), [_response(404, "nope")] * n)
    assert len(requested) == n
    assert _records(caplog, logging.ERROR) == []


def test_mixed_401_and_403_count_together(conn) -> None:
    n = AUTH_FAILURE_LIMIT + 2
    outcomes: list[object] = [_response(401 if i % 2 else 403) for i in range(n)]
    assert len(_run(_fetcher(conn, n), outcomes)) == AUTH_FAILURE_LIMIT


@pytest.mark.parametrize("interruption", ["success", "server_error", "exception"])
def test_any_other_outcome_resets_the_count(conn, caplog, interruption: str) -> None:
    """Four rejections, something else, four rejections: never five in a row."""
    caplog.set_level(logging.INFO, logger=_LOGGER)
    middle: object = {
        "success": _ok(),
        "server_error": _response(500, "oops"),
        "exception": requests.ConnectionError("c"),
    }[interruption]
    before = [_response(401)] * (AUTH_FAILURE_LIMIT - 1)
    outcomes: list[object] = [*before, middle, *before]
    fetcher = _fetcher(conn, len(outcomes))
    requested = _run(fetcher, outcomes)
    assert len(requested) == len(outcomes)
    assert _records(caplog, logging.ERROR) == []


def test_stopping_skips_the_inter_queue_sleep(conn) -> None:
    fetcher = BigPandaJobsFetcher(
        conn=conn, queues=[f"Q{i}" for i in range(AUTH_FAILURE_LIMIT + 2)], inter_queue_delay_s=60,
    )
    with patch(_GET, return_value=_response(401)), \
            patch.object(fetcher, "_interruptible_sleep") as sleep:
        fetcher.run_cycle(force=True, one_shot=False)
    # A sleep follows each of the first LIMIT-1 queues; none after the stop.
    assert sleep.call_count == AUTH_FAILURE_LIMIT - 1


def test_next_cycle_tries_again(conn) -> None:
    fetcher = _fetcher(conn, AUTH_FAILURE_LIMIT + 1)
    assert len(_run(fetcher, [_response(401)] * (AUTH_FAILURE_LIMIT + 1))) == AUTH_FAILURE_LIMIT
    assert len(_run(fetcher, [_ok()] * (AUTH_FAILURE_LIMIT + 1))) == AUTH_FAILURE_LIMIT + 1


# ---------------------------------------------------------------------------
# S-33.3 — the queue list is a count at INFO
# ---------------------------------------------------------------------------


def test_cycle_start_logs_count_not_names_at_info(conn, caplog) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    fetcher = BigPandaJobsFetcher(conn=conn, queues=["ALPHA_SITE", "BETA_SITE"])
    with patch(_GET, return_value=_ok()):
        fetcher.run_cycle(force=True, one_shot=True)
    starts = [r.getMessage() for r in caplog.records if "starting cycle" in r.getMessage()]
    assert starts == ["BigPandaJobsFetcher: starting cycle for 2 queues"]


def test_cycle_start_lists_names_at_debug(conn, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    fetcher = BigPandaJobsFetcher(conn=conn, queues=["ALPHA_SITE", "BETA_SITE"])
    with patch(_GET, return_value=_ok()):
        fetcher.run_cycle(force=True, one_shot=True)
    debug = [r.getMessage() for r in _records(caplog, logging.DEBUG)]
    assert any("ALPHA_SITE" in m and "BETA_SITE" in m for m in debug)


def test_agent_enabled_line_logs_count(caplog, tmp_path: Path) -> None:
    agent_logger = "bamboo_mcp_services.agents.ingestion_agent.agent"
    caplog.set_level(logging.DEBUG, logger=agent_logger)
    config = IngestionAgentConfig(
        sources=[],
        duckdb_path=str(tmp_path / "jobs.duckdb"),
        bigpanda_jobs=BigPandaJobsConfig(queues=["ALPHA_SITE", "BETA_SITE", "GAMMA_SITE"]),
    )
    agent = IngestionAgent(config=config)
    agent.start()
    try:
        mine = [r for r in caplog.records if r.name == agent_logger]
        info = [r.getMessage() for r in mine if r.levelno == logging.INFO]
        enabled = [m for m in info if "fetcher enabled" in m]
        assert len(enabled) == 1 and "queues=3 " in enabled[0]
        assert not any("ALPHA_SITE" in m for m in info)
        assert any("ALPHA_SITE" in r.getMessage() for r in mine if r.levelno == logging.DEBUG)
    finally:
        agent.stop()


def test_cli_configuration_line_logs_count(caplog, tmp_path: Path) -> None:
    from bamboo_mcp_services.agents.ingestion_agent import cli

    cfg = tmp_path / "ingestion.yaml"
    cfg.write_text(
        "duckdb_path: ':memory:'\n"
        "bigpanda_jobs:\n  enabled: false\n  queues: [ALPHA_SITE, BETA_SITE]\n"
    )
    caplog.set_level(logging.INFO, logger=cli.logger.name)
    with patch.object(cli, "configure_logging"), patch.object(IngestionAgent, "tick_once"):
        assert cli.main(["--config", str(cfg), "--once", "--log-file", ""]) == 0
    config_lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Configuration:")]
    assert len(config_lines) == 1
    assert "bigpanda_jobs.queues=2 listed" in config_lines[0]
    assert "ALPHA_SITE" not in caplog.text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_response_excerpt_variants() -> None:
    assert response_excerpt(None) == ""
    html = _response(302, "<html><body>login</body></html>", "text/html; charset=utf-8")
    assert response_excerpt(html) == "HTML page"
    long = response_excerpt(_response(500, "x" * 500, "text/plain"))
    assert long.endswith("…") and len(long) == 121
    assert response_excerpt(_response(401, '{"error": "No token provided"}')) == "No token provided"
    assert response_excerpt(_response(401, '{"detail": "Invalid ATLAS IAM token"}')) == "Invalid ATLAS IAM token"
    assert response_excerpt(_response(400, '  {"other":\n 1}  ')) == '{"other": 1}'
    assert response_excerpt(_response(400, '["a list"]')) == '["a list"]'


def test_failure_kind_and_http_status() -> None:
    err = requests.HTTPError(response=_response(403))
    assert http_status(err) == 403 and failure_kind(err) == "HTTP 403"
    assert http_status(requests.HTTPError("no response")) is None
    assert failure_kind(requests.HTTPError("no response")) == "HTTPError"
    assert http_status(ValueError("x")) is None and failure_kind(ValueError("x")) == "ValueError"


def test_cycle_summary_describe() -> None:
    s = CycleSummary(total=4, ok=1)
    assert s.describe() == "ok=1 failed=0"
    s.failures["HTTP 401"] += 2
    s.failures["Timeout"] += 1
    s.not_attempted = 1
    assert s.failed == 3
    assert s.describe() == "ok=1 failed=3 (HTTP 401: 2, Timeout: 1) not_attempted=1"
