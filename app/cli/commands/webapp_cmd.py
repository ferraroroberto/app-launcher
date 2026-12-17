"""`webapp` subcommand — run the FastAPI server in the foreground."""

from __future__ import annotations

import argparse
import logging
import os

from .base import BaseCommand

logger = logging.getLogger(__name__)


class WebappCommand(BaseCommand):
    @classmethod
    def add_parser(cls, subparsers: argparse._SubParsersAction) -> None:
        p = subparsers.add_parser(
            "webapp",
            help="Run the FastAPI webapp in the foreground (no tray)",
        )
        p.add_argument("--port", type=int, default=None, help="Override port")

    def execute(self, args: argparse.Namespace) -> int:
        # Lazy imports so a plain `webapp` subcommand doesn't drag pystray in.
        from app.webapp import serve
        from app.webapp.bind import BIND_STATE_ENV, resolve_bind
        from app.webapp.event_loop import selector_loop_factory
        from app.webapp.manager import load_config
        from src.webapp_config import load_webapp_config

        port = args.port or load_webapp_config().port
        bind = resolve_bind(port, load_config(self.config.webapp).remote_access)
        # The server is loaded in this process, so this is what Settings reads.
        os.environ[BIND_STATE_ENV] = bind.state

        logger.info(f"🚀 launcher webapp on {bind.local_url} (remote access: {bind.state})")
        serve.run(
            bind.host,
            bind.port,
            certfile=str(bind.cert) if bind.cert else None,
            keyfile=str(bind.key) if bind.key else None,
            log_level="info",
            loop_factory=selector_loop_factory,
        )
        return 0
