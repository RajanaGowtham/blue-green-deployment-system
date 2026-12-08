"""
Configuration module for the Cloud Release Platform.
Reads settings from environment variables with sensible defaults and supports
per-instance runtime loading so Blue and Green clusters stay isolated.
"""

import os
import subprocess
from datetime import datetime, timezone


def _detect_git_commit() -> str:
    """Return short HEAD SHA from local git repo if available, else 'unknown'."""
    env_commit = os.environ.get("GIT_COMMIT")
    if env_commit:
        return env_commit
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            timeout=1,
        )
        sha = out.decode("utf-8", "ignore").strip()
        return sha or "unknown"
    except Exception:
        return "unknown"


class AppConfig:
    """Application configuration loaded from environment variables."""

    # Static defaults (kept for backward compatibility)
    APP_VERSION: str = os.environ.get("APP_VERSION", "1.0.0")
    APP_ENV: str = os.environ.get("APP_ENV", "blue").lower()
    GIT_COMMIT: str = _detect_git_commit()

    # Server settings
    PORT: int = int(os.environ.get("PORT", "8000"))
    DEBUG: bool = os.environ.get("DEBUG", "false").lower() in ("true", "1", "yes")
    LOG_LEVEL: str = os.environ.get("LOG_LEVEL", "INFO").upper()

    # Deployment metadata
    DEPLOYMENT_TIMESTAMP: str = os.environ.get(
        "DEPLOYMENT_TIMESTAMP",
        datetime.now(timezone.utc).isoformat(),
    )

    @classmethod
    def load_runtime(
        cls,
        env_name: str | None = None,
        version_str: str | None = None,
        git_commit: str | None = None,
        port: int | None = None,
    ) -> dict:
        """Load fresh configuration snapshot from current environment variables."""
        resolved_env = (env_name or os.environ.get("APP_ENV", cls.APP_ENV)).strip().lower()
        resolved_version = (version_str or os.environ.get("APP_VERSION", cls.APP_VERSION)).strip()
        resolved_commit = (git_commit or _detect_git_commit()).strip()
        resolved_port = int(port if port is not None else os.environ.get("PORT", str(cls.PORT)))
        resolved_debug = os.environ.get("DEBUG", "false").lower() in ("true", "1", "yes")
        resolved_log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
        resolved_ts = os.environ.get(
            "DEPLOYMENT_TIMESTAMP",
            datetime.now(timezone.utc).isoformat(),
        )

        return {
            "app_version": resolved_version,
            "app_env": resolved_env,
            "git_commit": resolved_commit,
            "port": resolved_port,
            "debug": resolved_debug,
            "log_level": resolved_log_level,
            "deployment_timestamp": resolved_ts,
        }

    @classmethod
    def as_dict(cls) -> dict:
        """Return all configuration values as a dictionary."""
        return cls.load_runtime()
