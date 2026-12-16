from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE = REPOSITORY / "biglinux-livecd"
LIVECD_SRC = PACKAGE / "usr/share/biglinux/livecd"
INSTALL_SETUP = PACKAGE / "usr/bin/biglinux-install-setup.sh"
STARTBIGLIVE = PACKAGE / "usr/bin/startbiglive"
sys.path.insert(0, str(LIVECD_SRC))

from services import SystemService  # noqa: E402
from xkb_names import layout_description  # noqa: E402


def test_live_state_atomic_publish_does_not_request_durability(
    monkeypatch, tmp_path: Path
) -> None:
    service = SystemService()
    service.live_state_dir = str(tmp_path)
    state_file = tmp_path / "big_keyboard"

    def reject_fsync(_descriptor: int) -> None:
        raise AssertionError("live state must not call fsync")

    monkeypatch.setattr(os, "fsync", reject_fsync)

    assert service._write_live_state_file(str(state_file), "br")
    assert state_file.read_text(encoding="utf-8") == "br"
    assert list(tmp_path.glob(".big_keyboard.*")) == []


def test_portals_stop_before_kwin(tmp_path: Path) -> None:
    """Guards: regression: the portal aborting when the wizard's KWin exits."""
    service = SystemService()
    service.live_state_dir = str(tmp_path)
    calls: list[tuple[list[str], bool]] = []

    def record(command, as_root=False, read_only=False, wait_for_completion=False):
        calls.append((list(command), wait_for_completion))
        return True, ""

    service._run_command = record
    service.finalize_setup()

    commands = [command for command, _wait in calls]
    stop = (
        [
            "systemctl",
            "--user",
            "stop",
            "*xdg-desktop-portal*.service",
        ],
        True,
    )
    assert stop in calls
    assert commands.index(stop[0]) < commands.index(["killall", "kwin_wayland"])


def run_bash(
    script: str, *, environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    merged_environment = os.environ.copy()
    merged_environment.update(environment)
    return subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=merged_environment,
    )


