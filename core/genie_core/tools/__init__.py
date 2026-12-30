from .registry import Registry, Tool, ToolContext, ToolError, ToolOutput, to_text


def build_registry() -> Registry:
    from .. import toolbox
    from . import claude_code, connectors, coord, desktop, feishu, info, manage, mind, prefs, shell, vault
    reg = Registry()
    desktop.register(reg)
    coord.register(reg)
    mind.register(reg)
    prefs.register(reg)
    info.register(reg)
    connectors.register(reg)
    manage.register(reg)
    shell.register(reg)
    claude_code.register(reg)
    vault.register(reg)
    feishu.register(reg)
    box = toolbox.store()            # docs/07 · 工具与技能: custom tools in, switched-off built-ins out
    reg.dynamic = lambda: box.brain_tools() + plugin_tools()
    reg.disabled = box.disabled_builtins
    from ..plugins import manager as plugins_mod
    pm = plugins_mod.peek()
    if pm is not None and pm.registry_names is None:   # docs/11: plugins check their tool names against these
        pm.registry_names = lambda: {t.name for t in reg}
    return reg


def plugin_tools() -> list[Tool]:
    """Tools of enabled plugins (docs/11 §4.1), re-read every step like custom tools."""
    from ..plugins import manager as plugins_mod
    pm = plugins_mod.peek()
    return pm.brain_tools() if pm is not None else []


__all__ = ["Registry", "Tool", "ToolContext", "ToolError", "ToolOutput", "to_text", "build_registry"]
