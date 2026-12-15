"""Small wrappers around the system commands used by the installer UI."""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import threading
from collections.abc import Sequence


def get_command_output(command: Sequence[str], *, timeout: int = 30) -> str | None:
    try:
        result = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def pacman_query_installed() -> list[str]:
    if shutil.which("pacman") is None:
        return []
    output = get_command_output(["pacman", "-Qq"])
    return output.splitlines() if output else []


def pacman_required_by(packages: Sequence[str]) -> dict[str, list[str]]:
    """Map each installed package to the installed packages that depend on it."""
    if not packages or shutil.which("pacman") is None:
        return {}
    # "Required By" is a translated label, so pin the locale to parse it.
    output = get_command_output(
        ["env", "LC_ALL=C", "pacman", "-Qi", "--", *packages], timeout=60
    )
    if not output:
        return {}
    required_by: dict[str, list[str]] = {}
    name = ""
    field = ""
    for line in output.splitlines():
        if line[:1].isspace():
            # A value wrapped onto the next line belongs to the field above.
            key, value = field, line
        else:
            key, _sep, value = line.partition(":")
            key = key.strip()
            field = key
        if key == "Name":
            name = value.strip()
        elif key == "Required By" and name:
            values = [item for item in value.split() if item != "None"]
            required_by.setdefault(name, []).extend(values)
    return required_by


def start_as_live_user(command: Sequence[str]) -> bool:
    """Start a program as the live user, in that user's home and runtime
    directory, and report whether it started.

    The installer runs as root with HOME=/root and no XDG_RUNTIME_DIR, which
    `runuser` keeps: a browser or a window started that way cannot find the
    user's profile or session bus. BIGLINUX_LIVE_USER is set by the launcher;
    without a valid account, or for a program that is not there, nothing starts,
    and never as root."""
    try:
        account = pwd.getpwnam(os.environ["BIGLINUX_LIVE_USER"])
    except KeyError:
        return False
    if account.pw_uid == 0 or not os.access(command[0], os.X_OK):
        return False
    argv = [
        "/usr/bin/runuser",
        "-u",
        account.pw_name,
        "--",
        "/usr/bin/env",
        f"HOME={account.pw_dir}",
        f"XDG_RUNTIME_DIR=/run/user/{account.pw_uid}",
        *command,
    ]
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    # Reap the program when it ends instead of leaving a zombie.
    threading.Thread(target=process.wait, daemon=True).start()
    return True
