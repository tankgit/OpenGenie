"""genie-core entry point.

    python -m genie_core run            # connect to OpenGenie.app and serve requests (default)
    python -m genie_core demo <name>    # visual/hands demos without the LLM (see demos.py)
    python -m genie_core check          # verify the app bridge and the backend model connection
    python -m genie_core plugin …       # plugins (docs/11): validate / list / install / enable / disable / uninstall
"""
from __future__ import annotations

import argparse
import asyncio
import os
import signal
import logging
import sys
import time

from . import config as config_mod
from . import connectors, settings
from .bridge import Bridge, BridgeError
from .brain import Brain, BrainLLM
from .conductor import Conductor
from .front import TextFront
from .lifecycle import OwnershipError, core_lock, discover_app, watch_parent
from .rpc import SettingsRPC
from .tools import build_registry


def _o5_front(bridge: Bridge):
    """The duplex front unless turned off in settings (front.enabled / GENIE_FRONT=text). Without an endpoint and key
    it waits in state "unconfigured" (the mist speaks meanwhile) until they are filled in."""
    from .o5 import O5Config
    from .o5.front import O5Front, asr_from_settings
    if not settings.get("front.enabled"):
        return None
    return O5Front(O5Config.from_settings(), bridge, asr_from_settings())


async def serve(cfg: config_mod.Config, app_pid: int) -> None:
    bridge = Bridge(cfg.bridge_file)
    llm = BrainLLM(cfg)
    from .plugins import manager as plugins_mod
    pm = plugins_mod.manager()     # docs/11: plugins in before the registry, so it knows their names
    registry = build_registry()
    pm.services_live = True        # plugin card services register with services.py here (never from the CLI)
    try:
        pm.load()              # a broken plugin is skipped (state error), never stops Genie
    except Exception:  # noqa: BLE001
        logging.exception("plugins: loading failed")
    brain = Brain(llm, registry, settings.brain_prompt, max_steps=cfg.max_steps)
    o5 = _o5_front(bridge)
    conductor = Conductor(cfg, bridge, brain, o5 or TextFront(bridge))
    conductor.attach()
    # Skydive fast lane (docs/12): off unless GENIE_SKYDIVE is set. Values: "1" or "on" = instant commands only
    # (English + Chinese aliases); add "planner" to let the Brain's model stream line commands; add "dry-run" to
    # plan without touching the app. Optional tunables: GENIE_SKYDIVE_SCROLL_SCALE (0.1-5, default 1.03: Hands
    # truncates dy to multiples of the animation step count) and
    # GENIE_SKYDIVE_SETTLE_MS (0-2000 ms pause after each act.*, default 0),
    # and GENIE_SKYDIVE_BATCH_GAP_MS (0-500 ms between stable keyboard-batch actions).
    sk = (os.environ.get("GENIE_SKYDIVE") or "").strip().lower()
    if not settings.chat_only() and sk and sk not in ("0", "off", "false"):
        from .skydive import FastLane
        from .skydive.native import register_finder

        def _env_num(name: str, default, lo, hi, cast=float):
            try:
                return max(lo, min(hi, cast(os.environ.get(name) or default)))
            except ValueError:
                return default

        tokens = {t.strip() for t in sk.split(",")}
        scale = _env_num("GENIE_SKYDIVE_SCROLL_SCALE", 1.03, 0.1, 5.0)
        settle = _env_num("GENIE_SKYDIVE_SETTLE_MS", 0, 0, 2000, int)
        fast_mode = (os.environ.get("GENIE_SKYDIVE_MODE") or os.environ.get("SKYDIVE_MODE") or "").strip().lower()
        batch_default = 35 if fast_mode in {"fast", "peer_fast", "fast_v1"} else 0
        batch_gap = _env_num("GENIE_SKYDIVE_BATCH_GAP_MS", batch_default, 0, 500, int)
        lead_raw = (os.environ.get("GENIE_SKYDIVE_CLICK_LEAD_MS") or "").strip()
        lead = _env_num("GENIE_SKYDIVE_CLICK_LEAD_MS", 0, 0, 2000, int) if lead_raw else 70
        turns = _env_num("GENIE_SKYDIVE_PLANNER_TURNS", 5, 1, 12, int)
        max_dim = _env_num("GENIE_SKYDIVE_PLANNER_MAX_DIM", 1280, 480, 2400, int)
        ax_on = (os.environ.get("GENIE_SKYDIVE_PLANNER_AX") or "1").strip().lower() not in ("0", "off", "false")
        # Separate streaming client, shared live model settings. No request until the queue needs a model.
        action_llm = BrainLLM(cfg)
        conductor.action_brain = Brain(action_llm, registry, settings.brain_prompt, max_steps=cfg.max_steps)
        conductor.skydive = FastLane(bridge, native=True, browser=None, dry_run="dry-run" in tokens, llm=action_llm, planner="planner" in tokens,
                                     scroll_scale=scale, settle_ms=settle, click_lead_ms=lead,
                                     batch_gap_ms=batch_gap,
                                     planner_turns=turns, planner_max_dim=max_dim, planner_ax=ax_on,
                                     foreground_cua=True)
        planner_engine = (os.environ.get("GENIE_SKYDIVE_ENGINE") or ("livepilot" if fast_mode in {"peer_fast", "livepilot"} else "legacy")).strip().lower()
        if "planner" in tokens and planner_engine not in {"legacy", "freefall", "old"}:
            conductor.skydive.enable_livepilot(cfg)
            from .skydive.work_memory import WorkMemory
            path = settings.store().dir / 'livepilot-recent.json'
            if settings.get('memory.enabled'):
                conductor.skydive.livepilot_engine.memory = WorkMemory(path)
            else:
                conductor.skydive.livepilot_engine.memory.configure(path, False)
            logging.info("skydive planner engine selected: livepilot")
        # Specialized per-app tools (Finder lookup/present, notes/picture, card summary) belong to the
        # legacy explore lane. The LivePilot engine uses one generic `act` tool for every app.
        if conductor.skydive.livepilot_engine is None:
            register_finder(registry, conductor.skydive)
            from .skydive.explore import register as register_exploration
            register_exploration(registry)
        logging.info('skydive CUA mode=%s', settings.cua_mode())
        logging.info("skydive fast lane on (dry_run=%s, planner=%s, pid=%d, turns=%d, max_dim=%d, ax=%s, scroll_scale=%.2f, "
                     "settle_ms=%d, click_lead_ms=%s)", conductor.skydive.dry_run, conductor.skydive.planner, os.getpid(), turns,
                     max_dim, ax_on, scale, settle, lead)
    # The peer_fast experiment keeps the Brain's stable system/tool prefix warm.
    # It is opt-in and lives beside the existing Skydive modes.
    from .skydive.fast import fast_mode_on
    if fast_mode_on():
        warmup_targets = [llm]
        action_llm_value = locals().get("action_llm")
        if action_llm_value is not None:
            warmup_targets.append(action_llm_value)
        seen = set()
        for warm_llm in warmup_targets:
            if id(warm_llm) in seen:
                continue
            seen.add(id(warm_llm))
            warm_llm.start_cache_warmup(settings.brain_prompt, registry.definitions)
        logging.info("skydive peer_fast Brain cache warmup on")

    from .debug import trace
    trace.attach(bridge, o5, cfg, conductor.skydive)
    hub = connectors.hub()
    hub.attach(bridge, conductor, o5 or conductor.front)
    pm.approver = hub.approve_plugin   # install / update approval: card + voice + Feishu, like card services
    pm.bridge = bridge                 # plugin cards (card tools, presets) go through ui.card like any other card
    rpc = SettingsRPC(bridge, cfg, conductor, o5)
    rpc.attach()
    from . import claude
    claude.attach(bridge, o5 or conductor.front)   # docs/09: Claude Code tasks report back when they finish
    from . import journal
    journal.attach(bridge, o5)   # docs/07 · 接着聊: sense changes into the journal; the live voice session hears them
    from . import feishu
    feishu.bot().attach(bridge, conductor, o5 or conductor.front)
    try:
        claude.retire_wake_hook()   # 0.3.17's 叫醒 hook is gone: take its entries out of ~/.claude/settings.json
    except Exception:  # noqa: BLE001 — never let this stop Genie from starting
        logging.exception("could not retire the old Claude Code wake hook")
    # 一键接入: the MCP bridge lives in the support folder (any app build can come and go); move old entries to it
    from .connectors import integrations

    async def _repair() -> None:
        try:
            await integrations.repair()
        except Exception:  # noqa: BLE001
            logging.exception("integrations: repair failed")
    # docs/02 §7.13 · 卡片服务: backends cards use, run and kept alive here; the app says which ones the cards use
    from . import services as svc_mod
    services = svc_mod.manager()
    services.approver = hub.approve_service

    def _ports(m: dict) -> None:
        if bridge.connected.is_set():
            bridge.fire("ui.services", map=m)
    services.on_ports = _ports
    services.listeners.append(lambda: rpc.push_status())   # 设置 › 卡片 › 服务 follows

    async def _used(d: dict) -> None:
        await services.set_used(d.get("names") or [])
        _ports(services.ports())
    bridge.on("services.used", _used)
    if o5 is not None:
        o5.attach(conductor)
    # A single App session per core. Register handlers before the App sends its
    # initial events; never start a second connector server for a rejected client.
    await bridge.connect(wait=False, app_pid=app_pid)
    await hub.start()
    asyncio.create_task(feishu.bot().start())
    asyncio.create_task(_repair())
    loop = asyncio.get_running_loop()
    # docs/11 §4.3 · automations: one core-owned scheduler (its timers don't need any plugin process to be running)
    from .plugins.schedule import Scheduler
    scheduler = Scheduler(pm)
    scheduler.conductor = conductor
    try:
        scheduler.start()
    except Exception:  # noqa: BLE001 — automations never stop Genie from starting
        logging.exception("plugins: the scheduler did not start")
    # docs/11 §6.6 · dev mode: dev plugin folders are reloaded when their files change (dev plugins only)
    from .plugins.dev import DevWatcher
    dev_watcher = DevWatcher(pm)
    dev_watcher.start()
    from .plugins import events as plugin_events
    quitting = asyncio.Event()

    def _hard_exit() -> None:
        services.kill_all_sync()
        if pm._runtime is not None:
            pm._runtime.kill_all_sync()   # plugin-host processes (docs/11 §4.5)
        os._exit(0)

    async def _graceful() -> None:
        if voice is not None:
            voice.cancel()
        await asyncio.gather(hub.stop(), scheduler.stop(), bridge.close(), return_exceptions=True)
        await conductor.cancel_all()
        await llm.close()
        if conductor.action_brain:
            await conductor.action_brain.llm.close()
        if conductor.skydive and conductor.skydive.browser:
            await conductor.skydive.browser.close()
        await dev_watcher.stop()
        try:   # lifecycle.shutdown to running plugins + their deactivate hooks, ≤ ~3 s in all (never hangs a quit)
            await plugin_events.shutdown(pm, timeout=1.2)
        except Exception:  # noqa: BLE001
            logging.exception("plugins: shutdown failed")
        services.kill_all_sync()
        if pm._runtime is not None:
            pm._runtime.kill_all_sync()

    def _bye() -> None:   # the app quits (SIGTERM): the services and plugin processes go with genie-core
        if quitting.is_set():   # a second SIGTERM: right now
            _hard_exit()
        quitting.set()
        loop.call_later(3.5, _hard_exit)   # also bounds asyncio.run's final cancellation
    try:
        loop.add_signal_handler(signal.SIGTERM, _bye)
        if conductor.skydive:
            loop.add_signal_handler(signal.SIGINT, _bye)
    except (NotImplementedError, RuntimeError):
        pass
    voice = None
    if o5 is not None:
        voice = asyncio.create_task(o5.run())
        if o5.cfg is not None:
            from .skydive.addendum import livepilot_front_on
            effective_mode = "audio" if livepilot_front_on() else o5.cfg.mode
            logging.info("duplex front: O5 %s (configured=%s effective=%s)",
                         o5.cfg.url.split("?", 1)[0].split("/e/")[-1], o5.cfg.mode, effective_mode)
        else:
            logging.info("duplex front: O5 not configured yet")
    if not cfg.has_llm:
        logging.warning("brain API key is not set — requests will be answered with a setup hint")
    logging.info("genie-core ready (pid %d, app %d, model %s, thinking %s)",
                 os.getpid(), app_pid, cfg.model, cfg.thinking)
    rpc.push_status(force=True)
    pm.kick()
    plugin_events.emit("lifecycle.startup", {"plugins": len(pm.active)})
    # A lost bridge ends this generation. A live App supervises a fresh child;
    # an orphan must never read a new bridge.json and displace a successor.
    _, pending = await asyncio.wait([asyncio.create_task(quitting.wait()), asyncio.create_task(bridge.disconnected.wait())],
                                    return_when=asyncio.FIRST_COMPLETED)
    for pending_task in pending:
        pending_task.cancel()
    if not quitting.is_set():
        logging.info("App bridge disconnected; stopping this core")
        _bye()
    await _graceful()


