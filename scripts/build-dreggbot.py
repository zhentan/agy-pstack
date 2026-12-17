#!/usr/bin/env python3
"""Build dist/dr-eggbot/ from plugins/dr-eggbot/ and optionally install it.

Every output is built in a staging directory, normalized, and validated with
`agy plugin validate --strict` before anything existing is replaced. A
destination is only replaced when it is absent, empty, or already a dr-eggbot
plugin. A failed validation leaves the existing dist and install untouched,
and a failed swap restores the previous copy or leaves it on disk with its
recovery path. config.json is never read or written.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import fcntl
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

PLUGIN_NAME = "dr-eggbot"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "plugins" / PLUGIN_NAME
DEFAULT_OUT = REPO_ROOT / "dist" / PLUGIN_NAME
DEFAULT_INSTALL_DIR = Path.home() / ".gemini" / "config" / "plugins" / PLUGIN_NAME
SCRIPT_SUFFIXES = (".sh", ".py")
IGNORED_NAMES = ("__pycache__", "*.pyc", ".DS_Store")
STAGING_PREFIX = f".{PLUGIN_NAME}-staging-"
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1


@dataclass
class BuildReport:
    source: Path
    dist_root: Path
    version: str
    skills: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    executable_scripts: list[str] = field(default_factory=list)
    install_dir: Path | None = None
    validated: bool = False


def resolve_agy_bin() -> str:
    return shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")


def validate_plugin(plugin_dir: Path, agy_bin: str | None = None) -> None:
    cmd = [agy_bin or resolve_agy_bin(), "plugin", "validate", "--strict", str(plugin_dir)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as exc:
        raise RuntimeError(f"could not run {cmd[0]}: {exc}") from exc
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        raise RuntimeError(f"`{' '.join(cmd)}` exited {result.returncode}\n{output}")


def _abspath(path: Path) -> Path:
    return Path(os.path.abspath(os.path.expanduser(path)))


def _overlaps(a: Path, b: Path) -> bool:
    ra, rb = a.resolve(), b.resolve()
    return ra == rb or ra in rb.parents or rb in ra.parents


def _check_no_overlap(named_paths: dict[str, Path]) -> None:
    items = list(named_paths.items())
    for i, (name_a, a) in enumerate(items):
        for name_b, b in items[i + 1 :]:
            if _overlaps(a, b):
                raise ValueError(f"{name_a} {a} must not overlap {name_b} {b}")


def _check_owned_destination(target: Path) -> None:
    """Allow replacing target only if it is absent, empty, or a dr-eggbot plugin."""
    if target.is_symlink():
        raise ValueError(f"refusing to replace symlink {target}")
    if not target.exists():
        return
    if not target.is_dir():
        raise ValueError(f"refusing to replace {target}: not a directory")
    if not any(target.iterdir()):
        return
    manifest = target / "plugin.json"
    try:
        name = json.loads(manifest.read_text()).get("name") if manifest.is_file() and not manifest.is_symlink() else None
    except (OSError, ValueError, AttributeError):
        name = None
    if name != PLUGIN_NAME:
        raise ValueError(f"refusing to replace {target}: not a {PLUGIN_NAME} plugin (no plugin.json with name {PLUGIN_NAME!r})")


def _reject_symlinks(root: Path) -> None:
    """Reject root if it, or anything under it, is a symlink or a special file."""
    if root.is_symlink():
        raise ValueError(f"{root} is a symlink")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                raise ValueError(f"refusing symlink: {path}")
            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise ValueError(f"refusing special file: {path}")


def _read_plugin_manifest(root: Path) -> dict:
    """Return root/plugin.json, which must be a JSON object named dr-eggbot."""
    manifest_path = root / "plugin.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise FileNotFoundError(f"{root} has no plugin.json")
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"{manifest_path} is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("name") != PLUGIN_NAME:
        raise ValueError(f"{root} is not a {PLUGIN_NAME} plugin (plugin.json name must be {PLUGIN_NAME!r})")
    return manifest


def _is_script(rel: Path) -> bool:
    parts = rel.parts
    return (
        len(parts) >= 4
        and parts[0] == "skills"
        and parts[2] == "scripts"
        and rel.suffix in SCRIPT_SUFFIXES
    )


def _normalize_modes(root: Path) -> list[str]:
    """Dirs 0755, files 0644, skills/*/scripts/**/*.{sh,py} 0755.

    Only call on a private staging tree already checked by _reject_symlinks,
    so chmod never follows a link out of it.
    """
    scripts = []
    root.chmod(0o755)
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        mode = os.lstat(path).st_mode
        if stat.S_ISDIR(mode):
            path.chmod(0o755)
        elif not stat.S_ISREG(mode):
            raise ValueError(f"refusing non-regular file in staging: {path}")
        elif _is_script(rel):
            path.chmod(0o755)
            scripts.append(rel.as_posix())
        else:
            path.chmod(0o644)
    return scripts


def _stage(src: Path, staging_parent: Path) -> tuple[Path, Path, list[str]]:
    """Copy src into a fresh private staging root next to the destination.

    The copy opens every entry relative to its parent with O_NOFOLLOW, so a
    symlink swapped into src mid-copy is refused rather than followed. The
    private copy is then re-checked for links, its manifest identity is
    verified, and only then are modes normalized.
    """
    staging_parent.mkdir(parents=True, exist_ok=True)
    staging_root = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=staging_parent))
    staged = staging_root / PLUGIN_NAME
    try:
        _copy_tree_nofollow(src, staged)
        _reject_symlinks(staged)
        _read_plugin_manifest(staged)
        scripts = _normalize_modes(staged)
    except BaseException:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise
    return staging_root, staged, scripts


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _is_ignored(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in IGNORED_NAMES)


def _open_nofollow(name: str, flags: int, dir_fd: int, label: str) -> int:
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENXIO):
            raise ValueError(f"refusing symlink or special file: {label}") from exc
        raise


def _copy_dir_fd(src_fd: int, dst: Path, label: str) -> None:
    os.mkdir(dst, 0o700)
    for name in sorted(os.listdir(src_fd)):
        if _is_ignored(name):
            continue
        entry_label = f"{label}/{name}"
        mode = os.stat(name, dir_fd=src_fd, follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            fd = _open_nofollow(name, _DIR_FLAGS, src_fd, entry_label)
            try:
                _copy_dir_fd(fd, dst / name, entry_label)
            finally:
                os.close(fd)
        elif stat.S_ISREG(mode):
            fd = _open_nofollow(name, _FILE_FLAGS, src_fd, entry_label)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError(f"refusing non-regular file: {entry_label}")
                out_fd = os.open(dst / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "rb", closefd=False) as fin, os.fdopen(out_fd, "wb") as fout:
                    shutil.copyfileobj(fin, fout)
            finally:
                os.close(fd)
        else:
            raise ValueError(f"refusing symlink or special file: {entry_label}")


def _copy_tree_nofollow(src: Path, dst: Path) -> None:
    """Copy src to dst opening every entry by dir_fd with O_NOFOLLOW."""
    src_fd = _open_nofollow(str(src), _DIR_FLAGS, None, str(src))
    try:
        _copy_dir_fd(src_fd, dst, str(src))
    finally:
        os.close(src_fd)


@contextlib.contextmanager
def _exclusive_lock(lock_path: Path):
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _rename_noreplace(src: Path, dst: Path) -> None:
    """Move src to dst without ever overwriting an existing dst."""
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is not None:
            renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            renameat2.restype = ctypes.c_int
            rc = renameat2(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE)
            if rc == 0:
                return
            err = ctypes.get_errno()
            if err not in (errno.ENOSYS, errno.EINVAL):
                raise OSError(err, os.strerror(err), str(src), None, str(dst))
    st = os.lstat(src)
    if not stat.S_ISDIR(st.st_mode):
        os.link(src, dst, follow_symlinks=False)
        os.unlink(src)
        return
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    os.replace(src, dst)


def _swap_in(staging_root: Path, staged: Path, target: Path) -> None:
    """Move staged into target under an exclusive lock.

    Ownership is re-checked inside the lock. staging_root is removed only if
    the previous copy was never moved, the new copy landed, or the previous
    copy was restored. Otherwise `previous` stays on disk and the error names
    it, so a crash, interrupt, or competing writer can never delete it.
    """
    previous = staging_root / "previous"
    lock_path = staging_root.parent / f".{PLUGIN_NAME}-swap.lock"
    moved_previous = installed_new = restored_previous = False
    try:
        with _exclusive_lock(lock_path):
            _check_owned_destination(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                if os.path.lexists(target):
                    moved_previous = True
                    try:
                        os.replace(target, previous)
                    except BaseException:
                        moved_previous = os.path.lexists(previous)
                        raise
                    # An uncooperative writer outside the lock may have swapped
                    # something foreign into target after the check above.
                    _check_owned_destination(previous)
                os.replace(staged, target)
                installed_new = True
            except BaseException as exc:
                if moved_previous and not installed_new:
                    recovery = f"recover it with: mv '{previous}' '{target}'"
                    if os.path.lexists(target):
                        raise RuntimeError(
                            f"{target} appeared while installing ({exc!r}); left it alone. "
                            f"The previous copy is preserved at {previous}; {recovery}"
                        ) from exc
                    try:
                        _rename_noreplace(previous, target)
                        restored_previous = True
                    except BaseException as rollback_exc:
                        raise RuntimeError(
                            f"failed to install {target} ({exc!r}) and failed to restore the previous copy "
                            f"({rollback_exc!r}). The previous copy is preserved at {previous}; {recovery}"
                        ) from rollback_exc
                raise
    finally:
        if (not moved_previous) or installed_new or restored_previous:
            shutil.rmtree(staging_root, ignore_errors=True)
        else:
            shutil.rmtree(staged, ignore_errors=True)


def _staging_parent_for_install(install_dir: Path) -> Path:
    # Outside the plugins dir so a half-built copy is never discovered as a
    # plugin, but on the same filesystem so the swap is a pair of renames.
    return install_dir.parent.parent


def install_plugin(
    dist_root: Path,
    install_dir: Path = DEFAULT_INSTALL_DIR,
    validate: bool = True,
    agy_bin: str | None = None,
) -> None:
    """Stage dist_root, validate the staged copy, then swap it into install_dir."""
    dist_root = _abspath(dist_root)
    install_dir = _abspath(install_dir)
    _read_plugin_manifest(dist_root)
    _reject_symlinks(dist_root)
    _check_no_overlap({"dist": dist_root, "install-dir": install_dir})
    _check_owned_destination(install_dir)

    staging_root, staged, _ = _stage(dist_root, _staging_parent_for_install(install_dir))
    try:
        if validate:
            validate_plugin(staged, agy_bin)
    except BaseException:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise
    _swap_in(staging_root, staged, install_dir)


def build_dreggbot(
    source: Path = DEFAULT_SOURCE,
    dist_root: Path = DEFAULT_OUT,
    install_dir: Path | None = None,
    validate: bool = True,
    agy_bin: str | None = None,
) -> BuildReport:
    source = _abspath(source)
    dist_root = _abspath(dist_root)
    install_dir = _abspath(install_dir) if install_dir is not None else None

    _read_plugin_manifest(source)
    paths = {"source": source, "out": dist_root}
    if install_dir is not None:
        paths["install-dir"] = install_dir
    _check_no_overlap(paths)
    _reject_symlinks(source)
    _check_owned_destination(dist_root)
    if install_dir is not None:
        _check_owned_destination(install_dir)

    staging_root, staged, scripts = _stage(source, dist_root.parent)
    try:
        manifest = _read_plugin_manifest(staged)
        report = BuildReport(
            source=source,
            dist_root=dist_root,
            version=str(manifest.get("version", "")),
            skills=sorted(p.parent.name for p in staged.glob("skills/*/SKILL.md")),
            agents=sorted(p.stem for p in staged.glob("agents/*.md")),
            executable_scripts=scripts,
        )
        if validate:
            validate_plugin(staged, agy_bin)
    except BaseException:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise

    install_staging = None
    if install_dir is not None:
        try:
            install_staging = _stage(staged, _staging_parent_for_install(install_dir))
        except BaseException:
            shutil.rmtree(staging_root, ignore_errors=True)
            raise

    try:
        _swap_in(staging_root, staged, dist_root)
    except BaseException:
        if install_staging is not None:
            shutil.rmtree(install_staging[0], ignore_errors=True)
        raise
    if install_staging is not None:
        # The install copy is byte-identical to the dist copy validated above.
        install_root, install_staged, _ = install_staging
        _swap_in(install_root, install_staged, install_dir)
        report.install_dir = install_dir
    report.validated = validate
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="plugin source directory")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="build output directory")
    parser.add_argument("--install", action="store_true", help="install into --install-dir after building")
    parser.add_argument("--install-dir", type=Path, default=DEFAULT_INSTALL_DIR, help="plugin install directory")
    parser.add_argument("--no-validate", action="store_true", help="skip `agy plugin validate --strict`")
    parser.add_argument("--agy-bin", default=None, help="path to the agy CLI (default: PATH, then ~/.local/bin/agy)")
    args = parser.parse_args(argv)

    try:
        report = build_dreggbot(
            source=args.source,
            dist_root=args.out,
            install_dir=args.install_dir if args.install else None,
            validate=not args.no_validate,
            agy_bin=args.agy_bin,
        )
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"build-dreggbot: {exc}", file=sys.stderr)
        return 1

    print(f"built {PLUGIN_NAME} {report.version} -> {report.dist_root}")
    print(f"  skills: {', '.join(report.skills) or '-'}")
    print(f"  agents: {', '.join(report.agents) or '-'}")
    print(f"  validated: {'yes (--strict)' if report.validated else 'skipped'}")
    if report.install_dir:
        print(f"  installed: {report.install_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
