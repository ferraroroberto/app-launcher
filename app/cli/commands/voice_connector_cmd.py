"""`voice-connector` subcommand — run the voice connector's MCP listener.

The tray starts this while ``voice_connector.enabled`` is true in
``config/webapp_config.json``; it exits at once, saying so, when it is off.
"""

from __future__ import annotations

import argparse
import logging

from .base import BaseCommand

logger = logging.getLogger(__name__)


class VoiceConnectorCommand(BaseCommand):
    @classmethod
    def add_parser(cls, subparsers: argparse._SubParsersAction) -> None:
        subparsers.add_parser(
            "voice-connector",
            help="Run the voice connector (MCP for vendor voice modes, loopback only)",
        )

    def execute(self, args: argparse.Namespace) -> int:
        from app.webapp.voice_connector.server import run_voice_connector
        from src.voice_connector.standing.config import parse
        from src.webapp_config import load_webapp_config

        cfg = load_webapp_config()
        return run_voice_connector(parse(cfg.voice_connector), cfg.port)
