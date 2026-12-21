from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE = REPOSITORY / "biglinux-livecd"
KERNEL_OPTIONS = PACKAGE / "usr/lib/biglinux-livecd/kernel-options"
INSTALL_SETUP = PACKAGE / "usr/bin/biglinux-install-setup.sh"
STARTBIGLIVE = PACKAGE / "usr/bin/startbiglive"
LIVE_STATE = PACKAGE / "usr/lib/biglinux-livecd/live-state"
STORAGE_PROBE = PACKAGE / "usr/lib/biglinux-livecd/storage-probe"


def run_bash(
    script: str, *, environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    merged_environment = os.environ.copy()
    merged_environment.update(environment)
    # No terminal input: a stub that reads stdin would wait on it under -s.
    return subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=merged_environment,
        stdin=subprocess.DEVNULL,
    )


def make_stub(directory: Path, name: str, content: str) -> Path:
    path = directory / name
    path.write_text(f"#!/usr/bin/env bash\nset -eu\n{content}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_live_gpu_choices_do_not_reach_the_installed_system(tmp_path: Path) -> None:
    cmdline = tmp_path / "cmdline"
    cmdline.write_text(
        "BOOT_IMAGE=/boot/vmlinuz rw quiet splash driver=nonfree "
        "modprobe.blacklist=nouveau,nova_core,nova_drm module_blacklist=nouveau "
        "nvidia_drm.modeset=1 nvidia-drm.modeset=1 nvidia-drm.modeset nvidia_drm.modeset "
        "bdm.gpu=nvidia bignvidia=11 i915.enable_psr=0\n",
        encoding="utf-8",
    )
    result = run_bash(
        """
source "$KERNEL_OPTIONS"
kernel_cmdline_path=$CMDLINE
printf 'installed=%s\n' "$(installed_kernel_arguments)"
""",
        environment={"KERNEL_OPTIONS": str(KERNEL_OPTIONS), "CMDLINE": str(cmdline)},
    )
    assert result.returncode == 0, result.stderr
    # Hardware fixes chosen in the menu are kept; the GPU choices are not.
    assert result.stdout.splitlines() == ["installed=i915.enable_psr=0"]


def test_kernel_arguments_are_exact_allowlisted_and_sanitized(tmp_path: Path) -> None:
    cmdline = tmp_path / "cmdline"
    cmdline.write_text(
        "BOOT_IMAGE=/boot/vmlinuz rw quiet splash driver=nonfree "
        "notsshenable biglinux.bootcmd=$(touch_/tmp/pwn) safe=1 safe=1\n",
        encoding="utf-8",
    )
    result = run_bash(
        """
source "$KERNEL_OPTIONS"
kernel_cmdline_path=$CMDLINE
kernel_has_argument sshenable; printf 'ssh=%s\n' "$?"
printf 'installed=%s\n' "$(installed_kernel_arguments)"
printf 'sanitized=%s\n' "$(sanitize_installed_kernel_arguments 'quiet splash rw sshenable keep=1 keep=1 systemd.unit=multi-user.target checksum=y copytoram=y nouveau.modeset=0')"
printf 'allowed=%s\n' "$(live_boot_command_path only-calamares)"
live_boot_command_path '$(touch /tmp/pwn)' >/dev/null; printf 'rejected=%s\n' "$?"
""",
        environment={"KERNEL_OPTIONS": str(KERNEL_OPTIONS), "CMDLINE": str(cmdline)},
    )
    assert result.returncode == 0, result.stderr
    assert "ssh=1" in result.stdout
    assert "installed=notsshenable safe=1" in result.stdout
    assert "sanitized=quiet splash keep=1\n" in result.stdout
    assert "allowed=/usr/bin/only-calamares" in result.stdout
    assert "rejected=1" in result.stdout
    assert not Path("/tmp/pwn").exists()


def test_duplicate_boot_command_is_ambiguous(tmp_path: Path) -> None:
    cmdline = tmp_path / "cmdline"
    cmdline.write_text(
        "biglinux.bootcmd=konsole biglinux.bootcmd=only-calamares\n",
        encoding="utf-8",
    )
    result = run_bash(
        """
source "$KERNEL_OPTIONS"
kernel_cmdline_path=$CMDLINE
kernel_option_value biglinux.bootcmd >/dev/null
printf '%s\n' "$?"
""",
        environment={"KERNEL_OPTIONS": str(KERNEL_OPTIONS), "CMDLINE": str(cmdline)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "2"


def test_driver_selection_has_one_unambiguous_value(tmp_path: Path) -> None:
    cmdline = tmp_path / "cmdline"
    result = run_bash(
        """
source "$KERNEL_OPTIONS"
kernel_cmdline_path=$CMDLINE
printf 'missing=%s\\n' "$(kernel_driver)"
""",
        environment={"KERNEL_OPTIONS": str(KERNEL_OPTIONS), "CMDLINE": str(cmdline)},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "missing=free"

    cmdline.write_text("driver=nonfree\n", encoding="utf-8")
    result = run_bash(
        'source "$KERNEL_OPTIONS"; kernel_cmdline_path=$CMDLINE; kernel_driver',
        environment={"KERNEL_OPTIONS": str(KERNEL_OPTIONS), "CMDLINE": str(cmdline)},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "nonfree"

    # An unusable argument falls back to the default and says so, rather than
    # failing: livecd-tweaks used to mark its whole unit failed over this, and
    # calamares-biglinux used to refuse to prepare the installer profile.
    for unusable in ("driver=free driver=nonfree\n", "driver=nvidia\n"):
        cmdline.write_text(unusable, encoding="utf-8")
        result = run_bash(
            'source "$KERNEL_OPTIONS"; kernel_cmdline_path=$CMDLINE; kernel_driver',
            environment={
                "KERNEL_OPTIONS": str(KERNEL_OPTIONS),
                "CMDLINE": str(cmdline),
            },
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "free"
        assert "unusable driver=" in result.stderr


def test_grub_update_is_atomic_filtered_and_shell_safe(tmp_path: Path) -> None:
    root = tmp_path / "target"
    grub = root / "etc/default/grub"
    grub.parent.mkdir(parents=True)
    grub.write_text(
        'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash existing=1 '
        'evil=$(touch /tmp/biglinux-livecd-test-pwn)"\n'
        "GRUB_SAVEDEFAULT=true\n",
        encoding="utf-8",
    )
    grub.chmod(0o640)
    cmdline = tmp_path / "cmdline"
    cmdline.write_text(
        "BOOT_IMAGE=/boot/vmlinuz rw driver=nonfree sshenable "
        "biglinux.bootcmd=konsole live=ok live=ok\n",
        encoding="utf-8",
    )
    result = run_bash(
        """
source "$INSTALL_SETUP"
load_kernel_options
root_mount=$TARGET_ROOT
kernel_cmdline_path=$CMDLINE
write_grub_configuration "$GRUB_FILE"
bash -n "$GRUB_FILE"
source "$GRUB_FILE"
""",
        environment={
            "INSTALL_SETUP": str(INSTALL_SETUP),
            "TARGET_ROOT": str(root),
            "CMDLINE": str(cmdline),
            "GRUB_FILE": str(grub),
        },
    )
    assert result.returncode == 0, result.stderr
    content = grub.read_text(encoding="utf-8")
    assert "driver=" not in content
    assert "sshenable" not in content
    assert "biglinux.bootcmd" not in content
    assert content.count("live=ok") == 1
    assert "GRUB_SAVEDEFAULT=false" in content
    assert "GRUB_EARLY_INITRD_LINUX_STOCK=''" in content
    assert r"evil=\$(touch" in content
    assert stat.S_IMODE(grub.stat().st_mode) == 0o640
    assert not (tmp_path / "biglinux-livecd-test-pwn").exists()
    assert not Path("/tmp/biglinux-livecd-test-pwn").exists()


def test_grub_update_rejects_ambiguous_or_symlink_configuration(tmp_path: Path) -> None:
    root = tmp_path / "target"
    grub = root / "etc/default/grub"
    grub.parent.mkdir(parents=True)
    grub.write_text(
        'GRUB_CMDLINE_LINUX_DEFAULT="a=1"\nGRUB_CMDLINE_LINUX_DEFAULT="b=2"\n',
        encoding="utf-8",
    )
    cmdline = tmp_path / "cmdline"
    cmdline.write_text("quiet\n", encoding="utf-8")
    environment = {
        "INSTALL_SETUP": str(INSTALL_SETUP),
        "TARGET_ROOT": str(root),
        "CMDLINE": str(cmdline),
        "GRUB_FILE": str(grub),
    }
    ambiguous = run_bash(
        """
source "$INSTALL_SETUP"
load_kernel_options
root_mount=$TARGET_ROOT
kernel_cmdline_path=$CMDLINE
write_grub_configuration "$GRUB_FILE"
""",
        environment=environment,
    )
    assert ambiguous.returncode != 0

    real_grub = root / "etc/default/grub.real"
    real_grub.write_text('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
    grub.unlink()
    grub.symlink_to(real_grub)
    symlink = run_bash(
        """
source "$INSTALL_SETUP"
load_kernel_options
root_mount=$TARGET_ROOT
kernel_cmdline_path=$CMDLINE
write_grub_configuration "$GRUB_FILE"
""",
        environment=environment,
    )
    assert symlink.returncode != 0


def test_install_setup_accepts_regular_file_with_localized_stat(
    tmp_path: Path,
) -> None:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    make_stub(
        stubs,
        "stat",
        """
if [[ ${1:-} == -c && ${2:-} == %F ]]; then
    if [[ ${LC_ALL:-} == C ]]; then
        printf '%s\\n' 'regular file'
    else
        printf '%s\\n' 'arquivo comum'
    fi
    exit 0
fi
exec /usr/bin/stat "$@"
""".strip(),
    )
    root = tmp_path / "target"
    destination = root / "etc/big-default-config/theme"
    source = tmp_path / "live-theme"
    root.mkdir()
    source.write_text("dark\n", encoding="utf-8")
    result = run_bash(
        """
source "$INSTALL_SETUP"
root_mount=$TARGET_ROOT
copy_live_config "$SOURCE" "$DESTINATION"
""",
        environment={
            "INSTALL_SETUP": str(INSTALL_SETUP),
            "TARGET_ROOT": str(root),
            "SOURCE": str(source),
            "DESTINATION": str(destination),
            "LC_ALL": "pt_BR.UTF-8",
            "PATH": f"{stubs}:/usr/bin:/bin",
        },
    )
    assert result.returncode == 0, result.stderr
    assert destination.read_text(encoding="utf-8") == "dark\n"


def test_startbiglive_falls_back_when_sddm_runtime_is_unavailable(
    tmp_path: Path,
) -> None:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    start = source.index("user_id=$(id -u)")
    end = source.index("\n_check_loop_protection()")
    setup = source[start:end]
    result = run_bash(
        f"""
_log() {{ :; }}
{setup}
printf '%s\\n' "$attempt_file"
""",
        environment={"XDG_RUNTIME_DIR": str(tmp_path / "missing-runtime")},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "/tmp/startbiglive-attempts"


def test_startbiglive_passes_wizard_as_single_kwin_session(tmp_path: Path) -> None:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    start = source.index("_enable_accessibility() {")
    end = source.index("\n# Start mutter compositor", start)
    function = source[start:end]
    capture = tmp_path / "kwin-arguments"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # An executable, as the real one: the bus daemon it starts has to receive
    # the accessibility address in its own environment, which a shell function
    # standing in for it would never show.
    make_stub(
        bin_dir,
        "dbus-run-session",
        'printf "%s\\0" "$@" >"$CAPTURE"\n'
        'printf "%s" "${AT_SPI_BUS_ADDRESS-}" >"$CAPTURE.address"\nsleep 0.2\n',
    )
    result = run_bash(
        f"""
_log() {{ :; }}
gsettings() {{ :; }}
gdbus() {{ printf "%s\\n" "('unix:path=/run/user/1000/at-spi/bus',)"; }}
_detect_multi_gpu() {{
    is_multi_gpu=0
    primary_card=
    has_nvidia_proprietary=0
}}
sleep() {{ :; }}
{function}
_start_kwin_wizard
""",
        environment={
            "CAPTURE": str(capture),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "AT_SPI_BUS_ADDRESS": "",
        },
    )
    assert result.returncode == 0, result.stderr
    # Services the private bus starts take the daemon's environment: without
    # the address there, a portal starts an accessibility bus of its own.
    assert (
        tmp_path / "kwin-arguments.address"
    ).read_text() == "unix:path=/run/user/1000/at-spi/bus"
    # The wizard command has to stay a single argument, or kwin takes "main.py"
    # for one of its own options.
    arguments = capture.read_bytes().split(b"\0")[:-1]
    assert arguments == [
        b"--config-file=/usr/share/biglinux/livecd/wizard-bus.conf",
        b"--",
        b"kwin_wayland",
        b"--drm",
        b"--no-lockscreen",
        b"--exit-with-session",
        b"/usr/bin/python /usr/share/biglinux/livecd/main.py",
    ], arguments


def test_startbiglive_defers_noncritical_work_until_after_wizard() -> None:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    assert 'systemctl status "$dm"' not in source
    assert "_configure_x11_mirroring &" in source
    wizard_launch = source.index('_log "Starting setup wizard on X11"')
    theme_sync = source.index(
        "# This is not required by the wizard and can wait until its first interaction"
    )
    assert wizard_launch < theme_sync


def test_startbiglive_resets_early_portals_before_gnome(tmp_path: Path) -> None:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    function_start = source.index("_reset_gnome_portals() {")
    function_end = source.index("\n}\n", function_start) + 3
    function = source[function_start:function_end]
    command_log = tmp_path / "commands"
    result = run_bash(
        f"""
dbus-update-activation-environment() {{
    printf 'dbus:%s\\n' "$*" >>"$COMMAND_LOG"
}}
systemctl() {{
    printf 'systemctl:%s\\n' "$*" >>"$COMMAND_LOG"
}}
{function}
_reset_gnome_portals
""",
        environment={"COMMAND_LOG": str(command_log)},
    )
    assert result.returncode == 0, result.stderr
    assert command_log.read_text(encoding="utf-8").splitlines() == [
        (
            "dbus:--systemd DESKTOP_SESSION XDG_SESSION_DESKTOP "
            "GDMSESSION XDG_CURRENT_DESKTOP"
        ),
        (
            "systemctl:--user import-environment DESKTOP_SESSION "
            "XDG_SESSION_DESKTOP GDMSESSION XDG_CURRENT_DESKTOP"
        ),
        (
            "systemctl:--user stop xdg-desktop-portal.service "
            "xdg-desktop-portal-gtk.service "
            "xdg-desktop-portal-gnome.service"
        ),
    ]
    gnome_branch = source.index('elif [[ "$display_manager" == "gdm" ]]')
    reset = source.index("_reset_gnome_portals", gnome_branch)
    session = source.index("exec startgnome-community", gnome_branch)
    assert reset < session


def test_live_state_defaults_publish_plasma_contract(tmp_path: Path) -> None:
    state_directory = tmp_path / "state"
    default_config = tmp_path / "etc/big-default-config"
    legacy_theme = tmp_path / "etc/default-theme-biglinux"
    legacy_desktop = tmp_path / "etc/big_desktop_changed"
    state_directory.mkdir()
    default_config.mkdir(parents=True)
    result = run_bash(
        """
source "$LIVE_STATE"
sudo() {
    if [[ ${1:-} == -n ]]; then
        shift
    fi
    "$@"
}
live_state_directory=$STATE_DIRECTORY
live_state_default_config_directory=$DEFAULT_CONFIG
live_state_legacy_theme_path=$LEGACY_THEME
live_state_legacy_desktop_path=$LEGACY_DESKTOP
write_live_state desktop-theme biglinux
write_live_state desktop classic
install_live_state_defaults
""",
        environment={
            "LIVE_STATE": str(LIVE_STATE),
            "STATE_DIRECTORY": str(state_directory),
            "DEFAULT_CONFIG": str(default_config),
            "LEGACY_THEME": str(legacy_theme),
            "LEGACY_DESKTOP": str(legacy_desktop),
        },
    )
    assert result.returncode == 0, result.stderr
    assert (default_config / "theme").read_text(encoding="utf-8") == "biglinux"
    assert (default_config / "desktop").read_text(encoding="utf-8") == "classic"
    assert legacy_theme.read_text(encoding="utf-8") == "biglinux"
    assert legacy_desktop.read_text(encoding="utf-8") == "classic"


def test_startbiglive_prepares_plasma_defaults_before_session() -> None:
    source = STARTBIGLIVE.read_text(encoding="utf-8")
    function_start = source.index("_prepare_plasma_live_defaults() {")
    function_end = source.index("\n}\n", function_start) + 3
    function = source[function_start:function_end]
    assert "install_live_state_defaults" in function
    assert 'rm -f -- "$HOME/.big_desktop_theme"' in function
    assert '"$HOME/.kdebiglinux/lastlogin"' in function
    assert '"$HOME/.kdebiglinux/lastused"' in function

    plasma_branch = source.index(
        'elif [[ $plasma_display_manager == true || "$display_manager" == "lxdm" ]]'
    )
    prepare = source.index("_prepare_plasma_live_defaults", plasma_branch)
    session = source.index("exec startkde-biglinux", plasma_branch)
    assert prepare < session


def test_wizard_defers_noninitial_pages_and_accessibility_backends() -> None:
    app_window = (PACKAGE / "usr/share/biglinux/livecd/ui/app_window.py").read_text(
        encoding="utf-8"
    )
    imports = app_window.split("logger = get_logger()", 1)[0]
    assert "from ui.keyboard_view import KeyboardView" not in imports
    assert "from ui.desktop_view import DesktopView" not in imports
    assert "from ui.theme_view import ThemeView" not in imports
    # The screen reader is never stopped behind its user's back
    assert "ensure_orca_disabled" not in app_window
    assert '"ui.keyboard_view"' in app_window
    assert "GLib.idle_add(self._preload_next_module)" in app_window
    assert "if not lang_code or not is_accessibility_enabled():" in app_window

    language_view = (
        PACKAGE / "usr/share/biglinux/livecd/ui/language_view.py"
    ).read_text(encoding="utf-8")
    assert "def _connect_speechd(self):" in language_view
    assert language_view.index("def _connect_speechd(self):") < language_view.index(
        "speechd.SSIPClient"
    )


def test_wizard_does_not_gate_the_integrity_check() -> None:
    # systemd starts the check with the session now, so the wizard no longer
    # publishes a readiness marker for a path unit that no longer exists.
    application = (PACKAGE / "usr/share/biglinux/livecd/application.py").read_text(
        encoding="utf-8"
    )
    assert "_mark_wizard_visible" not in application
    assert "biglinux-live-wizard-ready" not in application


def test_installer_prefers_current_gnome_settings_without_following_home_links(
    tmp_path: Path,
) -> None:
    homes = tmp_path / "home"
    homes.mkdir()
    fallback = tmp_path / "state/gnome-settings"
    fallback.parent.mkdir()
    fallback.write_text("fallback", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    unsafe_home = homes / "unsafe"
    unsafe_home.symlink_to(outside, target_is_directory=True)
    safe_settings = homes / "live/.config/dconf/settings.gnome"
    safe_settings.parent.mkdir(parents=True)
    safe_settings.write_text("current", encoding="utf-8")
    result = run_bash(
        """
source "$INSTALL_SETUP"
current_gnome_settings_source "$HOMES" "$FALLBACK"
""",
        environment={
            "INSTALL_SETUP": str(INSTALL_SETUP),
            "HOMES": str(homes),
            "FALLBACK": str(fallback),
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(safe_settings.resolve())


def test_installer_copies_layout_switcher_state_to_skel(tmp_path: Path) -> None:
    root = tmp_path / "target"
    root.mkdir()
    source = tmp_path / "settings.json"
    source.write_text('{"active_layout":"G-Unity"}\n', encoding="utf-8")
    result = run_bash(
        """
source "$INSTALL_SETUP"
root_mount=$TARGET_ROOT
copy_gnome_app_settings_to_homes "$SOURCE"
""",
        environment={
            "INSTALL_SETUP": str(INSTALL_SETUP),
            "TARGET_ROOT": str(root),
            "SOURCE": str(source),
        },
    )
    assert result.returncode == 0, result.stderr
    installed = root / "etc/skel/.config/big-appearance/settings.json"
    assert installed.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "settings,expected",
    [
        # The live session moved to Minimal after the wizard recorded G-Unity.
        (
            "[org/communitybig/layout-switcher/runtime]\nactive-layout='Minimal'\n",
            {"active_layout": "Minimal"},
        ),
        (
            "[org/communitybig/layout-switcher/runtime]\nactive-layout='Desk UX'\n",
            {"active_layout": "Desk UX"},
        ),
        ("[org/gnome/shell]\nactive-layout='Minimal'\n", {"active_layout": "G-Unity"}),
        (
            "[org/communitybig/layout-switcher/runtime]\nactive-layout='a\"b'\n",
            {"active_layout": "G-Unity"},
        ),
        ("", {"active_layout": "G-Unity"}),
    ],
)
def test_installed_layout_record_follows_copied_settings(
    tmp_path: Path, settings: str, expected: dict[str, str]
) -> None:
    root = tmp_path / "target"
    root.mkdir()
    state = tmp_path / "settings.json"
    state.write_text('{"active_layout":"G-Unity"}\n', encoding="utf-8")
    current = tmp_path / "settings.gnome"
    current.write_text(settings, encoding="utf-8")
    result = run_bash(
        """
source "$INSTALL_SETUP"
root_mount=$TARGET_ROOT
copy_gnome_app_settings_to_homes "$STATE" "$(gnome_settings_layout "$CURRENT")"
""",
        environment={
            "INSTALL_SETUP": str(INSTALL_SETUP),
            "TARGET_ROOT": str(root),
            "STATE": str(state),
            "CURRENT": str(current),
        },
    )
    assert result.returncode == 0, result.stderr
    installed = root / "etc/skel/.config/big-appearance/settings.json"
    assert json.loads(installed.read_text(encoding="utf-8")) == expected


def test_live_state_write_is_atomic_and_rejects_unknown_names(tmp_path: Path) -> None:
    state_directory = tmp_path / "state"
    state_directory.mkdir()
    result = run_bash(
        """
source "$LIVE_STATE"
live_state_directory=$STATE_DIRECTORY
write_live_state language pt_BR
write_live_state unsupported value >/dev/null 2>&1; printf 'unsupported=%s\n' "$?"
""",
        environment={
            "LIVE_STATE": str(LIVE_STATE),
            "STATE_DIRECTORY": str(state_directory),
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "unsupported=1"
    state_file = state_directory / "big_language"
    assert state_file.read_text(encoding="utf-8") == "pt_BR"
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    assert list(state_directory.glob(".language.*")) == []


@pytest.mark.parametrize(("live_transport", "count"), [("usb", "2"), ("sata", "3")])
def test_efi_probe_sets_aside_only_an_external_live_medium(
    live_transport: str, count: str
) -> None:
    """A USB stick's own ESP is the image's; an internal disk the live system
    booted from may hold a system to match."""
    result = run_bash(
        """
source "$STORAGE_PROBE"
test_findmnt() { printf '%s\\n' /dev/sdb1; }
test_lsblk() {
    case "$*" in
        *PATH,RM,TRAN*)
            printf '%s\\n' \\
                'PATH="/dev/sdb1" RM="0" TRAN=""' \\
                "PATH=\\"/dev/sdb\\" RM=\\"0\\" TRAN=\\"$LIVE_TRANSPORT\\""
            ;;
        *PATH,TYPE,PARTTYPE,FSTYPE*)
            printf '%s\\n' \\
                'PATH="/dev/sda" TYPE="disk" PARTTYPE="" FSTYPE=""' \\
                'PATH="/dev/sda1" TYPE="part" PARTTYPE="c12a7328-f81f-11d2-ba4b-00a0c93ec93b" FSTYPE="vfat"' \\
                'PATH="/dev/sdb2" TYPE="part" PARTTYPE="C12A7328-F81F-11D2-BA4B-00A0C93EC93B" FSTYPE="vfat"' \\
                'PATH="/dev/sdc1" TYPE="part" PARTTYPE="0xef" FSTYPE=""' \\
                'PATH="/dev/sda2" TYPE="part" PARTTYPE="0x8300" FSTYPE="ext4"'
            ;;
        */dev/sdb2) printf '%s\\n' /dev/sdb2 /dev/sdb ;;
        */dev/sda1) printf '%s\\n' /dev/sda1 /dev/sda ;;
        */dev/sdc1) printf '%s\\n' /dev/sdc1 /dev/sdc ;;
        *) return 1 ;;
    esac
}
findmnt_command=test_findmnt
lsblk_command=test_lsblk
count_non_live_efi_partitions /run/miso/bootmnt
""",
        environment={
            "STORAGE_PROBE": str(STORAGE_PROBE),
            "LIVE_TRANSPORT": live_transport,
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == count


def test_efi_probe_follows_a_loopback_iso_to_its_stick() -> None:
    """An ISO file GRUB booted from a USB stick leaves /dev/loop0 as the live
    source; the stick holding the file is the medium set aside."""
    result = run_bash(
        """
source "$STORAGE_PROBE"
test_findmnt() {
    case "$*" in
        *--target\\ /run/miso/bootmnt*) printf '%s\\n' /dev/loop0 ;;
        *--target\\ /run/miso/img_dev/biglinux.iso*) printf '%s\\n' /dev/sdb1 ;;
        *) return 1 ;;
    esac
}
test_losetup() { printf '%s\\n' /run/miso/img_dev/biglinux.iso; }
test_lsblk() {
    case "$*" in
        *PATH,RM,TRAN\\ /dev/sdb1)
            printf '%s\\n' 'PATH="/dev/sdb1" RM="1" TRAN=""' \\
                'PATH="/dev/sdb" RM="1" TRAN="usb"'
            ;;
        *PATH,RM,TRAN\\ /dev/loop0)
            printf '%s\\n' 'PATH="/dev/loop0" RM="0" TRAN=""'
            ;;
        *PATH,TYPE,PARTTYPE,FSTYPE*)
            printf '%s\\n' 'PATH="/dev/sdb2" TYPE="part" PARTTYPE="0xc" FSTYPE="vfat"'
            ;;
        */dev/sdb2) printf '%s\\n' /dev/sdb2 /dev/sdb ;;
        *) return 1 ;;
    esac
}
fat_holds_efi_directory() { return 0; }
findmnt_command=test_findmnt
losetup_command=test_losetup
lsblk_command=test_lsblk
count_non_live_efi_partitions /run/miso/bootmnt
""",
        environment={"STORAGE_PROBE": str(STORAGE_PROBE)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0"


def test_efi_probe_counts_fat_partitions_that_hold_efi() -> None:
    """A FAT partition of another type counts when it holds \\EFI, on another
    USB stick too; the external live medium's own is never opened."""
    result = run_bash(
        """
source "$STORAGE_PROBE"
test_findmnt() { printf '%s\\n' /dev/sdb1; }
test_lsblk() {
    case "$*" in
        *PATH,RM,TRAN*)
            printf '%s\\n' 'PATH="/dev/sdb1" RM="1" TRAN=""' \\
                'PATH="/dev/sdb" RM="1" TRAN="usb"'
            ;;
        *PATH,TYPE,PARTTYPE,FSTYPE*)
            printf '%s\\n' \\
                'PATH="/dev/sda1" TYPE="part" PARTTYPE="0xc" FSTYPE="vfat"' \\
                'PATH="/dev/sda2" TYPE="part" PARTTYPE="" FSTYPE="vfat"' \\
                'PATH="/dev/sdb2" TYPE="part" PARTTYPE="0xc" FSTYPE="vfat"' \\
                'PATH="/dev/sde1" TYPE="part" PARTTYPE="0xc" FSTYPE="vfat"' \\
                'PATH="/dev/sdd" TYPE="disk" PARTTYPE="" FSTYPE="vfat"' \\
                'PATH="/dev/sda3" TYPE="part" PARTTYPE="0x83" FSTYPE="ext4"'
            ;;
        */dev/sdb2) printf '%s\\n' /dev/sdb2 /dev/sdb ;;
        */dev/sde1) printf '%s\\n' /dev/sde1 /dev/sde ;;
        */dev/sda*) printf '%s\\n' "${*##* }" /dev/sda ;;
        *) return 1 ;;
    esac
}
fat_holds_efi_directory() {
    printf 'opened %s\\n' "$1" >&2
    [[ $1 == /dev/sda1 || $1 == /dev/sde1 ]]
}
findmnt_command=test_findmnt
lsblk_command=test_lsblk
count_non_live_efi_partitions /run/miso/bootmnt
""",
        environment={"STORAGE_PROBE": str(STORAGE_PROBE)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "2"
    assert result.stderr.split() == [
        "opened",
        "/dev/sda1",
        "opened",
        "/dev/sda2",
        "opened",
        "/dev/sde1",
    ]


def test_mounted_fat_is_judged_by_its_mounts(tmp_path: Path) -> None:
    """Guards: a mounted partition is read through its own mounts, escaped
    targets included, since it cannot be mounted again read-only."""
    volume = tmp_path / 'a b"c'
    (volume / "EFI").mkdir(parents=True)
    plain = tmp_path / "plain"
    plain.mkdir()
    result = run_bash(
        r"""
source "$STORAGE_PROBE"
test_findmnt() {
    case "$*" in
        *sda1) printf 'FSROOT="/" TARGET="%s/a\x20b\x22c"\n' "$ROOT" ;;
        *sda2) printf 'FSROOT="/EFI/Boot" TARGET="/media/x"\n' ;;
        *sda3) printf 'FSROOT="/" TARGET="%s/plain"\n' "$ROOT" ;;
        *sda4) printf 'FSROOT="/" TARGET="%s/plain"\nFSROOT="/efi/boot" TARGET="/media/y"\n' "$ROOT" ;;
    esac
}
findmnt_command=test_findmnt
for partition in /dev/sda1 /dev/sda2 /dev/sda3 /dev/sda4; do
    fat_holds_efi_directory "$partition" && echo yes || echo no
done
""",
        environment={"STORAGE_PROBE": str(STORAGE_PROBE), "ROOT": str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["yes", "yes", "no", "yes"]


def test_efi_probe_fails_closed_when_device_ancestry_is_unavailable() -> None:
    result = run_bash(
        """
source "$STORAGE_PROBE"
test_findmnt() { printf '%s\n' /dev/sdb1; }
test_lsblk() { return 1; }
findmnt_command=test_findmnt
lsblk_command=test_lsblk
count_non_live_efi_partitions /run/miso/bootmnt
""",
        environment={"STORAGE_PROBE": str(STORAGE_PROBE)},
    )
    assert result.returncode != 0


def test_livecd_tweaks_requires_marker_and_exact_flags(tmp_path: Path) -> None:
    source = (PACKAGE / "usr/bin/livecd-tweaks").read_text(encoding="utf-8")
    source = source.replace(
        "source /usr/lib/biglinux-livecd/kernel-options",
        'source "$KERNEL_OPTIONS"',
    )
    test_script = tmp_path / "livecd-tweaks"
    test_script.write_text(source, encoding="utf-8")
    log = tmp_path / "calls"
    executable = Path("/usr/bin/true")
    marker = tmp_path / "livefs-pkgs.txt"
    cmdline = tmp_path / "cmdline"
    console = tmp_path / "console"
    wallpaper_config = tmp_path / "lightdm-wallpaper.conf"
    pam_config = tmp_path / "lightdm-autologin"
    ssh_config = tmp_path / "sshd_config"
    ssh_config_directory = tmp_path / "sshd_config.d"
    ssh_config_directory.mkdir()
    ssh_config.write_text("Include /etc/ssh/sshd_config.d/*.conf\n", encoding="utf-8")
    environment = {
        "KERNEL_OPTIONS": str(KERNEL_OPTIONS),
        "TEST_SCRIPT": str(test_script),
        "TEST_LOG": str(log),
        "CMDLINE": str(cmdline),
        "MARKER": str(marker),
        "CONSOLE": str(console),
        "EXECUTABLE": str(executable),
        "WALLPAPER_CONFIG": str(wallpaper_config),
        "PAM_CONFIG": str(pam_config),
        "SSH_CONFIG": str(ssh_config),
        "SSH_CONFIG_DIRECTORY": str(ssh_config_directory),
    }
    command = """
source "$TEST_SCRIPT"
# The machine running the tests may have no user with UID 1000
id() { printf 'liveuser\\n'; }
test_systemctl() { printf 'systemctl:%s\n' "$*" >>"$TEST_LOG"; }
test_mount() { printf 'mount:%s\n' "$*" >>"$TEST_LOG"; }
test_mountpoint() { return 1; }
    test_chpasswd() {
    local password
    IFS= read -r password
    printf 'chpasswd:%s\n' "$password" >>"$TEST_LOG"
    }
    test_sshd() {
        if [[ ${1:-} == -t ]]; then
            return 0
        fi
        if [[ ${1:-} == -T && ${3:-} == user=root,* ]]; then
            printf 'permitrootlogin no\\n'
        else
            printf 'passwordauthentication yes\\nkbdinteractiveauthentication no\\n'
        fi
    }
kernel_cmdline_path=$CMDLINE
live_marker=$MARKER
console_path=$CONSOLE
systemctl_bin=test_systemctl
mount_bin=test_mount
mountpoint_bin=test_mountpoint
    chpasswd_bin=test_chpasswd
        sshd_bin=test_sshd
    sshd_config=$SSH_CONFIG
    sshd_config_directory=$SSH_CONFIG_DIRECTORY
    sshd_dropin=$SSH_CONFIG_DIRECTORY/90-biglinux-live.conf
    sshd_include_pattern='^Include '
lightdm_wallpaper_config=$WALLPAPER_CONFIG
lightdm_autologin_pam=$PAM_CONFIG
mkinitcpio_path=$EXECUTABLE
mkinitcpio_shim=$EXECUTABLE
main
"""
    cmdline.write_text("notsshenable driver=notfree\n", encoding="utf-8")
    no_marker = run_bash(command, environment=environment)
    assert no_marker.returncode == 0, no_marker.stderr
    assert not log.exists()

    marker.touch()
    wallpaper_config.write_text(
        "[Seat:*]\ndisplay-setup-script=/usr/bin/slow-wallpaper-sync\n",
        encoding="utf-8",
    )
    pam_config.write_text(
        "auth required pam_unix.so\n-session optional pam_gnome_keyring.so auto_start\n"
        "-session optional pam_kwallet5.so auto_start\n",
        encoding="utf-8",
    )
    cmdline.write_text("driver=free sshenable\n", encoding="utf-8")
    enabled = run_bash(command, environment=environment)
    assert enabled.returncode == 0, enabled.stderr
    calls = log.read_text(encoding="utf-8")
    assert "systemctl:mask --runtime --now mhwd-live.service" in calls
    assert f"mount:--bind {executable} {executable}" not in calls
    assert "chpasswd:liveuser:big\n" in calls
    assert "systemctl:restart sshd.service" in calls
    assert "WARNING: Live SSH enabled" in console.read_text(encoding="utf-8")
    assert "display-setup-script" not in wallpaper_config.read_text(encoding="utf-8")
    assert "pam_gnome_keyring" not in pam_config.read_text(encoding="utf-8")
    assert "pam_kwallet5" not in pam_config.read_text(encoding="utf-8")
    assert "preload_wizard_runtime" in source
    assert "PYTHONPATH=$wizard_directory" in source


def test_privileged_installer_uses_a_minimal_environment() -> None:
    with tempfile.TemporaryDirectory(
        prefix=".test-polkit-", dir=REPOSITORY
    ) as directory:
        test_directory = Path(directory)
        stubs = test_directory / "stubs"
        stubs.mkdir()
        log = test_directory / "sudo-arguments"
        make_stub(stubs, "id", "printf '1000\\n'")
        make_stub(stubs, "gsettings", "printf \"'prefer-dark'\\n\"")
        make_stub(
            stubs,
            "dbus-send",
            "printf '   string \"unix:path=/run/user/1000/at-spi/bus_0\"\\n'",
        )
        make_stub(stubs, "sudo", 'printf "%s\\n" "$@" >"$TEST_LOG"')
        wrapper = PACKAGE / "usr/bin/calamares-biglinux_polkit"
        result = subprocess.run(
            [str(wrapper), "--software-render"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env={
                "PATH": f"{stubs}:/usr/bin:/bin",
                "USER": "liveuser",
                "DISPLAY": ":1",
                "LANG": "pt_BR.UTF-8",
                "LANGUAGE": "pt_BR:pt",
                "LC_MESSAGES": "pt_BR.UTF-8",
                "DESKTOP_STARTUP_ID": "cinnamon-launcher_TIME1",
                "XDG_ACTIVATION_TOKEN": "activation-token-1",
                "LD_PRELOAD": "/tmp/evil.so",
                "TEST_LOG": str(log),
            },
        )
        assert result.returncode == 0, result.stderr
        arguments = log.read_text(encoding="utf-8")
    assert "/usr/bin/env\n-i\n" in arguments
    assert "BIGLINUX_LIVE_USER=liveuser" in arguments
    assert "ADW_DEBUG_COLOR_SCHEME=prefer-dark" in arguments
    assert "DISPLAY=:1" in arguments
    assert "LANGUAGE=pt_BR:pt" in arguments
    assert "LC_MESSAGES=pt_BR.UTF-8" in arguments
    assert "DESKTOP_STARTUP_ID=cinnamon-launcher_TIME1" in arguments
    assert "XDG_ACTIVATION_TOKEN=activation-token-1" in arguments
    assert "QT_QUICK_BACKEND=software" in arguments
    assert "LD_PRELOAD" not in arguments
    assert arguments.rstrip().endswith("/usr/bin/calamares-biglinux")


def test_installer_waits_in_one_foreground_flow() -> None:
    launcher = (PACKAGE / "usr/bin/calamares-biglinux").read_text(encoding="utf-8")
    assert "integrity-wait" in launcher
    assert "wait_for_verification |" in launcher
    assert "Verification complete" in launcher
    assert "The files are intact." in launcher
    assert "sleep 600 |" not in launcher
    assert "verification_dialog_pid" not in launcher


def test_packaging_no_longer_replaces_distribution_binaries() -> None:
    tracked_text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (
            PACKAGE / "usr/bin/livecd-tweaks",
            PACKAGE / "usr/bin/calamares-biglinux",
            REPOSITORY / "pkgbuild/biglinux-livecd.install",
        )
    )
    assert "calamares-manjaro" not in tracked_text
    assert "mv -f /usr/bin/calamares" not in tracked_text
    assert "cp -f /usr/bin/mhwd-live" not in tracked_text
    assert "cp -f /usr/bin/mkinitcpio" not in tracked_text
    assert not (PACKAGE / "usr/share/libalpm/hooks/99-biglinux-calamares.hook").exists()
    assert not (PACKAGE / "usr/share/libalpm/scripts/calamares-biglinux").exists()
    assert "enable livecd-tweaks.service" in (
        PACKAGE / "usr/lib/systemd/system-preset/50-biglinux-livecd.preset"
    ).read_text(encoding="utf-8")
    assert "enable biglinux-language-suggestion.service" in (
        PACKAGE / "usr/lib/systemd/system-preset/50-biglinux-livecd.preset"
    ).read_text(encoding="utf-8")
    pkgbuild = (REPOSITORY / "pkgbuild/PKGBUILD").read_text(encoding="utf-8")
    assert "for catalog in biglinux-livecd/locale/*.po" in pkgbuild
    # -c is --check-format plus the header and domain checks.
    assert "msgfmt -c" in pkgbuild
    assert "python -m compileall" in pkgbuild


def _run_integrity_gate(
    tmp_path: Path, prepare
) -> tuple[subprocess.CompletedProcess, str]:
    launcher = (PACKAGE / "usr/bin/calamares-biglinux").read_text(encoding="utf-8")
    start = launcher.index("# A state counts only as a regular file")
    end = launcher.index("\ncalamares_profile_resolver=", start)
    state = tmp_path / "integrity"
    state.mkdir()
    prepare(state)
    calls = tmp_path / "calls"
    dialog = tmp_path / "dialog"
    dialog.write_text(
        '#!/bin/sh\nprintf "%s|%s\\n" "$*" "$(cat)" >>"$CALLS"\n'
        '[ "$1" != integrity-wait ] || [ "$(tail -n1 "$CALLS" | cut -d"|" -f2)" = verified ]\n',
        encoding="utf-8",
    )
    dialog.chmod(0o755)
    script = (
        "set -uo pipefail\n"
        f"integrity_state_directory={shlex.quote(str(state))}\n"
        f"gtk_dialog=({shlex.quote(str(dialog))})\n"
        + launcher[start:end]
        + "\necho reached-installer\n"
    )
    result = run_bash(script, environment={"CALLS": str(calls)})
    return result, calls.read_text(encoding="utf-8") if calls.exists() else ""


def test_installer_refuses_media_that_failed_the_boot_check(tmp_path: Path) -> None:
    """A check that failed before the installer opened is reported, and the
    installer stops instead of copying a damaged image."""
    result, calls = _run_integrity_gate(
        tmp_path, lambda state: (state / "failed").write_text("", encoding="utf-8")
    )
    assert result.returncode == 1
    assert result.stderr == ""
    assert "reached-installer" not in result.stdout
    assert calls.splitlines()[0].startswith("integrity-wait") and calls.splitlines()[
        0
    ].endswith("|failed")
    assert calls.splitlines()[1].startswith("error --title=Verification failed")


def test_installer_trusts_only_a_verified_state_file(tmp_path: Path) -> None:
    def link_verified(state: Path) -> None:
        real = state.parent / "elsewhere"
        real.write_text("verified\n", encoding="utf-8")
        (state / "verified").symlink_to(real)
        (state / "failed").write_text("", encoding="utf-8")

    result, calls = _run_integrity_gate(tmp_path, link_verified)
    assert result.returncode == 1
    assert "reached-installer" not in result.stdout
    assert "error --title=Verification failed" in calls


def test_installer_goes_on_after_a_verified_check(tmp_path: Path) -> None:
    result, calls = _run_integrity_gate(
        tmp_path,
        lambda state: (state / "verified").write_text("verified\n", encoding="utf-8"),
    )
    assert result.returncode == 0
    assert "reached-installer" in result.stdout
    assert calls == ""


def test_wizard_bus_refuses_an_accessibility_launcher() -> None:
    """Guards: regression: the private bus started a second launcher that took
    the session's accessibility socket."""
    livecd = PACKAGE / "usr/share/biglinux/livecd"
    config = (livecd / "wizard-bus.conf").read_text(encoding="utf-8")
    services = "<servicedir>/usr/share/biglinux/livecd/wizard-bus-services</servicedir>"
    # dbus-daemon takes a service from the first directory listed.
    assert config.index(services) < config.index(
        "<include>/usr/share/dbus-1/session.conf</include>"
    )
    service = (livecd / "wizard-bus-services/org.a11y.Bus.service").read_text(
        encoding="utf-8"
    )
    assert service.splitlines() == [
        "[D-BUS Service]",
        "Name=org.a11y.Bus",
        "Exec=/usr/bin/false",
    ]
    assert (
        "--config-file=/usr/share/biglinux/livecd/wizard-bus.conf"
        in STARTBIGLIVE.read_text(encoding="utf-8")
    )
