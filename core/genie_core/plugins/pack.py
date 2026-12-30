"""`genie plugin pack <dir> [--out x.genieplugin]` (docs/11 §6.6): a distributable, deterministic `.genieplugin`.

    pack(root, out=None, force=False) → {path, size, sha256, id, version, files, hash}

1. The files that go in: everything the package scan sees, minus developer clutter (PACK_SKIP: .DS_Store,
   __pycache__, .git, .venv, node_modules, editor folders, *.pyc, *.swp, *~ and other .genieplugin files). Symlinks,
   absolute paths and `..` never get in (the scan refuses symlinks outright).
2. Those files are copied to a temp folder and validated there (read-only, strict: a one-shot `at` already past is
   refused) — exactly what is validated is what is packed. Not passing → ManifestError with every error, nothing
   written. Name conflicts with what is installed on *this* Mac are not checked (they are not a property of the
   package; installing checks them).
3. The zip is deterministic: sorted paths, fixed timestamps (1980-01-01), regular-file mode 0644 (no exec bits),
   deflate level 9, no directory entries, no extra fields — packing the same files twice gives the same bytes and
   the same sha256. It must stay ≤ MAX_ZIP (20 MB) and unpack under the install limits.

Output: `--out` (a file, or a folder → `<folder>/<id>-<version>.genieplugin`) overwrites an existing file — you named
it. Without `--out` it goes to `<cwd>/<id>-<version>.genieplugin` and an existing file there is NOT overwritten
unless `--force` (scripts stay non-interactive: they get an error instead of a prompt). The output may not be
inside the plugin folder itself (it would end up in the next pack).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from . import manifest as mf

SUFFIX = ".genieplugin"
PACK_SKIP = set(mf.SKIP_NAMES) | {".venv", "venv", "node_modules", ".idea", ".vscode", ".pytest_cache", ".mypy_cache",
                                  ".ruff_cache", "Thumbs.db", ".genie-dev"}
PACK_SKIP_SUFFIXES = (".pyc", ".pyo", ".swp", ".swo", "~", SUFFIX, ".orig", ".rej")
ZIP_TIME = (1980, 1, 1, 0, 0, 0)


class PackError(Exception):
    pass


def packable(root: Path, skipped: list[str] | None = None) -> list[str]:
    """The relative paths (posix, sorted) that go into the package; what is left out goes to `skipped` (a skipped
    folder once, not its contents)."""
    root = Path(root)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in sorted(dirnames):
            if d in PACK_SKIP:
                if skipped is not None:
                    skipped.append(Path(dirpath, d).relative_to(root).as_posix() + "/")
            else:
                keep.append(d)
        dirnames[:] = keep
        for f in filenames:
            rel = Path(dirpath, f).relative_to(root).as_posix()
            if f in PACK_SKIP or f.endswith(PACK_SKIP_SUFFIXES):
                if skipped is not None:
                    skipped.append(rel)
                continue
            out.append(rel)
    return sorted(out)


def _stage(root: Path, dst: Path, skipped: list[str]) -> None:
    errors = []
    for rel in packable(root, skipped):
        src = root / rel
        if src.is_symlink():
            errors.append(f"包里不能有符号链接：{rel}")
            continue
        if not mf._rel_ok(rel):
            errors.append(f"不安全的路径：{rel}")
            continue
        if not src.is_file():
            errors.append(f"包里有不是普通文件的东西：{rel}")
            continue
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst / rel)
    # a symlinked folder is never walked into by os.walk: say so instead of silently leaving it out
    for dirpath, dirnames, _ in os.walk(root):
        for d in dirnames:
            p = Path(dirpath, d)
            if p.is_symlink() and d not in PACK_SKIP:
                errors.append(f"包里不能有符号链接：{p.relative_to(root).as_posix()}")
    if errors:
        raise mf.ManifestError(errors)


def write_zip(src: Path, files: list[str], out: Path) -> None:
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in sorted(files):
            zi = zipfile.ZipInfo(rel, date_time=ZIP_TIME)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3                       # unix, so the mode below is read
            zi.external_attr = (0o100644 & 0xFFFF) << 16
            zf.writestr(zi, (src / rel).read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def default_name(m: dict) -> str:
    return f"{m['id']}-{m['version']}{SUFFIX}"


def pack(root: str | Path, out: str | Path | None = None, *, force: bool = False, cwd: Path | None = None,
         source: str = "installed") -> dict[str, Any]:
    root = Path(str(root)).expanduser()
    if root.is_file() and root.name == mf.MANIFEST:
        root = root.parent
    if not root.is_dir() or not (root / mf.MANIFEST).is_file():
        raise PackError(f"{root} 不是插件文件夹（里面没有 {mf.MANIFEST}）")
    root = root.resolve()
    tmp = Path(tempfile.mkdtemp(prefix="genie-pack-"))
    try:
        stage = tmp / "pkg"
        stage.mkdir()
        skipped: list[str] = []
        _stage(root, stage, skipped)
        m = mf.validate_dir(stage, taken=mf.Taken(), source=source, strict_time=True)
        if out is None:
            target = (cwd or Path.cwd()) / default_name(m)
            if target.exists() and not force:
                raise PackError(f"{target} 已经存在：加 --force 覆盖，或用 --out 指定输出文件")
        else:
            target = Path(str(out)).expanduser()
            if target.is_dir():
                target = target / default_name(m)
            elif not target.name.endswith(SUFFIX):
                target = target.with_name(target.name + SUFFIX)
        target = target.resolve()
        if root == target.parent or root in target.parents:
            raise PackError("输出文件不能放在插件文件夹里面（下次打包会把它也装进去）：换个 --out")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = tmp / "out.zip"
        write_zip(stage, [f["path"] for f in m["files"]], part)
        size = part.stat().st_size
        if size > mf.MAX_ZIP:
            raise PackError(f"打包后 {size // 1024 // 1024} MB，超过上限 {mf.MAX_ZIP // 1024 // 1024} MB")
        # what we wrote must install: unpack it again the way install does and compare the content hash
        check_dir = tmp / "check"
        got = mf.extract_zip(part, check_dir)
        if mf.scan_package(got)["hash"] != m["hash"]:
            raise PackError("打包结果和检查过的文件不一致（内部错误），没有输出")
        digest = hashlib.sha256(part.read_bytes()).hexdigest()
        shutil.move(str(part), str(target))
        os.chmod(target, 0o644)
        return {"ok": True, "path": str(target), "size": size, "sha256": digest, "id": m["id"], "version": m["version"],
                "name": m["name"], "files": len(m["files"]), "hash": m["hash"],
                "skipped": sorted(skipped)[:50]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
