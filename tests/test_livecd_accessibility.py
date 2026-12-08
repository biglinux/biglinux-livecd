"""The setup wizard has to reach an accessibility bus.

The wizard labels its controls for screen readers, but until this was fixed
none of it reached AT-SPI on a KDE live session, so Orca had nothing to read:

* /etc/xdg/autostart/at-spi-dbus-bus.desktop and orca-autostart.desktop are
  OnlyShowIn=GNOME;Unity;, and the live session exports
  XDG_CURRENT_DESKTOP=KDE, so neither ever runs.
* the Wayland wizard runs on a private session bus (dbus-run-session), while
  org.a11y.Bus.service delegates activation to the user's systemd manager on
  the real bus - so nothing serves org.a11y.Bus where the wizard can see it,
  and GTK disables its bridge for the life of the process.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE = REPOSITORY / "biglinux-livecd"
STARTBIGLIVE = PACKAGE / "usr/bin/startbiglive"


def _helpers() -> str:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    start = source.index("_enable_accessibility() {")
    end = source.index(
        "\n#---------------------------------------"
        "----------------------------------------\n"
        "# Start kwin_wayland",
        start,
    )
    return source[start:end]


# Commands the helpers call are replaced with shell functions, not stub
# executables in tmp_path: where /tmp is mounted noexec, bash skips a stub it
# cannot execute and runs the real command further down PATH, so the tests
# talked to the host's own accessibility bus.
def _run(script: str, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.update(environment)
    return subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=merged,
    )


def test_the_toolkits_are_told_before_the_wizard_starts(tmp_path: Path) -> None:
    log = tmp_path / "settings"

    result = _run(
        f"""
_log() {{ :; }}
gsettings() {{ printf 'gsettings:%s\\n' "$*" >>"$LOG"; }}
{_helpers()}
_enable_accessibility
printf 'GTK_A11Y=%s\\n' "$GTK_A11Y" >>"$LOG"
printf 'QT_ACCESSIBILITY=%s\\n' "$QT_ACCESSIBILITY" >>"$LOG"
printf 'QT_LINUX_ACCESSIBILITY_ALWAYS_ON=%s\\n' \
    "$QT_LINUX_ACCESSIBILITY_ALWAYS_ON" >>"$LOG"
""",
        {"LOG": str(log)},
    )

    assert result.returncode == 0, result.stderr
    settings = log.read_text(encoding="utf-8")
    # GTK4 reads GTK_A11Y once while starting up and never reconsiders.
    assert "GTK_A11Y=atspi" in settings
    assert "QT_ACCESSIBILITY=1" in settings
    assert "QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1" in settings
    assert (
        "gsettings:set org.gnome.desktop.interface toolkit-accessibility true"
        in settings
    )


def test_a_missing_gsettings_does_not_stop_the_session(tmp_path: Path) -> None:
    # Accessibility is worth enabling, never worth failing the boot over.
    result = _run(
        f"""
set -euo pipefail
_log() {{ printf 'log:%s\\n' "$*" >>"$LOG"; }}
gsettings() {{ return 1; }}
{_helpers()}
_enable_accessibility
echo survived
""",
        {"LOG": str(tmp_path / "log")},
    )

    assert result.returncode == 0, result.stderr
    assert "survived" in result.stdout
    assert "Could not enable toolkit-accessibility" in (tmp_path / "log").read_text(
        encoding="utf-8"
    )


def test_the_session_accessibility_bus_is_handed_to_the_wizard() -> None:
    # The wizard cannot ask for org.a11y.Bus itself: it runs on a private
    # session bus and the service file delegates activation to the user's
    # systemd manager on the real one. Starting a launcher inside the private
    # bus would give the wizard an accessibility bus nobody else can reach,
    # so the address is fetched from the real bus and exported.
    result = _run(
        f"""
set -euo pipefail
_log() {{ :; }}
gdbus() {{ printf "('unix:path=/run/user/1000/at-spi/bus',)\\n"; }}
gsettings() {{ :; }}
{_helpers()}
_enable_accessibility
printf 'AT_SPI_BUS_ADDRESS=%s\\n' "${{AT_SPI_BUS_ADDRESS:-unset}}"
printf 'wizard_environment=%s\\n' "${{wizard_environment[*]:-unset}}"
""",
        {},
    )

    assert result.returncode == 0, result.stderr
    # Handed to the wizard's process, never exported: the shell that resolves it
    # is the one that later execs the Plasma session, and an exported address
    # outlives the socket it names.
    assert (
        "wizard_environment=AT_SPI_BUS_ADDRESS=unix:path=/run/user/1000/at-spi/bus\n"
        in result.stdout
    ), result.stdout


def test_a_session_without_an_accessibility_bus_still_starts(tmp_path: Path) -> None:
    # No bus is a wizard nobody can read, which is bad, and a session that
    # refuses to start, which is worse.
    log = tmp_path / "log"

    result = _run(
        f"""
