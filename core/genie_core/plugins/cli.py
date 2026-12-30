"""`python -m genie_core plugin …` (docs/11 §6.6).

    plugin validate <dir|file>          check a plugin offline (installs nothing); exit 1 when it doesn't pass
    plugin list                         installed and built-in plugins with their state
    plugin info <id>                    one plugin: permissions, contributions, settings
    plugin install <dir|file> [--yes]   show the approval sheet; --yes installs it (an update without --yes waits
                                        in next/ for the OK in 设置 › 插件)
    plugin update <id> --approve|--reject   settle an update waiting in next/
    plugin enable|disable <id>
    plugin uninstall <id> [--purge-data]
    plugin logs <id> [-n N] [--follow]
    plugin pack <dir> [--out x.genieplugin] [--force] [--json]
                                        validate, then write a deterministic .genieplugin and print its sha256
                                        (default <cwd>/<id>-<version>.genieplugin, never overwritten without --force)
    plugin export <dir> --id com.me.kit --name 名字 [--tools a,b] [--skills x,y] [--theme aurora|name=…,ion=#…,…]
                  [--namespace ns] [--pack] [--force] [--json]
                                        your own custom tools / skills / a theme as a plugin folder (no secrets)
    plugin safe-mode [on|off]           safe mode: every third-party plugin off (built-ins stay); GENIE_SAFE_MODE=1 too
    plugin dev <dir> [--no-follow]      dev mode: use <dir> in place (no copy, no approval sheet), enabled; a running
                                        Genie reloads it whenever its files change. Then follows its log and re-checks
                                        the folder on every change (Ctrl-C stops following; the plugin stays linked)

A running Genie notices changes the CLI makes to registry.json the next time it reads the plugin list.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import manifest as mf
from .manager import PluginError, manager


def add_parser(sub) -> None:
    p = sub.add_parser("plugin", help="插件：validate / list / install / enable / disable / uninstall")
    ps = p.add_subparsers(dest="plugin_cmd", required=True)
    v = ps.add_parser("validate", help="离线检查插件（不安装）")
    v.add_argument("path")
    v.add_argument("--json", action="store_true")
    ls = ps.add_parser("list", help="列出插件")
    ls.add_argument("--json", action="store_true")
    i = ps.add_parser("info", help="插件详情")
    i.add_argument("id")
    i.add_argument("--json", action="store_true")
    ins = ps.add_parser("install", help="安装（--yes 表示你已经看过审批单并同意）")
    ins.add_argument("path")
    ins.add_argument("--yes", action="store_true")
    ins.add_argument("--approve-defaults", action="store_true",
                     help="同时同意它申请的全部内置设置默认值（不加则一项也不改，之后可在 设置 › 插件 里逐项同意）")
    up = ps.add_parser("update", help="看 / 批准 / 拒绝等待中的更新（不带参数：显示这次改了什么）")
    up.add_argument("id")
    g = up.add_mutually_exclusive_group()
    g.add_argument("--approve", action="store_true")
    g.add_argument("--reject", action="store_true")
    up.add_argument("--approve-defaults", action="store_true", help="同时同意新版本新申请 / 改动的内置设置默认值")
    for name in ("enable", "disable"):
        x = ps.add_parser(name)
        x.add_argument("id")
    un = ps.add_parser("uninstall")
    un.add_argument("id")
    un.add_argument("--purge-data", action="store_true", help="同时删掉插件的数据目录")
    un.add_argument("--remove-cards", action="store_true", help="同时删掉它的卡片整套生成的保存卡片（不碰你自己保存的卡片）")
    lg = ps.add_parser("logs")
    lg.add_argument("id")
    lg.add_argument("-n", type=int, default=100)
    lg.add_argument("-f", "--follow", action="store_true", help="一直跟着看新日志（Ctrl-C 结束）")
    pk = ps.add_parser("pack", help="打包成可分发的 .genieplugin（先检查，不通过就不输出）")
    pk.add_argument("path")
    pk.add_argument("--out", help="输出文件或文件夹（指定了就覆盖同名文件）")
    pk.add_argument("--force", action="store_true", help="默认输出位置已有同名文件时覆盖")
    pk.add_argument("--json", action="store_true")
    ex = ps.add_parser("export", help="把你的自定义工具 / 技能 / 主题导出成一个插件文件夹（不含密钥）")
    ex.add_argument("path", help="输出的插件文件夹（要不存在或为空）")
    ex.add_argument("--id", required=True, help="新插件的 id，如 com.yourname.kit")
    ex.add_argument("--name", required=True)
    ex.add_argument("--namespace", help="工具名前缀（默认取 id 的最后一段）")
    ex.add_argument("--description", default="")
    ex.add_argument("--tools", default="", help="自定义工具名，逗号分隔")
    ex.add_argument("--skills", default="", help="你的技能名，逗号分隔")
    ex.add_argument("--theme", help="内置主题名（starlight / aurora / …）或 name=森林,ion=#…,tide=#…,orchid=#…,ember=#…")
    ex.add_argument("--pack", action="store_true", help="同时打包成 .genieplugin（放在文件夹旁边）")
    ex.add_argument("--force", action="store_true", help="覆盖之前导出的同一个插件文件夹")
    ex.add_argument("--json", action="store_true")
    sm = ps.add_parser("safe-mode", help="安全模式：停用所有第三方插件（内置插件照常）")
    sm.add_argument("value", nargs="?", choices=("on", "off"))
    dv = ps.add_parser("dev", help="开发模式：直接用这个文件夹（不复制），改文件后正在运行的 Genie 会自动重载")
    dv.add_argument("path")
    dv.add_argument("--no-follow", action="store_true", help="登记完就退出（脚本 / 测试用）")
    dv.add_argument("--json", action="store_true")


def _bind_registry(pm) -> None:
    """Built-in tool names, so conflicts are checked like the running Genie does."""
    try:
        from ..tools import build_registry
        reg = build_registry()
        pm.registry_names = lambda: {t.name for t in reg}
    except Exception as e:  # noqa: BLE001
        print(f"（注意：读不到内置工具列表，没有检查与内置工具重名：{e}）", file=sys.stderr)


def _print_review(r: dict) -> None:
    au = (r.get("author") or {}).get("name")
    print(f"「{r['name']}」{r['version']}  ({r['id']}){'  作者 ' + au if au else ''}")
    if r.get("description"):
        print(f"  {r['description']}")
    if r.get("update"):
        u = r["update"]
        print(f"  更新：{u['from_version']} → {u['to_version']}" + (f"  新增权限：{', '.join(u['added_permissions'])}" if u.get("added_permissions") else ""))
    print(f"  将会加入：{r['summary_text']}")
    if r.get("update"):
        print("  这次改了什么：")
        for ln in (r.get("diff_text") or "").splitlines():
            print(f"    {ln}")
    print("  权限：")
    for p in r["permissions"] or []:
        print(f"    {'⚠' if p['high'] else '·'} {p['text']}  [{p['perm']}]")
    if not r["permissions"]:
        print("    （不需要权限）")
    for t in r.get("tools") or []:
        how = t.get("url") or t.get("command") or t.get("entry") or ""
        print(f"  工具 {t['name']}（{t['kind']} · {t['risk']} · {'/'.join(t['scopes'])}）{how}")
    for c in r.get("commands") or []:
        print(f"  语音命令「{c['prefix']}」→ {c['tool']}")
    for sv in r.get("services") or []:
        print(f"  服务 {sv['full']}（{sv['svc']}）：{sv['cmd']}")
        for f in sv["files"]:
            print(f"      {f['path']}  sha256:{f['sha256'][:16]}…")
    for c in r.get("cards") or []:
        print(f"  卡片模板 {c['id']}：{c['title']}")
    for c in r.get("cardSets") or []:
        print(f"  卡片整套 {c['id']}：{c['title']}（{c['cards']} 张）")
    if r.get("theme"):
        t = r["theme"]
        print(f"  主题 {t['id']}「{t['name']}」 {t['ion']} {t['tide']} {t['orchid']} {t['ember']}")
    for x in (r.get("appearance") or {}).get("idleActs") or []:
        print(f"  待机小动作 {x['full']}「{x['name']}」：基于「{x['base_name']}」"
              + (f"，{x['duration']:g} 秒" if x.get("duration") else "") + (f"，道具颜色 {x['tint']}" if x.get("tint") else ""))
    for v in r.get("voices") or []:
        print(f"  音色 {v['full']}「{v['name']}」  许可：{v['license']}  来源：{v['source']}")
    ui = (r.get("ui") or {}).get("settings")
    if ui:
        print(f"  自定义设置面板 {ui['panel']}（{ui['size']} 字节，沙箱里运行，只能读写这个插件自己的设置，不能联网）")
    for t in r.get("connectors") or []:
        print(f"  连接器模板 {t['id']}「{t['name']}」：{t['description'] or '（无说明）'}")
        if t["triggers"]:
            print("      触发器：" + "、".join(f"{x['name']}（{'发来' if x['kind'] == 'in' else '动作'}）" for x in t["triggers"]))
        print("      可以：" + ("、".join(t["perms_text"]) or "（什么也不能）") + (f"  回调：{t['callback_url']}" if t["callback_url"] else ""))
        print("      （不会自动创建：要在 设置 › 连接 里点「添加连接器」）")
    if r.get("overrides_text"):
        print("  替换提示词：")
        for ln in r["overrides_text"].splitlines():
            print(f"    {ln}")
    if r.get("defaults"):
        print("  修改内置设置的默认值（逐项同意；你自己的设置永远优先）：")
        for ln in r["defaults_text"].splitlines():
            print(f"    {ln}")
    print(f"  内容哈希：{r['hash']}  （{r['files']} 个文件，{r['size']} 字节）")


def run(args: argparse.Namespace) -> int:
    pm = manager()
    cmd = args.plugin_cmd
    try:
        if cmd == "validate":
            _bind_registry(pm)
            pm.ensure_loaded()
            return _validate(pm, args)
        if cmd == "list":
            items = pm.list()
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
                return 0
            if not items:
                print("还没有插件。")
            if pm.safe_mode():
                print("（安全模式开着：第三方插件全部停用，内置插件照常）")
            for p in items:
                print(f"{p['state']:<15} {p['id']:<32} {p['version']:<10} {p['source']:<9} {p['name']}"
                      + (f"  ✗ {p['error']}" if p.get("error") else "") + ("  [安全模式]" if p.get("safe_mode") else "")
                      + (f"  [已自动停用：{p['auto_disabled']['reason']}]" if p.get("auto_disabled") else ""))
            return 0
        if cmd == "info":
            d = pm.get(args.id)
            if args.json:
                print(json.dumps(d, ensure_ascii=False, indent=2))
                return 0
            print(f"「{d['name']}」{d['version']}  {d['id']}  [{d['source']} · {d['state']}]")
            if d.get("error"):
                print(f"  ✗ {d['error']}")
            for p in d.get("permissions_text") or []:
                print(f"  {'⚠' if p['high'] else '·'} {p['text']}")
            if d.get("summary_text"):
                print(f"  贡献：{d['summary_text']}")
            c = d.get("contributes") or {}
            for t in c.get("cards") or []:
                print(f"  卡片模板 {t['id']}：{t['title']}" + (f"（槽位 {', '.join(t['slots'])}）" if t.get("slots") else ""))
            for t in c.get("cardSets") or []:
                print(f"  卡片整套 {t['id']}：{t['title']}（{len(t['cards'])} 张）" + ("  已放到桌面" if t["id"] in (d.get("presets") or {}) else ""))
            for sv in c.get("services") or []:
                print(f"  服务 {sv['full']}（{sv['svc']}）：{sv['cmd']}")
            if c.get("theme"):
                print(f"  主题 {c['theme']['id']}「{c['theme']['name']}」")
            if d.get("next"):
                print(f"  ⏳ 新版本 {d['next'].get('version')} 等你批准：plugin update {d['id']}")
            print(f"  数据目录：{d['data_dir']}")
            return 0
        if cmd == "install":
            _bind_registry(pm)
            review = pm.preview_install(args.path)
            _print_review(review)
            if args.yes:   # plugin defaults: only with --approve-defaults (a bare --yes changes no built-in setting)
                r = pm.approve(review["token"], defaults=None if args.approve_defaults else [])
                if review.get("defaults"):
                    print("  内置设置默认值：" + ("已全部同意" if args.approve_defaults else
                                          "没有改（要同意请加 --approve-defaults，或在 设置 › 插件 里逐项同意）"))
                print(f"✓ 已安装：{r['id']} {r['version']}" if not r.get("updated") else f"✓ 已更新：{r['from_version']} → {r['version']}")
                return 0
            if review.get("update"):
                s = pm._staged[review["token"]]
                pm._stage_next(s.manifest["id"], s.root, s.manifest)
                pm.approve(review["token"], approved=False)   # the temp copy goes; next/ holds the waiting version
                print(f"新版本已放进待批准区（旧版本照常工作）。批准：plugin update {review['id']} --approve")
                return 0
            pm.approve(review["token"], approved=False)
            print("没有安装（什么也没写）。看过上面的审批单、同意的话加 --yes 再运行一次。")
            return 2
        if cmd == "update":
            if not args.approve and not args.reject:
                _print_review(pm.update_review(args.id))
                print(f"批准：plugin update {args.id} --approve    拒绝：plugin update {args.id} --reject")
                return 0
            r = pm.settle_update(args.id, bool(args.approve), defaults=None if args.approve_defaults else [])
            print(f"✓ 已更新到 {r['version']}" if r.get("updated") else f"已拒绝，继续用 {r['version']}")
            return 0
        if cmd == "enable":
            _bind_registry(pm)
            pm.enable(args.id)
            print(f"✓ 已启用 {args.id}")
            return 0
        if cmd == "disable":
            pm.disable(args.id)
            print(f"已停用 {args.id}")
            return 0
        if cmd == "uninstall":
            r = pm.uninstall(args.id, purge_data=args.purge_data, remove_cards=args.remove_cards)
            print(f"已卸载 {args.id}" + ("（数据目录保留，可用 --purge-data 删除）" if r.get("data_kept") else ""))
            if r.get("cards_removed") == "pending":
                print("  它生成的保存卡片会在 Genie 下次连上 App 时删掉。")
            return 0
        if cmd == "logs":
            print(pm.logs(args.id, args.n) or "（还没有日志）")
            if args.follow:
                return _follow(pm, args.id, None)
            return 0
        if cmd == "dev":
            return _dev(pm, args)
        if cmd == "pack":
            return _pack(pm, args)
        if cmd == "export":
            return _export(pm, args)
        if cmd == "safe-mode":
            from .. import settings
            if args.value:
                settings.store().set({"plugins.safe_mode": args.value == "on"})
                pm.ensure_loaded()
                pm.apply_safe_mode()
            info = pm.safe_mode_info()
            print(("安全模式：开（所有第三方插件停用，内置插件照常）" if info["on"] else "安全模式：关")
                  + ("  ← 环境变量 GENIE_SAFE_MODE 强制打开" if info["env"] else ""))
            if args.value == "off" and info["env"]:
                print("  设置已经关了，但 GENIE_SAFE_MODE 还在：去掉这个环境变量后才会真正关闭。")
            return 0
    except (PluginError, mf.ManifestError) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    return 1


def _validate(pm, args) -> int:
    from pathlib import Path
    import shutil
    import tempfile
    src = Path(args.path).expanduser()
    tmp = None
    try:
        root = src
        if src.is_file() and src.name != mf.MANIFEST:
            tmp = Path(tempfile.mkdtemp(prefix="genie-validate-"))
            root = mf.extract_zip(src, tmp)
        elif src.is_file():
            root = src.parent
        try:
            pid = str(mf.read_manifest(root).get("id") or "")
        except mf.ManifestError:
            pid = ""
        m = mf.validate_dir(root, taken=pm.taken(exclude=pid), source=pm.source_for(root), strict_time=True)
    except mf.ManifestError as e:
        if args.json:
            print(json.dumps({"ok": False, "errors": e.errors}, ensure_ascii=False, indent=2))
        else:
            print(f"✗ {src} 没通过检查：")
            for err in e.errors:
                print(f"  - {err}")
        return 1
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    if args.json:
        print(json.dumps({"ok": True, "manifest": {k: v for k, v in m.items() if k != "files"}}, ensure_ascii=False, indent=2))
        return 0
    print(f"✓ 通过检查：「{m['name']}」{m['version']}  ({m['id']}，命名空间 {m['namespace']})")
    print(f"  将会加入：{mf.summary_text(m)}")
    print("  权限：" + ("、".join(mf.permission_text(p)[0] for p in m["permissions"]) or "无"))
    print(f"  内容哈希：{m['hash']}（{len(m['files'])} 个文件）")
    return 0


def _dev(pm, args) -> int:
    _bind_registry(pm)
    try:
        r = pm.dev_link(args.path)
    except mf.ManifestError as e:
        if args.json:
            print(json.dumps({"ok": False, "errors": e.errors}, ensure_ascii=False, indent=2))
        else:
            print(f"✗ {args.path} 没通过检查（没有登记）：")
            for err in e.errors:
                print(f"  - {err}")
        return 1
    p = r["plugin"]
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(f"✓ 开发模式：「{p['name']}」{p['version']}  ({p['id']})  状态 {p['state']}" + (f"  ✗ {p['error']}" if p.get("error") else ""))
        print(f"  文件夹：{p.get('path')}")
        for old in r.get("replaced") or []:
            print(f"  （这个文件夹以前登记为 {old}，旧的登记已经去掉）")
        print("  正在运行的 Genie 会在一秒内载入它，之后每次改文件都会自动重载。")
    if args.no_follow:
        return 0
    return _follow(pm, p["id"], p.get("path"))


def _follow(pm, pid: str, folder: str | None) -> int:
    """Print new lines of the plugin's log as they come; for a dev folder also re-check it on every change (the
    running Genie reloads it; without Genie running you still see whether your edit passes). Ctrl-C ends."""
    import time
    from pathlib import Path
    from .dev import fingerprint
    path = pm.reg.log_path(pid)
    pos = path.stat().st_size if path.is_file() else 0
    fp = fingerprint(Path(folder)) if folder else None
    print(f"—— 跟着看 {pid} 的日志（{path}），Ctrl-C 结束 ——", flush=True)
    try:
        while True:
            time.sleep(0.5)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            if size < pos:   # rotated (trimmed)
                pos = 0
            if size > pos:
                with open(path, encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                for line in chunk.splitlines():
                    print(line, flush=True)
            if folder:
                cur = fingerprint(Path(folder))
                if cur != fp:
                    fp = cur
                    if cur is None:
                        print(f"✗ 文件夹不见了：{folder}", flush=True)
                        continue
                    try:
                        m = mf.validate_dir(Path(folder), taken=pm.taken(exclude=pid), source="dev")
                        print(f"✓ 改动通过检查（{m['version']}，{len(m['files'])} 个文件）", flush=True)
                    except mf.ManifestError as e:
                        print("✗ 改动没通过检查（Genie 继续用上一个好的版本）：", flush=True)
                        for err in e.errors:
                            print(f"  - {err}", flush=True)
    except KeyboardInterrupt:
        print("\n（不再跟着看；插件仍然登记在开发模式）")
    return 0


def _pack(pm, args) -> int:
    from pathlib import Path
    from .pack import PackError, pack
    src = Path(args.path).expanduser()
    try:
        r = pack(src, args.out, force=args.force, source=pm.source_for(src.resolve()) if src.exists() else "installed")
    except mf.ManifestError as e:
        if args.json:
            print(json.dumps({"ok": False, "errors": e.errors}, ensure_ascii=False, indent=2))
        else:
            print(f"✗ {src} 没通过检查，没有打包：")
            for err in e.errors:
                print(f"  - {err}")
        return 1
    except PackError as e:
        if args.json:
            print(json.dumps({"ok": False, "errors": [str(e)]}, ensure_ascii=False, indent=2))
        else:
            print(f"✗ {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print(f"✓ 已打包「{r['name']}」{r['version']}  ({r['id']})")
    print(f"  文件：{r['path']}")
    print(f"  大小：{r['size']} 字节（{r['files']} 个文件）")
    print(f"  sha256：{r['sha256']}")
    print(f"  内容哈希（安装审批单上看到的）：{r['hash']}")
    if r.get("skipped"):
        print("  没打进去：" + "、".join(r["skipped"][:12]) + ("…" if len(r["skipped"]) > 12 else ""))
    return 0


def _export(pm, args) -> int:
    from .export import ExportError, export_plugin, parse_theme_arg
    split = lambda v: [x.strip() for x in (v or "").split(",") if x.strip()]   # noqa: E731
    try:
        r = export_plugin(args.path, pid=args.id, name=args.name, namespace=args.namespace, description=args.description,
                          tools=split(args.tools), skills=split(args.skills),
                          theme=parse_theme_arg(args.theme) if args.theme else None, force=args.force)
        if args.pack:
            from pathlib import Path
            from .pack import pack
            r["pack"] = pack(r["path"], Path(r["path"]).parent, force=True)
    except (ExportError, mf.ManifestError) as e:
        if args.json:
            print(json.dumps({"ok": False, "errors": getattr(e, "errors", [str(e)])}, ensure_ascii=False, indent=2))
        else:
            print(f"✗ 没有导出：{e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print(f"✓ 已导出「{r['name']}」{r['version']}  ({r['id']}，命名空间 {r['namespace']})")
    print(f"  文件夹：{r['path']}")
    for t in r["tools"]:
        print(f"  工具 {t['from']} → {t['to']}（{t['kind']}）")
    for t in r["skills"]:
        print(f"  技能 {t['from']} → {t['to']}")
    if r.get("theme"):
        print(f"  主题「{r['theme']['name']}」")
    for k in r["settings"]:
        print(f"  ⚠ 设置 {k}：原来的值像密钥，导出时去掉了，安装后要重新填写")
    for x in r["skipped"]:
        print(f"  ✗ 没导出 {x['name']}：{x['reason']}")
    for w in r["warnings"]:
        print(f"  注意：{w}")
    print("  权限：" + ", ".join(r["permissions"]))
    if r.get("pack"):
        print(f"  已打包：{r['pack']['path']}（sha256 {r['pack']['sha256']}）")
    print(f"  试用：plugin dev {r['path']}    打包：plugin pack {r['path']}")
    return 0