async def demo(cfg: config_mod.Config, name: str) -> None:
    bridge = Bridge(cfg.bridge_file, role="test")
    await bridge.connect(wait=False)
    from . import demos
    await demos.run(bridge, name)
    await bridge.close()


async def check(cfg: config_mod.Config) -> int:
    ok = True
    bridge = Bridge(cfg.bridge_file, role="test")   # a side connection: never displaces the running core
    try:
        await bridge.connect(wait=False)
        st = await bridge.call("sys.status")
        print(f"✓ app bridge  version {st.get('version')}  accessibility={'✓' if st.get('ax') else '✗'}  "
              f"screen-recording={'✓' if st.get('screen') else '✗'}  displays={len(st.get('displays', []))}")
        await bridge.close()
    except (ConnectionError, BridgeError) as e:
        ok = False
        print(f"✗ app bridge  {e}")
    if not cfg.has_llm:
        print("✗ backend model  API key not set (settings › 模型, or LLM_CENTER_API_KEY in .env)")
        return 1
    try:
        t0 = time.time()
        llm = BrainLLM(cfg)
        try:
            reply = await llm.ping()
        finally:
            await llm.close()
        print(f"✓ backend model  {cfg.model} @ {cfg.llm_base_url}  protocol={cfg.llm_protocol}  {1000 * (time.time() - t0):.0f} ms  reply={reply!r}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"✗ backend model  {type(e).__name__}: {str(e)[:200]}")
    return 0 if ok else 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="genie-core")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("run")
    d = sub.add_parser("demo")
    d.add_argument("name", nargs="?", default="tour")
    sub.add_parser("check")
    from .plugins import cli as plugins_cli
    plugins_cli.add_parser(sub)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.cmd == "plugin":
        logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname).1s %(name)s: %(message)s")
        sys.exit(plugins_cli.run(args))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname).1s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = config_mod.load()
    if args.cmd == "demo":
        asyncio.run(demo(cfg, args.name))
    elif args.cmd == "check":
        sys.exit(asyncio.run(check(cfg)))
    else:
        try:
            # SettingsRPC._reexec replaces Python in place. Preserve ownership across execv.
            parent_arg = os.environ.get("OPENGENIE_PARENT_PID")
            if parent_arg and not parent_arg.isdecimal():
                raise OwnershipError("invalid launching App PID")
            parent = int(parent_arg) if parent_arg else None
            if parent is not None:
                if parent <= 1 or parent != os.getppid():
                    raise OwnershipError("launching App is gone")
                watch_parent(parent)
            owner = discover_app(cfg.bridge_file, parent)
            with core_lock(config_mod.SUPPORT, wait=5 if parent else 0):
                if discover_app(cfg.bridge_file, parent, wait=0) != owner:
                    raise OwnershipError("App changed during startup")
                asyncio.run(serve(cfg, owner))
        except (OwnershipError, ConnectionError) as exc:
            logging.error("core not started: %s", exc)
            sys.exit(75)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