set -euo pipefail
_log() {{ printf 'log:%s\\n' "$*" >>"$LOG"; }}
gdbus() {{ return 1; }}
gsettings() {{ :; }}
{_helpers()}
_enable_accessibility
printf 'AT_SPI_BUS_ADDRESS=%s\\n' "${{AT_SPI_BUS_ADDRESS:-unset}}"
printf 'wizard_environment=%s\\n' "${{wizard_environment[*]:-unset}}"
""",
        {"LOG": str(log)},
    )

    assert result.returncode == 0, result.stderr
    assert "AT_SPI_BUS_ADDRESS=unset" in result.stdout
    assert "No accessibility bus available" in log.read_text(encoding="utf-8")


def test_every_wizard_launch_carries_the_accessibility_environment() -> None:
    # Three fallback paths start the compositor (hardware, single GPU, software
    # rendering), and each one inherits the exported environment only if it
    # goes through the same helper. A plain dbus-run-session on any of them is
    # a wizard without accessibility on that hardware only, which is the
    # hardest kind to notice.
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    assert "dbus-run-session kwin_wayland" not in source
    # The three paths start kwin_wayland through the launcher they are given.
    chain = source[
        source.index("_run_in_kwin() {") : source.index("_start_kwin_wizard() {")
    ]
    launches = chain.count('kwin_wayland "${kwin_args[@]}"')
    assert launches >= 3
    assert chain.count('"${launcher[@]}"') == launches
    # The wizard's launcher carries its own environment, which is where the
    # accessibility bus address lives now that it is not exported, and that
    # environment has to be built before the compositor starts.
    wizard = source[source.index("_start_kwin_wizard() {") :]
    wizard = wizard[: wizard.index("\n}\n")]
    assert '_run_on_wizard_bus "${wizard_environment[@]}"' in wizard
    assert wizard.index("_enable_accessibility") < wizard.index("_run_in_kwin")


def test_a_stolen_accessibility_socket_is_restored_before_the_desktop(
    tmp_path: Path,
) -> None:
    # at-spi-bus-launcher unlinks the session's socket before binding its own,
    # so the launcher activated inside the wizard's private bus replaces it and
    # removes it when that bus ends. The launcher on the real bus survives and
    # keeps answering with the path it created, so the address looks fine and
    # nothing can connect to it - which is how every application in the desktop,
    # Orca included, ended up on "Failed to connect to socket".
    log = tmp_path / "log"

    result = _run(
        f"""
set -euo pipefail
_log() {{ printf 'log:%s\\n' "$*" >>"$LOG"; }}
gdbus() {{ printf "('unix:path=%s',)\\n" "$FAKE_SOCKET"; }}
systemctl() {{ printf 'systemctl:%s\\n' "$*" >>"$LOG"; }}
{_helpers()}
_restore_accessibility_bus
""",
        {
            "LOG": str(log),
            "FAKE_SOCKET": str(tmp_path / "at-spi/bus"),
        },
    )

    assert result.returncode == 0, result.stderr
    recorded = log.read_text(encoding="utf-8")
    assert "systemctl:--user restart at-spi-dbus-bus.service" in recorded, recorded


def test_a_live_accessibility_socket_is_left_alone(tmp_path: Path) -> None:
    # Restarting a working bus would drop every client already on it: a toolkit
    # connects once while starting up and never reconnects.
    log = tmp_path / "log"
    socket = tmp_path / "bus"

    result = _run(
        f"""
set -euo pipefail
_log() {{ printf 'log:%s\\n' "$*" >>"$LOG"; }}
gdbus() {{ printf "('unix:path=%s',)\\n" "$FAKE_SOCKET"; }}
systemctl() {{ printf 'systemctl:%s\\n' "$*" >>"$LOG"; }}
# A socket path holds at most 107 bytes; bound by its name from its directory,
# the socket fits under any TMPDIR.
(cd "${{FAKE_SOCKET%/*}}" &&
    python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' \
        "${{FAKE_SOCKET##*/}}")
{_helpers()}
_restore_accessibility_bus
""",
        {
            "LOG": str(log),
            "FAKE_SOCKET": str(socket),
        },
    )

    assert result.returncode == 0, result.stderr
    assert not log.exists() or "systemctl:" not in log.read_text(encoding="utf-8")


def test_the_desktop_session_starts_on_a_working_accessibility_bus() -> None:
    # The check belongs between the wizard and the session it hands over to:
    # before, there is nothing to repair, and after the exec there is no shell
    # left to repair it from.
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    assert source.index("\t_restore_accessibility_bus\n") < source.index(
        "\t\texec startkde-biglinux\n"
    )


def test_the_wizard_is_offered_once_per_boot(tmp_path: Path) -> None:
    # SDDM autologins with Relogin=true, so a live session that ends is started
    # again from the top. The wizard came back with it, in front of Calamares,
    # and took the keyboard: what the user typed next went into the wizard
    # instead of into the account fields.
    state_directory = tmp_path / "state"
    state_directory.mkdir()
    result = _run(
        f"""
set -euo pipefail
_log() {{ printf 'log:%s\\n' "$*"; }}
source {REPOSITORY}/biglinux-livecd/usr/lib/biglinux-livecd/live-state
live_state_directory=$STATE_DIRECTORY
{_helpers()}
_claim_setup_wizard && printf 'first=offered\\n' || printf 'first=skipped\\n'
_claim_setup_wizard && printf 'second=offered\\n' || printf 'second=skipped\\n'
""",
        {"STATE_DIRECTORY": str(state_directory)},
    )

    assert result.returncode == 0, result.stderr
    assert "first=offered" in result.stdout, result.stdout
    assert "second=skipped" in result.stdout, result.stdout
    # The marker lives in the live state directory, which is a tmpfs, so a real
    # reboot offers the wizard again.
    assert (state_directory / "big_wizard_offered").exists()


def test_every_wizard_path_asks_before_offering_it() -> None:
    # Three paths start the wizard - kwin, mutter and the X11 fallback - and a
    # path that forgets to ask replays it on exactly the machines whose
    # compositor is least reliable.
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    assert source.count("_claim_setup_wizard") == 4, source.count("_claim_setup_wizard")
