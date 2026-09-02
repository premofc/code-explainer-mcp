"""Global logger setup for the codeanalyser MCP server.

Provides a single configured logger that all modules share. Logs go to
stderr (so they don't interfere with stdio MCP communication, which uses
stdout). The log level is controlled by the ``CODEANALYSER_LOG_LEVEL``
env var (default: INFO).
"""

from __future__ import annotations

import logging
import os
import sys

LOG_NAME = "codeanalyser"
LOG_FORMAT = "%(asctime)s | %(name)s | %(levelname)s | %(funcName)s:%(lineno)d | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _get_level() -> int:
    """Read the log level from the env var, defaulting to INFO."""
    raw = os.environ.get("CODEANALYSER_LOG_LEVEL", "INFO").upper()
    return _LEVELS.get(raw, logging.INFO)


def setup_logger(name: str = LOG_NAME) -> logging.Logger:
    """Configure and return the global logger.

    Idempotent: calling it multiple times will not add duplicate handlers.
    Logs are written to stderr (MCP stdio transport uses stdout for
    protocol messages, so stderr is safe for logging).
    """
    logger = logging.getLogger(name)

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT))
        logger.addHandler(handler)

    logger.setLevel(_get_level())
    logger.propagate = False  # avoid double-logging via root logger
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Get a child logger under the main codeanalyser logger.

    Use this in any module::

        from ..common.logger import get_logger
        logger = get_logger(__name__)
    """
    base = setup_logger()
    if name and name != LOG_NAME:
        return base.getChild(name.replace("codeanalyser_mcp.", "").replace("codeanalyser_mcp", ""))
    return base
