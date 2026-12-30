"""Connectors: let other AIs and programs talk to Genie, both ways (docs/08)."""
from .hub import Hub, hub
from .store import LEVELS, PERMS, ConnectorError, Store, store

__all__ = ["Hub", "hub", "Store", "store", "ConnectorError", "LEVELS", "PERMS"]
