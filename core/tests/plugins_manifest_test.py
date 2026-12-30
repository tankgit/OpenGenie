"""Unit checks for the plugin manifest validator and package safety (docs/11 §3, §10.1). Temp folders only.

    core/.venv/bin/python core/tests/plugins_manifest_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core.plugins import manifest as mf  # noqa: E402

EXAMPLE = ROOT / "plugins" / "com.example.weather"
ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


def fails(root: Path, *needles: str, taken: mf.Taken | None = None) -> list[str]:
    try:
        mf.validate_dir(root, taken=taken)
    except mf.ManifestError as e:
        missing = [n for n in needles if not any(n in err for err in e.errors)]
        if missing:
            raise SystemExit(f"✗ expected an error mentioning {missing}, got: {e.errors}")
        return e.errors
    raise SystemExit(f"✗ {root.name} should have been refused")


TMP = Path(tempfile.mkdtemp(prefix="og-plugman-"))


def variant(name: str, edit=None) -> Path:
    d = TMP / name
    shutil.copytree(EXAMPLE, d)
    if edit is not None:
        m = json.loads((d / mf.MANIFEST).read_text())
        edit(m, d)
        (d / mf.MANIFEST).write_text(json.dumps(m, ensure_ascii=False, indent=1))
    return d


def main() -> None:
    # ---------------------------------------------------------------- the example passes
    m = mf.validate_dir(EXAMPLE)
    check(m["id"] == "com.example.weather" and m["namespace"] == "weather" and m["hash"].startswith("sha256:"), "example validates and is hashed")
    check(m["contributes"]["tools"][0]["scopes"] == ["brain", "front"] and m["contributes"]["front"]["commands"][0]["arg"] == "city",
          "tools and commands are normalised")
    check(mf.validate_dir(variant("same"))["hash"] == m["hash"], "the hash depends on content, not location")
    check(mf.validate_dir(variant("chg", lambda m, d: m.update(description="改了说明，哈希也要变")))["hash"] != m["hash"], "a change changes the hash")

    # ---------------------------------------------------------------- versions
    check(mf.satisfies("0.4.0", ">=0.4.0") and not mf.satisfies("0.3.9", ">=0.4.0") and mf.satisfies("0.4.2", "^0.4.0")
          and not mf.satisfies("0.5.0", "^0.4.0") and mf.satisfies("1.2.9", "~1.2.0") and mf.satisfies("0.4.1", ">=0.4 <1.0")
          and mf.satisfies("0.4.7", "0.4.x"), "version ranges")
    check(mf.compare_versions("1.0.0-beta", "1.0.0") < 0 and mf.compare_versions("1.10.0", "1.9.0") > 0, "semver ordering")

    # ---------------------------------------------------------------- refused, with readable reasons
    d = TMP / "badjson"
    d.mkdir()
    (d / mf.MANIFEST).write_text('{"id": "com.x.y",\n "name": }')
    fails(d, "不是合法的 JSON：第 2 行")
    check(True, "broken JSON names the line")
    fails(variant("noperm", lambda m, d: m["permissions"].remove("network:api.weather.example")), "network:api.weather.example")
    check(True, "an http host outside the network permissions is refused")
    fails(variant("noperm2", lambda m, d: m["permissions"].remove("skills")), "skills")
    check(True, "a contribution without its permission is refused")
    fails(variant("tmplhost", lambda m, d: m["contributes"]["tools"][0].update(url="https://{{host}}/x")), "主机部分不能用")
    check(True, "a templated URL host is refused")
    fails(variant("traverse", lambda m, d: m["contributes"]["prompts"]["append"][1].update(file="../../../etc/passwd")), "不安全")
    check(True, "path traversal in a contribution is refused")
    fails(variant("absolute", lambda m, d: m["contributes"]["skills"][0].update(path="/etc")), "不安全")
    check(True, "absolute paths are refused")
    v = variant("symlink")
    os.symlink("/etc/hosts", v / "prompts" / "evil.md")
    fails(v, "符号链接")
    check(True, "symlinks in the package are refused")
    v = variant("bigfile")
    (v / "prompts" / "huge.md").write_bytes(b"x" * (mf.MAX_FILE + 10))
    fails(v, "文件太大")
    check(True, "oversize files are refused")

    def many(m, d):
        base = m["contributes"]["tools"][0]
        m["contributes"]["tools"] = [{**base, "name": f"weather_t{i}"} for i in range(mf.MAX_TOOLS + 1)]
        m["contributes"]["front"]["commands"] = []
    fails(variant("many", many), "工具太多")
    check(True, "too many tools are refused")
    fails(variant("dup", lambda m, d: m["contributes"]["tools"].append(dict(m["contributes"]["tools"][0]))), "两个同名工具")
    check(True, "duplicate tool names inside a plugin are refused")
    fails(variant("nsname", lambda m, d: m["contributes"]["tools"][0].update(name="see_windows")), "weather_xxx")
    check(True, "tool names must carry the namespace")
    taken = mf.Taken(tools={"weather_now": "插件「别的天气」（com.other.weather）"}, skills={"forecast": "你的技能"},
                     prefixes={"天气：": "插件「别的天气」（com.other.weather）"})
    errs = fails(EXAMPLE, "com.other.weather", "你的技能", taken=taken)
    check(any("前缀" in e for e in errs), "name, skill and prefix conflicts say who holds them")
    fails(variant("genie", lambda m, d: m.update(genie=">=9.0.0")), "版本不兼容")
    check(True, "an incompatible genie range is refused")
    fails(variant("api", lambda m, d: m.update(apiVersion=2)), "请先升级 Genie")
    check(True, "a newer apiVersion is refused")
    fails(variant("schema", lambda m, d: m.update(schemaVersion=3)), "schemaVersion")
    check(True, "an unknown schemaVersion is refused")
    fails(variant("badid", lambda m, d: m.update(id="Com.Bad ID")), "id 要 3–64")
    fails(variant("reserved", lambda m, d: m.update(id="genie.weather")), "genie.")
    check(True, "bad and reserved ids are refused")
    fails(variant("ver", lambda m, d: m.update(version="1.0")), "语义化版本")
    check(True, "a non-semver version is refused")
    fails(variant("prefix", lambda m, d: m["contributes"]["front"]["commands"][0].update(prefix="记住：")), "内置前缀")
    fails(variant("prefix2", lambda m, d: m["contributes"]["front"]["commands"][0].update(prefix="用工具：")), "内置前缀")
    check(True, "built-in front prefixes can't be taken")
    fails(variant("cmdtool", lambda m, d: m["contributes"]["front"]["commands"][0].update(tool="see_windows")), "本插件自己的工具")
    check(True, "a command can only bind the plugin's own tool")
    fails(variant("later", lambda m, d: m["contributes"].update(onboarding={"steps": []})), "P2")
    fails(variant("later2", lambda m, d: m["contributes"].update(mcp=[{"name": "x"}])), "P3")
    # ui / connectors landed in P2-4 (core/tests/plugins_p24b_e2e.py); a wrongly shaped ui is still refused
    fails(variant("uishape", lambda m, d: m["contributes"].update(ui={"panel": "panel.html"})), "只支持 settings")
    fails(variant("update", lambda m, d: m.update(update={"channel": "stable"})), "P3")
    check(True, "contribution points of later phases are refused with the phase")
    fails(variant("setkey", lambda m, d: m["contributes"]["settings"][0].update(default="kelvin")), "只能是")
    fails(variant("setkey2", lambda m, d: m["contributes"]["settings"].append({"key": "Bad-Key", "type": "string"})), "key 只能")
    fails(variant("secretdef", lambda m, d: m["contributes"]["settings"].append({"key": "token", "type": "secret", "default": "abc"})), "密钥类")
    check(True, "settings keys, defaults and secrets are checked")
    fails(variant("longfront", lambda m, d: m["contributes"]["prompts"]["append"][0].update(text="很长" * 700)), "1200")
    check(True, "front prompt pieces over the limit are refused")
    fails(variant("perm", lambda m, d: m["permissions"].append("root:everything")), "不认识的权限")
    check(True, "unknown permissions are refused")
    errs = fails(variant("multi", lambda m, d: (m.pop("name"), m.update(version="x"))), "插件名", "version")
    check(len(errs) >= 2, "every problem is reported, not just the first")

    # ---------------------------------------------------------------- P1 contribution points
    check(m["contributes"]["cards"][0]["slots"]["days"] == {"type": "integer", "title": "天数", "required": False, "default": 3, "min": 1, "max": 7}
          and m["contributes"]["tools"][1]["card"] == "weather-panel", "example: card template slots and the card tool are normalised")
    fails(variant("p1-cardperm", lambda m, d: m["permissions"].remove("cards")), "cards")
    fails(variant("p1-cardref", lambda m, d: m["contributes"]["tools"][1].update(card="nope")), "模板 id")
    fails(variant("p1-slot", lambda m, d: m["contributes"]["cards"][0]["slots"].update(bad={"type": "datetime"})), "type 只能")
    fails(variant("p1-slotdef", lambda m, d: m["contributes"]["cards"][0]["slots"]["days"].update(default="x")), "默认值")
    fails(variant("p1-undecl", lambda m, d: m["contributes"]["cards"][0]["slots"].pop("days")), "没在 slots 里声明")
    fails(variant("p1-tpltrav", lambda m, d: m["contributes"]["cards"][0].update(file="/etc/hosts")), "不安全")
    fails(variant("p1-tplbig", lambda m, d: (d / "cards/weather-panel.json").write_text('{"kind": "panel", "blocks": [{"type": "text", "md": "' + "x" * 70000 + '"}]}')), "太大")
    fails(variant("p1-cardid", lambda m, d: m["contributes"]["cards"][0].update(id="Bad Id")), "id 只能")
    check(True, "card templates: permission, references, slot types / defaults / declarations, paths, size, ids")
    fails(variant("p1-set", lambda m, d: m["contributes"].update(cardSets=[{"id": "s", "file": "cards/none.json"}])), "没有文件")
    fails(variant("p1-setauto", lambda m, d: m["contributes"].update(cardSets=[{"id": "s", "file": "cards/weather-panel.json", "autoShow": 1}])), "autoShow")
    fails(variant("p1-setslot", lambda m, d: m["contributes"].update(cardSets=[{"id": "s", "file": "cards/weather-panel.json"}])), "槽位")
    check(True, "card sets: missing files, bad autoShow, unfilled slots")
    svc = {"name": "fc", "cmd": "python3 server.py", "files": "services/fc"}
    def with_svc(m, d, **over):
        (d / "services/fc").mkdir(parents=True)
        (d / "services/fc/server.py").write_text("print(1)\n")
        m["permissions"].append("services")
        m["contributes"]["services"] = [{**svc, **over}]
    ok_m = mf.validate_dir(variant("p1-svc", with_svc))
    check(ok_m["contributes"]["services"][0]["full"] == "weather-fc" and len(ok_m["contributes"]["services"][0]["file_list"][0]["sha256"]) == 64,
          "services: registered as <namespace>-<name>, files hashed")
    fails(variant("p1-svcperm", lambda m, d: (with_svc(m, d), m["permissions"].remove("services"))), "services")
    fails(variant("p1-svcname", lambda m, d: with_svc(m, d, name="Bad_Name")), "name 只能")
    fails(variant("p1-svchealth", lambda m, d: with_svc(m, d, health="health")), "health")
    fails(variant("p1-svcenv", lambda m, d: with_svc(m, d, env={"bad-key": "x"})), "env")
    fails(variant("p1-svctaken", lambda m, d: with_svc(m, d)), "占用", taken=mf.Taken(services={"weather-fc": "已有的卡片服务"}))
    check(True, "services: permission, names, health paths, env, names already taken")
    th = {"id": "com.example.forest", "name": "森林", "ion": "#6FB88A", "tide": "#7AD9C4", "orchid": "#B79CFF", "ember": "#FFC27A"}
    def with_theme(m, d, **over):
        m["permissions"].append("theme")
        m["contributes"]["theme"] = {**th, **over}
    check(mf.validate_dir(variant("p1-theme", lambda m, d: with_theme(m, d, ion="#6fb88a")))["contributes"]["theme"]["ion"] == "#6FB88A",
          "a theme passes (colours normalised)")
    for i, (over, needle) in enumerate((({"ion": "6FB88A"}, "#RRGGBB"), ({"tide": "#12345"}, "tide"), ({"ember": None}, "ember"),
                                        ({"id": "moon"}, "内置主题"), ({"name": "一个特别特别特别长的主题名字"}, "name"))):
        fails(variant(f"p1-th{i}", lambda m, d, o=over: with_theme(m, d, **o)), needle)
    fails(variant("p1-thtaken", lambda m, d: with_theme(m, d)), "占用", taken=mf.Taken(themes={"com.example.forest": "插件「森林」"}))
    check(True, "themes: #RRGGBB only, all four roles, no built-in or taken id, a short name")
    fails(variant("p1-default", lambda m, d: m.update(defaultEnabled="yes")), "defaultEnabled")
    fails(variant("p1-official", lambda m, d: m.update(id="com.genie.weather")), "com.genie.")
    check(mf.validate_dir(variant("p1-def2", lambda m, d: m.update(defaultEnabled=True)))["defaultEnabled"] is False,
          "defaultEnabled only counts for built-ins; com.genie.* is reserved for them")
    fails(variant("p1-mig", lambda m, d: m.update(migrate={"settings": {"rename": {"city": "nowhere"}}})), "nowhere")
    fails(variant("p1-mig2", lambda m, d: m.update(migrate={"code": "x"})), "migrate")
    check(mf.validate_dir(variant("p1-mig3", lambda m, d: m.update(migrate={"settings": {"rename": {"city": "default_city"}}})))["migrate"]
          == {"settings": {"rename": {"city": "default_city"}, "drop": []}}, "migrate: renames must land on a declared setting")

    # ---------------------------------------------------------------- P2 · runtime / lifecycle (docs/11 §3.3, §4.5)
    MAIN = "from genie_plugin import plugin\n\n@plugin.tool('weather_code')\ndef code(ctx, args):\n    return 1\n"

    def with_rt(m, d, rt=None, perms=("exec:python",), main=MAIN, tool=True, **extra):
        (d / "main.py").write_text(main)
        m["runtime"] = {"entry": "main.py"} if rt is None else rt
        m["permissions"] += [p for p in perms if p not in m["permissions"]]
        if tool:
            m["contributes"]["tools"].append({"name": "weather_code", "description": "代码工具", "kind": "python"})
        m.update(extra)
    rm = mf.validate_dir(variant("p2-rt", with_rt))
    t = next(x for x in rm["contributes"]["tools"] if x["name"] == "weather_code")
    check(rm["runtime"] == {"entry": "main.py", "timeout": 30, "python": ""} and rm["lifecycle"] == {} and t["host"] is True and t["entry"] == ""
          and rm["contributes"]["tools"][0].get("host") is None, "runtime is accepted: a python tool without entry runs in the plugin-host")
    check(mf.summary(rm)["runtime"] is True and "插件代码" in mf.summary_text(rm), "the approval summary says the plugin runs code")
    fails(variant("p2-rtperm", lambda m, d: with_rt(m, d, perms=())), "exec:python")
    fails(variant("p2-rtperm2", lambda m, d: with_rt(m, d, perms=(), tool=False)), "exec:python")
    check(True, "runtime (even without python tools) needs exec:python")
    fails(variant("p2-rtentry", lambda m, d: with_rt(m, d, rt={"entry": "nope.py"})), "nope.py")
    fails(variant("p2-rttrav", lambda m, d: with_rt(m, d, rt={"entry": "../main.py"})), "不安全")
    fails(variant("p2-rtsuffix", lambda m, d: with_rt(m, d, rt={"entry": "README.md"})), ".py")
    fails(variant("p2-rtsyntax", lambda m, d: with_rt(m, d, main="def broken(:\n")), "语法错误")
    fails(variant("p2-rttimeout", lambda m, d: with_rt(m, d, rt={"entry": "main.py", "timeout": 500})), "1–120")
    fails(variant("p2-rtpy", lambda m, d: with_rt(m, d, rt={"entry": "main.py", "python": ">=9.0"})), "Python")
    fails(variant("p2-rtpy2", lambda m, d: with_rt(m, d, rt={"entry": "main.py", "python": "new"})), "看不懂")
    fails(variant("p2-rtkey", lambda m, d: with_rt(m, d, rt={"entry": "main.py", "sandbox": True})), "sandbox")
    fails(variant("p2-rtshape", lambda m, d: with_rt(m, d, rt="main.py")), "runtime 应该是")
    check(mf.validate_dir(variant("p2-rtpy3", lambda m, d: with_rt(m, d, rt={"entry": "main.py", "python": ">=3.9", "timeout": 60})))["runtime"]["timeout"] == 60,
          "runtime: entry in the package, compiles, timeout 1–120, python range satisfied, no unknown keys")
    fails(variant("p2-pyentry", lambda m, d: m["contributes"]["tools"].append({"name": "weather_x", "description": "老式工具", "kind": "python"})
                  or m["permissions"].append("exec:python")), "entry")
    check(True, "without runtime a python tool still needs its own entry (P1 behaviour)")
    lm = mf.validate_dir(variant("p2-life", lambda m, d: with_rt(m, d, lifecycle={"activate": "start", "migrate": "upgrade"})))
    check(lm["lifecycle"] == {"activate": "start", "migrate": "upgrade"}, "lifecycle function names are kept")
    fails(variant("p2-lifenort", lambda m, d: m.update(lifecycle={"activate": "start"})), "runtime")
    fails(variant("p2-lifekey", lambda m, d: with_rt(m, d, lifecycle={"boot": "start"})), "boot")
    fails(variant("p2-lifefn", lambda m, d: with_rt(m, d, lifecycle={"activate": "not a name"})), "函数名")
    check(True, "lifecycle needs runtime, known hooks and function names")
    fails(variant("p2-secret", lambda m, d: with_rt(m, d, tool=False) or m["contributes"]["settings"].append({"key": "token", "type": "secret"})), "secrets")
    check("secrets" in mf.validate_dir(variant("p2-secret2", lambda m, d: with_rt(m, d, perms=("exec:python", "secrets"), tool=False)
                                                 or m["contributes"]["settings"].append({"key": "token", "type": "secret"})))["permissions"],
          "code that has secret settings needs the secrets permission")

    # ---------------------------------------------------------------- .genieplugin
    good = TMP / "good.genieplugin"
    with zipfile.ZipFile(good, "w") as z:
        for p in EXAMPLE.rglob("*"):
            if p.is_file():
                z.write(p, "com.example.weather/" + str(p.relative_to(EXAMPLE)))
    root = mf.extract_zip(good, TMP / "x1")
    check(mf.validate_dir(root)["hash"] == m["hash"], "a .genieplugin (wrapped in one folder) unpacks to the same content")
    for name, entry in (("evil1", "../evil.txt"), ("evil2", "/abs/evil.txt")):
        bad = TMP / f"{name}.genieplugin"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr(mf.MANIFEST, "{}")
            z.writestr(entry, "x")
        try:
            mf.extract_zip(bad, TMP / name)
            check(False, f"zip entry {entry} refused")
        except mf.ManifestError as e:
            check("不安全" in str(e) and not (TMP.parent / "evil.txt").exists(), f"zip entry {entry} refused")
    bad = TMP / "link.genieplugin"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr(mf.MANIFEST, "{}")
        zi = zipfile.ZipInfo("link")
        zi.external_attr = (0o120777 << 16)
        z.writestr(zi, "/etc/passwd")
    try:
        mf.extract_zip(bad, TMP / "link")
        check(False, "zip symlinks refused")
    except mf.ManifestError as e:
        check("符号链接" in str(e), "zip symlinks refused")
    bad = TMP / "bomb.genieplugin"
    with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(mf.MANIFEST, "{}")
        z.writestr("big.bin", b"\0" * (mf.MAX_FILE + 1))
    try:
        mf.extract_zip(bad, TMP / "bomb")
        check(False, "oversize zip entries refused")
    except mf.ManifestError as e:
        check("太大" in str(e), "oversize zip entries refused")
    print(f"\nall {ok} checks passed ({TMP})")


main()
