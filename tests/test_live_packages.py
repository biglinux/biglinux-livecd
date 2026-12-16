from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "biglinux-livecd/usr/lib/biglinux-livecd/live-packages"
)


def add_entry(database: Path, name: str, version: str, *, dependency=False) -> None:
    entry = database / f"{name}-{version}"
    entry.mkdir(parents=True)
    desc = f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%ARCH%\nany\n\n"
    desc += "%DEPENDS%\nglibc\nbash\n\n"
    if dependency:
        desc += "%REASON%\n1\n\n"
    (entry / "desc").write_text(desc, encoding="utf-8")
    files = f"%FILES%\nusr/\nusr/share/\nusr/share/{name}/\nusr/share/{name}/data\n\n"
    files += f"%BACKUP%\nusr/share/{name}/data\t0123\n\n"
    (entry / "files").write_text(files, encoding="utf-8")


@pytest.fixture
def live(tmp_path: Path) -> dict[str, str]:
    image = tmp_path / "sfs"
    add_entry(image / "rootfs/var/lib/pacman/local", "bash", "5.3-1")
    add_entry(image / "desktopfs/var/lib/pacman/local", "kate", "26.08-1")
    add_entry(image / "livefs/var/lib/pacman/local", "biglinux-livecd", "1.0-1")
    drivers = image / "mhwdfs/opt/mhwd/pkg"
    drivers.mkdir(parents=True)
    (drivers / "nvidia-utils-580.1-1-x86_64.pkg.tar.zst").touch()

    database = tmp_path / "local"
    add_entry(database, "bash", "5.3-1")
    add_entry(database, "kate", "26.08-1")
    add_entry(database, "nvidia-utils", "580.1-1")
    add_entry(database, "cowsay", "3.8.4-1")
    # Upgraded in the live session, it still belongs to the live layer only.
    add_entry(database, "biglinux-livecd", "1.1-1")
    add_entry(database, "perl-text", "1.0-1", dependency=True)

    files = tmp_path / "files"
    for name in ("cowsay", "perl-text"):
        (files / f"usr/share/{name}").mkdir(parents=True)
        (files / f"usr/share/{name}/data").write_text(name, encoding="utf-8")
    return {
        **os.environ,
        "image_root": str(image),
        "local_db": str(database),
        "files_root": str(files),
        "TMPDIR": str(tmp_path),
    }


def run(environment: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(SCRIPT), *args], env=environment, capture_output=True, text=True
    )


def test_lists_only_programs_added_live(live) -> None:
    result = run(live, "list")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["cowsay"]


def test_lists_nothing_outside_live(live) -> None:
    result = run({**live, "image_root": "/nonexistent"}, "list")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.skipif(
    shutil.which("pacman") is None, reason="pacman reads the rebuilt package"
)
def test_rebuilt_package_reads_as_installed(live, tmp_path: Path) -> None:
    command = (
        'source <(sed "/^case \\${1:-} in/,\\$d" "$0"); rebuild cowsay-3.8.4-1 "$1"'
    )
    subprocess.run(
        ["bash", "-c", command, str(SCRIPT), str(tmp_path)],
        env=live,
        check=True,
    )
    package = str(tmp_path / "cowsay-3.8.4-1.pkg.tar")

    info = subprocess.run(
        ["pacman", "-Qip", package],
        env={**live, "LC_ALL": "C"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    files = subprocess.run(
        ["pacman", "-Qlpq", package], capture_output=True, text=True, check=True
    ).stdout.split()

    # pacman lists backup files of installed packages only.
    pkginfo = subprocess.run(
        ["tar", "-xOf", package, ".PKGINFO"], capture_output=True, text=True, check=True
    ).stdout

    assert "Version         : 3.8.4-1" in info
    assert "Depends On      : glibc  bash" in info
    assert "backup = usr/share/cowsay/data" in pkginfo.splitlines()
    assert files == [
        "/usr/",
        "/usr/share/",
        "/usr/share/cowsay/",
        "/usr/share/cowsay/data",
    ]


def test_broken_package_keeps_others_offline(live, tmp_path: Path) -> None:
    log = tmp_path / "pacman.log"
    fake = tmp_path / "bin/pacman"
    fake.parent.mkdir()
    # A transaction holding broken.pkg.tar fails, as an unmet dependency does.
    fake.write_text(
        f'#!/bin/bash\nprintf "%s\\n" "$*" >>{log}\n[[ "$*" != *broken* ]]\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    command = (
        'source <(sed "/^case \\${1:-} in/,\\$d" "$0"); '
        "install_built /target a.pkg.tar broken.pkg.tar c.pkg.tar"
    )
    result = subprocess.run(
        ["bash", "-c", command, str(SCRIPT)],
        env={**live, "PATH": f"{fake.parent}:{live['PATH']}"},
        capture_output=True,
        text=True,
    )

    assert result.stdout.split() == ["broken.pkg.tar"]
    installs = log.read_text(encoding="utf-8").splitlines()
    assert installs[0].endswith("a.pkg.tar broken.pkg.tar c.pkg.tar")
    assert [line.split()[-1] for line in installs[1:]] == [
        "a.pkg.tar",
        "broken.pkg.tar",
        "c.pkg.tar",
        "broken.pkg.tar",
    ]


@pytest.mark.parametrize(("kept", "expected"), [(True, ["kate-26.09-1"]), (False, [])])
def test_upgrade_follows_installer_removal(
    live, tmp_path: Path, kept, expected
) -> None:
    add_entry(Path(live["local_db"]), "kate", "26.09-1")
    target = tmp_path / "target/var/lib/pacman/local"
    target.mkdir(parents=True)
    if kept:
        add_entry(target, "kate", "26.08-1")
    command = 'source <(sed "/^case \\${1:-} in/,\\$d" "$0"); new_entries "$1"'
    result = subprocess.run(
        ["bash", "-c", command, str(SCRIPT), str(tmp_path / "target")],
        env=live,
        capture_output=True,
        text=True,
        check=True,
    )

    upgrades = [entry for entry in result.stdout.split() if entry.startswith("kate")]
    assert upgrades == expected


@pytest.mark.parametrize(("files", "rebuilt"), [("%FILES%\n\n", True), (None, False)])
def test_metapackage_rebuilds_without_files(live, tmp_path: Path, files, rebuilt):
    entry = Path(live["local_db"]) / "big-meta-1.0-1"
    entry.mkdir()
    (entry / "desc").write_text(
        "%NAME%\nbig-meta\n\n%VERSION%\n1.0-1\n\n", encoding="utf-8"
    )
    if files is not None:
        (entry / "files").write_text(files, encoding="utf-8")
    command = (
        'source <(sed "/^case \\${1:-} in/,\\$d" "$0"); rebuild big-meta-1.0-1 "$1"'
    )
    result = subprocess.run(
        ["bash", "-c", command, str(SCRIPT), str(tmp_path)], env=live, check=False
    )

    # A metapackage has an empty file list; an entry without one was read
    # while it went away, and goes to the repositories instead.
    assert (result.returncode == 0) is rebuilt
    assert (tmp_path / "big-meta-1.0-1.pkg.tar").exists() is rebuilt
