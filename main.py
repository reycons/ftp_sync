"""ftp_sync entry point.

Orchestration only: parse CLI arguments, build context, inject secrets,
run sync for every configured connection.

No business logic lives here.

Usage:
    python main.py --config-path /path/to/configs/v01/config.yaml
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Pre-parse --config-path / --config-dir and call load_dotenv before other imports.
from rey_lib.config.cli import preparse_config_args
preparse_config_args()

from rey_lib.config.cli import add_config_args, apply_env_overrides, build_ctx_from_args
from rey_lib.ftp.sync_engine import run_sync
from rey_lib.config.bootstrap import app_runtime
from rey_lib.errors.error_utils import (
    AppError,
    ConfigError,
    FtpConnectionError,
    StateError,
)
from rey_lib.logs import AppLogger


# Project root is the directory containing this file.
_PROJECT_ROOT = Path(__file__).parent
APP_NAME = "ftp_sync"


def main() -> None:
    """Entry point: load config, inject secrets, run sync for every connection."""
    args = _parse_args()
    apply_env_overrides(args.env_overrides)

    # Build ctx — loads all YAML files under config/, resolves paths.
    # Before app_runtime there is no boundary to report a failure, but a
    # failure is still an AppError -- normalised, never logged here (rule 79).
    if not args.config_path:
        raise ConfigError("--config-path is required.")
    try:
        ctx = build_ctx_from_args(args, app_name=APP_NAME)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001 -- normalised, not reported (rule 79)
        raise ConfigError("the ftp_sync context could not be built") from exc

    # Initialise logging — one log file per run, named with timestamp.
    # app_runtime is the process boundary: it composes the context and,
    # when this block exits, collects the shared runtime objects it
    # created. It encloses everything below, so any existing finalization
    # runs while those objects are still live and collection happens after.
    with app_runtime(ctx=ctx, operation="sync", on_terminate="ABORTED") as (ctx, run_log):
        _logger = AppLogger(__name__)
        _logger.info("=== ftp_sync starting ===")

        # The connections registry is shared: it may hold database connections
        # (provider block) alongside FTP jobs. Process only entries that define an
        # ftp configuration block.
        all_connections = getattr(ctx, "connections", [])
        connections = [c for c in all_connections if getattr(c, "ftp", None) is not None]

        skipped = len(all_connections) - len(connections)
        if skipped:
            _logger.info("Skipping %d non-FTP connection(s) with no ftp block.", skipped)

        if not connections:
            # The operation cannot run: raised, reported once at the boundary.
            raise ConfigError("no FTP connections defined in config")

        # FTP credentials are resolved by build_ctx via env.<name> references.
        # Validate and warn when required values are missing.
        for conn in connections:
            _validate_connection_secrets(conn, _logger)

        # Run sync for every connection sequentially.
        total         = 0
        conn_failed   = 0
        for conn in connections:
            try:
                downloaded = run_sync(ctx, conn, resync=args.resync)
                total += downloaded
            except (FtpConnectionError, StateError, ConfigError) as exc:
                # A whole connection failed. Connections are independent jobs,
                # so this one is abandoned and the next still runs: the failure
                # is consumed here and reported here, as its own AppError
                # (rule 79, backlog 718). Per-file failures never reach this --
                # run_sync retries or abandons them itself.
                exc.report(f"syncing connection {conn.name}", source=__name__)
                conn_failed += 1

        _logger.info(
            "=== ftp_sync finished — total downloaded: %d, failed connections: %d ===",
            total, conn_failed,
        )
        # Exit non-zero if any connection failed entirely — individual file failures
        # are queued for retry and do not affect the exit code here. Inside
        # app_runtime, so the run is recorded FAILED; each failed connection was
        # already reported above, so no aggregate ERROR is written.
        sys.exit(0 if conn_failed == 0 else 1)


def _parse_args() -> argparse.Namespace:
    """Parse and return CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Download new or updated files from all configured FTP connections."
    )
    add_config_args(parser)
    resync_group = parser.add_mutually_exclusive_group()
    resync_group.add_argument(
        "--resync",
        dest="resync",
        action="store_true",
        default=True,
        help="Check every remote file against state (default).",
    )
    resync_group.add_argument(
        "--no-resync",
        dest="resync",
        action="store_false",
        help=(
            "Use the high-water mark stamp to skip files older than the last run. "
            "Faster for routine runs on large remote directories."
        ),
    )
    return parser.parse_args()


def _validate_connection_secrets(conn: object, _logger: object) -> None:
    """Warn if resolved FTP user/password are missing for a connection."""
    user = getattr(conn.ftp, "user", "")
    password = getattr(conn.ftp, "password", "")

    if not user:
        _logger.warning("No FTP user resolved for connection '%s'.", conn.name)
    if not password:
        _logger.warning("No FTP password resolved for connection '%s'.", conn.name)


if __name__ == "__main__":
    main()
