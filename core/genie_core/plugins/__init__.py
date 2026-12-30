"""Plugins (docs/11): a folder with a `genie-plugin.json` that adds tools, skills, prompt pieces, settings and voice
commands to Genie through declared contribution points — installed with the user's OK, switched on / off, removed.

    manifest.py       parse + validate `genie-plugin.json`, package safety (paths, sizes, zip), conflicts
    registry.py       `Support/plugins/registry.json` (0600) and the folders: <id>/<version>/, <id>/next/, <id>/data/
    manager.py        PluginManager: discover, preview / install / approve, enable / disable, update (.next, diff,
                      migrate, rollback), uninstall; card display / buttons, card sets, services, themes
    contributions.py  what an active plugin puts into the toolbox, skills, prompts, settings and the front's prefixes
    cards.py          card templates with {{$slots}}, card sets (presets)

P0 is the declarative skeleton (tools · skills · prompts · settings · front.commands); P1 adds card packs (cards,
cardSets, kind "card" tools), services, themes, the built-in presets and update diffs. The code runtime, events and
automations (P2) have reserved names in the manifest but are refused for now.
"""
from __future__ import annotations

from .manifest import ManifestError, validate_dir
from .manager import PluginError, PluginManager

# `plugins.manager` is the module (manager.manager() is the singleton, manager.peek() the one in play, if any)
__all__ = ["ManifestError", "PluginError", "PluginManager", "validate_dir"]
