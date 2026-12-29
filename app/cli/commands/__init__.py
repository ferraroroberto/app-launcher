"""CLI subcommand registry."""

from .base import BaseCommand
from .health_cmd import HealthCommand
from .life_os_zombie_cmd import LifeOsZombieCommand
from .perf_summary_cmd import PerfSummaryCommand
from .run_job_cmd import RunJobCommand
from .scan_cmd import ScanCommand
from .session_host_cmd import SessionHostCommand
from .tray_cmd import TrayCommand
from .usage_export_cmd import UsageExportCommand
from .voice_connector_cmd import VoiceConnectorCommand
from .webapp_cmd import WebappCommand

COMMANDS = {
    "tray": TrayCommand,
    "webapp": WebappCommand,
    "scan": ScanCommand,
    "session-host": SessionHostCommand,
    "run-job": RunJobCommand,
    "usage-export": UsageExportCommand,
    "perf-summary": PerfSummaryCommand,
    "life-os-zombie-cleanup": LifeOsZombieCommand,  # term-app-exempt: the command a live Job runs
    "health": HealthCommand,
    "voice-connector": VoiceConnectorCommand,
}


def get_command(name: str):
    return COMMANDS.get(name)


__all__ = ["BaseCommand", "COMMANDS", "get_command"]
