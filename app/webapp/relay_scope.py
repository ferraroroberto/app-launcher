"""Which skills a Telegram relay profile may reach, and where its chats' threads go.

Every profile reaches its own skill. Only a ``general`` profile can carry a
``cross_skill`` allow-list (:mod:`src.launching.channel_profiles`), and only such
a profile records threads. Used by the relay routes
(:mod:`app.webapp.routers.life_os.life_os_relay`) and the cross-skill route
(:mod:`app.webapp.routers.life_os.life_os_relay_route`).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

from app.webapp.route_pools import LIFE_OS_FILES, run_on
from src.launching.channel_profiles import ChannelProfile, load_channel_profiles
from src.life_os import relay_registry
from src.life_os.layout import LifeOsLayout
from src.skill_repo.skills import Skill
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)


def registry_skill(profile: ChannelProfile, skill: Skill) -> str:
    """The registry entry's ``skill``: ``""`` for the profile's own."""
    return "" if skill.id == profile.skill else skill.id


def skill_fields(profile: ChannelProfile, skill: Skill,
                 profiles_path: Optional[Path]) -> Dict[str, str]:
    """``skill`` and the ``skill_label`` shown before a reply from another skill:
    the name of that skill's own bot, else the skill's. ``{}`` for its own."""
    if skill.id == profile.skill:
        return {}
    profiles, _problems = load_channel_profiles(profiles_path)
    label = next((p.label for p in profiles if p.skill == skill.id), skill.name)
    return {"skill": skill.id, "skill_label": label}


async def allowed_skills(cfg: WebappConfig, profile: ChannelProfile, own: Skill) -> List[Skill]:
    """The profile's own skill, then the allow-listed ones the scan finds."""
    if not profile.cross_skill:
        return [own]
    layout = LifeOsLayout.from_config(cfg)
    found = {s.id: s for s in await run_on(LIFE_OS_FILES, layout.skills)}
    ids = dict.fromkeys((profile.skill, *profile.cross_skill))
    return [found[i] for i in ids if i in found]


async def record_thread(profile: ChannelProfile, skill: Skill, chat: str, sid: str,
                        conversation: str, title: str) -> None:
    """Make ``sid`` the chat's current thread, for a profile that can route.

    A failed write is logged and the call goes on: the message still reaches
    the right session, and a follow-up that finds no thread asks the owner."""
    if not (chat and sid and profile.cross_skill):
        return
    try:
        await run_on(LIFE_OS_FILES, relay_registry.set_thread, profile.id, chat, skill.id, sid,
                     conversation, title, time.time())
    except OSError as exc:
        logger.warning(f"⚠️ relay {profile.id}: thread not saved for {sid[:8]} "
                       f"({exc.__class__.__name__})")
