"""ftp_sync: failures are AppErrors, never logged locally (backlog 717, rule 79).

Before app_runtime there is no boundary to report a failure, but it is still
an AppError: a missing --config-path or an unbuildable context is a
ConfigError. Inside app_runtime, having no FTP connection is a ConfigError
raised for the boundary to report. A whole connection's failure is consumed
per connection: reported once as itself, and the next connection still runs
(backlog 718).
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from rey_lib.errors.error_utils import AppError, ConfigError, FtpConnectionError, StateError

import main as ftp_main


def _args(config_path: str | None) -> SimpleNamespace:
    return SimpleNamespace(config_path=config_path, env_overrides=[], resync=True)


def test_a_missing_config_path_is_a_config_error(monkeypatch: Any) -> None:
    monkeypatch.setattr(ftp_main, "_parse_args", lambda: _args(None))
    monkeypatch.setattr(ftp_main, "apply_env_overrides", lambda *_a: None)

    with pytest.raises(ConfigError, match="--config-path is required"):
        ftp_main.main()


def test_a_raw_context_failure_is_normalised_before_any_boundary(monkeypatch: Any) -> None:
    failure = RuntimeError("disk gone")

    def broken(*_a: Any, **_k: Any) -> Any:
        raise failure

    monkeypatch.setattr(ftp_main, "_parse_args", lambda: _args("c.yaml"))
    monkeypatch.setattr(ftp_main, "apply_env_overrides", lambda *_a: None)
    monkeypatch.setattr(ftp_main, "build_ctx_from_args", broken)

    with pytest.raises(ConfigError) as raised:
        ftp_main.main()

    assert raised.value.__cause__ is failure


def test_an_app_error_building_the_context_propagates_unchanged(monkeypatch: Any) -> None:
    failure = ConfigError("bad installation")

    def broken(*_a: Any, **_k: Any) -> Any:
        raise failure

    monkeypatch.setattr(ftp_main, "_parse_args", lambda: _args("c.yaml"))
    monkeypatch.setattr(ftp_main, "apply_env_overrides", lambda *_a: None)
    monkeypatch.setattr(ftp_main, "build_ctx_from_args", broken)

    with pytest.raises(AppError) as raised:
        ftp_main.main()

    assert raised.value is failure


def test_no_ftp_connection_is_raised_not_logged(monkeypatch: Any) -> None:
    from contextlib import nullcontext

    ctx = SimpleNamespace(connections=[SimpleNamespace(name="db", ftp=None)])
    monkeypatch.setattr(ftp_main, "_parse_args", lambda: _args("c.yaml"))
    monkeypatch.setattr(ftp_main, "apply_env_overrides", lambda *_a: None)
    monkeypatch.setattr(ftp_main, "build_ctx_from_args", lambda *_a, **_k: ctx)
    monkeypatch.setattr(ftp_main, "app_runtime",
                        lambda **kw: nullcontext((kw["ctx"], object())))

    with pytest.raises(ConfigError, match="no FTP connections defined"):
        ftp_main.main()


def _launch(monkeypatch: Any, outcomes: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Drive main() through the real app_runtime with two FTP connections.

    ``outcomes`` maps a connection name to rows downloaded, or an error to raise.
    Returns the connections synced and the run's finish() calls.
    """
    from rey_lib.config import bootstrap

    synced: list[str] = []
    finished: list[str] = []
    ctx = SimpleNamespace(
        run_id="00000000-0000-4000-8000-000000000001",
        run_timestamp="20260822_000000",
        run=SimpleNamespace(run_id="r1", finish=finished.append),
        connections=[SimpleNamespace(name=name, ftp=SimpleNamespace()) for name in outcomes],
    )

    def _sync(_ctx: Any, conn: Any, resync: bool = True) -> int:
        synced.append(conn.name)
        outcome = outcomes[conn.name]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(ftp_main, "_parse_args", lambda: _args("c.yaml"))
    monkeypatch.setattr(ftp_main, "apply_env_overrides", lambda *_a: None)
    monkeypatch.setattr(ftp_main, "build_ctx_from_args", lambda *_a, **_k: ctx)
    monkeypatch.setattr(bootstrap, "build_ctx_for_app", lambda *_a, **kw: kw.get("ctx", ctx))
    # What the real build_ctx_for_app leaves for the run log: the logging
    # writer its configuration assembled (a database output with no Control).
    from rey_lib.logs.app_logger import AppLogger
    from rey_lib.logs.log_record_builder import LogRecordBuilder
    from rey_lib.logs.log_writer import DatabaseLogWriter, LogWriter

    monkeypatch.setattr(AppLogger, "_writer",
                        LogWriter("db", database=DatabaseLogWriter(control=None)))
    monkeypatch.setattr(AppLogger, "_builder",
                        LogRecordBuilder(run_id=1, run_timestamp="20260822_000000"))
    monkeypatch.setattr(ftp_main, "_validate_connection_secrets", lambda *_a: None)
    monkeypatch.setattr(ftp_main, "run_sync", _sync)
    return synced, finished


@pytest.mark.parametrize("error", [
    FtpConnectionError("login refused"), StateError("state unreadable"),
    ConfigError("no state file configured"),
])
def test_a_failed_connection_is_reported_once_and_the_next_still_runs(
    monkeypatch: Any, caplog: pytest.LogCaptureFixture, error: AppError,
) -> None:
    synced, finished = _launch(monkeypatch, {"first": error, "second": 3})

    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as raised:
        ftp_main.main()

    assert synced == ["first", "second"]
    assert raised.value.code == 1
    assert finished == ["FAILED"]
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1                       # no aggregate ERROR
    assert errors[0].exc_info[1] is error         # the exact AppError
    assert errors[0].getMessage() == "syncing connection first"


def test_every_connection_succeeding_finishes_the_run_succeeded(monkeypatch: Any) -> None:
    synced, finished = _launch(monkeypatch, {"first": 1, "second": 2})

    with pytest.raises(SystemExit) as raised:
        ftp_main.main()

    assert synced == ["first", "second"]
    assert raised.value.code == 0
    assert finished == ["SUCCEEDED"]