def test_wizard_writes_complete_plasma_keyboard_config(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    service = SystemService()
    commands: list[tuple[list[str], dict[str, object]]] = []
    state: dict[str, str] = {}

    def record_live_state(filepath: str, content: str) -> bool:
        state[filepath] = content
        return True

    monkeypatch.setattr(service, "get_desktop_environment", lambda: "other")
    monkeypatch.setattr(service, "_write_live_state_file", record_live_state)
    monkeypatch.setattr(
        service,
        "_run_command",
        lambda command, **kwargs: (
            commands.append((command.copy(), kwargs)) or (True, "")
        ),
    )

    service.apply_keyboard_layout("us(intl)")

    kxkbrc = (tmp_path / ".config/kxkbrc").read_text(encoding="utf-8")
    assert state["/tmp/big_keyboard"] == "us(intl)"
    assert "LayoutList=us\n" in kxkbrc
    assert "VariantList=intl\n" in kxkbrc
    assert "Use=true\n" in kxkbrc
    assert commands[1][0] == [
        "localectl",
        "set-x11-keymap",
        "us",
        "pc105",
        "intl",
        "terminate:ctrl_alt_bksp",
    ]


def test_startbiglive_applies_saved_keyboard_layout(tmp_path: Path) -> None:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    helpers_start = source.index("_valid_xkb_layout() {")
    helpers_end = source.index(
        "\n#-------------------------------------------------------------------------------\n# Anti-loop",
        helpers_start,
    )
    helpers = source[helpers_start:helpers_end]
    block_start = source.index(
        "#-------------------------------------------------------------------------------\n# Apply keyboard layout"
    )
    block_end = source.index(
        "\n#-------------------------------------------------------------------------------\n# Create user directories",
        block_start,
    )
    block = source[block_start:block_end]
    state_file = tmp_path / "big_keyboard"
    command_log = tmp_path / "commands"
    home = tmp_path / "home"
    home.mkdir()
    state_file.write_text("us(intl)", encoding="utf-8")

    result = run_bash(
        f"""
_log() {{ :; }}
display_manager=plasmalogin
plasma_display_manager=true
live_state_path() {{ printf '%s\\n' "$STATE_FILE"; }}
setxkbmap() {{ printf 'setxkbmap:%s\\n' "$*" >>"$COMMAND_LOG"; }}
sudo() {{ printf 'sudo:%s\\n' "$*" >>"$COMMAND_LOG"; }}
{helpers}
{block}
""",
        environment={
            "STATE_FILE": str(state_file),
            "COMMAND_LOG": str(command_log),
            "HOME": str(home),
        },
    )

    assert result.returncode == 0, result.stderr
    kxkbrc = (home / ".config/kxkbrc").read_text(encoding="utf-8")
    fcitx_profile = (home / ".config/fcitx5/profile").read_text(encoding="utf-8")
    commands = command_log.read_text(encoding="utf-8")
    assert "setxkbmap:us -variant intl\n" in commands
    assert (
        "sudo:-n localectl set-x11-keymap us pc105 intl terminate:ctrl_alt_bksp\n"
        in commands
    )
    assert "LayoutList=us\n" in kxkbrc
    assert "VariantList=intl\n" in kxkbrc
    assert 'Name="Live Keyboard"\n' in fcitx_profile
    assert "Default Layout=us\n" in fcitx_profile
    assert "DefaultIM=keyboard-us-intl\n" in fcitx_profile
    assert "Name=keyboard-us-intl\n" in fcitx_profile
    assert '0="Live Keyboard"\n' in fcitx_profile


def test_install_setup_writes_plasma_keyboard_config_from_target_layout(
    tmp_path: Path,
) -> None:
    root = tmp_path / "target"
    xorg_config = root / "etc/X11/xorg.conf.d/00-keyboard.conf"
    user_home = root / "home/tales"
    (root / "etc/skel").mkdir(parents=True)
    xorg_config.parent.mkdir(parents=True)
    user_home.mkdir(parents=True)
    (root / "usr/share/wayland-sessions").mkdir(parents=True)
    (root / "usr/share/wayland-sessions/plasma.desktop").write_text(
        "[Desktop Entry]\nName=Plasma\n",
        encoding="utf-8",
    )
    (root / "etc/passwd").write_text(
        "root:x:0:0:root:/root:/bin/bash\n"
        "tales:x:1000:1000:Tales:/home/tales:/bin/bash\n",
        encoding="utf-8",
    )
    xorg_config.write_text(
        'Section "InputClass"\n'
        '        Identifier "system-keyboard"\n'
        '        Option "XkbLayout" "br"\n'
        '        Option "XkbVariant" ""\n'
        "EndSection\n",
        encoding="utf-8",
    )
    command_log = tmp_path / "commands"

    result = run_bash(
        """
source "$INSTALL_SETUP"
chown() { printf 'chown:%s\\n' "$*" >>"$COMMAND_LOG"; }
root_mount=$TARGET_ROOT
apply_installed_keyboard_config
""",
        environment={
            "INSTALL_SETUP": str(INSTALL_SETUP),
            "TARGET_ROOT": str(root),
            "COMMAND_LOG": str(command_log),
        },
    )

    assert result.returncode == 0, result.stderr
    assert (root / "etc/big-default-config/keyboard").read_text(
        encoding="utf-8"
    ) == "br\n"
    for config_root in (root / "etc/skel/.config", user_home / ".config"):
        kxkbrc = (config_root / "kxkbrc").read_text(encoding="utf-8")
        fcitx_profile = (config_root / "fcitx5/profile").read_text(encoding="utf-8")
        assert "LayoutList=br\n" in kxkbrc
        assert "VariantList=\n" in kxkbrc
        assert "Default Layout=br\n" in fcitx_profile
        assert "DefaultIM=keyboard-br\n" in fcitx_profile
        assert "Name=keyboard-br\n" in fcitx_profile
    assert "chown:1000:1000 " in command_log.read_text(encoding="utf-8")


def test_layout_names_from_xkb(tmp_path: Path) -> None:
    listing = tmp_path / "evdev.lst"
    listing.write_text(
        "! model\n"
        "  pc105           Generic 105-key PC\n"
        "! layout\n"
        "  br              Portuguese (Brazil)\n"
        "  us              English (US)\n"
        "! variant\n"
        "  intl            us: English (US, intl., with dead keys)\n"
        "! option\n"
        "  grp             Switching to another layout\n",
        encoding="utf-8",
    )

    assert layout_description("br", listing) == "Portuguese (Brazil)"
    assert (
        layout_description("us(intl)", listing) == "English (US, intl., with dead keys)"
    )
    assert layout_description("grp", listing) is None
    assert layout_description("br", tmp_path / "missing.lst") is None


def test_each_language_names_its_country() -> None:
    entries = json.loads(
        (LIVECD_SRC / "assets/localization.json").read_text(encoding="utf-8")
    )

    assert entries
    assert [entry["code"] for entry in entries if not entry.get("countryOrig")] == []
