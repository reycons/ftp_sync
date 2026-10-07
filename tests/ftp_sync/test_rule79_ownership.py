"""ftp_sync: failures are AppErrors, never logged locally (backlog 717, rule 79).

Before app_runtime there is no boundary to report a failure, but it is still
an AppError: a missing --config-path or an unbuildable context is a
ConfigError. Inside app_runtime, having no FTP connection is a ConfigError
raised for the boundary to report. The dead per-connection catch reports
nothing (backlog 718).
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest

from rey_lib.errors.error_utils import AppError, ConfigError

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


def test_the_dead_per_connection_catch_reports_nothing() -> None:
    """Nothing raises FtpSyncError (backlog 718): no report is pretended there."""
    source = inspect.getsource(ftp_main.main)

    assert ".report(" not in source
    assert "_logger.error(" not in source
