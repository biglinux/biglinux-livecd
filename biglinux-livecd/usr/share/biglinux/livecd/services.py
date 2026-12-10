import json
import os
import re
import subprocess
import tempfile
from typing import List, Tuple

from config import PreviousSetup, SetupConfig
from desktop_theme import (
    apply_packaged_theme,
    available_theme_names,
    modify_settings_file,
    settings_file_path,
)
from desktop_theme import (
    apply_simple_theme as apply_simple_desktop_theme,
)
from logging_config import get_logger
from user_config import read_text, update_ini_file
from user_config import write_text as write_user_config_text

logger = get_logger()

LANGUAGE_PATTERN = re.compile(r"[a-z]{2,3}(_[A-Z]{2})?")
TIMEZONE_PATTERN = re.compile(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+)*")
# An ISO volume UUID is its build time, such as 2026-10-03-05-00-20-00, so
# layer names sort by build.
LAYER_NAME_PATTERN = re.compile(r"[0-9]{4}(-[0-9]{2}){6}")


class SystemService:
    def __init__(self, test_mode: bool = False):
        self.test_mode = test_mode
        if self.test_mode:
            logger.info(
                "--- RUNNING IN TEST MODE: No system changes will be applied. ---"
            )

        # Base paths from the original scripts
        self.base_themes_path = "/usr/share/biglinux/biglinux-themes-gui"
        self.desktop_list_script = os.path.join(
            self.base_themes_path, "list-desktops.sh"
        )
        self.desktop_apply_script = os.path.join(
            self.base_themes_path, "apply-desktop.sh"
        )
        self.theme_list_script = os.path.join(self.base_themes_path, "list-themes.sh")
        self.theme_apply_script = os.path.join(self.base_themes_path, "apply-theme.sh")

        # Image paths
        self.desktop_image_path = os.path.join(self.base_themes_path, "img/{}.svg")
        self.theme_image_path = os.path.join(self.base_themes_path, "img/{}.png")
        self.assets_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "assets")
        )
        # Layout metadata, configuration, and preparation are owned by
        # layout-switcher. This package only consumes its installer manifest.
        self.gnome_layouts_icons_path = "/usr/share/layout-switcher/icons"
        self.gnome_layout_exporter = "/usr/bin/layout-switcher-export"
        self.gnome_app_settings_file = os.path.expanduser(
            "~/.config/big-appearance/settings.json"
        )
        self._gnome_catalog_cache: list[dict[str, str]] | None = None

        # Boot-scoped live state consumed by startbiglive and install setup.
        self.live_state_dir = "/tmp"
        self.language_state_file = "/tmp/big_language"
        self.keyboard_state_file = "/tmp/big_keyboard"
        self.desktop_state_file = "/tmp/big_desktop_changed"
        self.gnome_layout_state_file = "/tmp/big_gnome_layout"
        self.gnome_settings_state_file = "/tmp/big_gnome_settings"
        self.gnome_app_settings_state_file = "/tmp/big_gnome_app_settings"
        self.theme_state_file = "/tmp/big_desktop_theme"
        self.display_profile_state_file = "/tmp/big_improve_display"
        self._gnome_input_sources: str | None = None

        # The home outlives the boot on persistent media and /tmp does not, so
        # the choices are kept there and copied back into the live state when
        # reused. Calamares keeps reading them from /tmp.
        self.setup_snapshot_file = os.path.expanduser(
            "~/.local/state/biglinux-livecd/setup.json"
        )
        self.snapshot_state_files = (
            self.language_state_file,
            self.keyboard_state_file,
            self.desktop_state_file,
            self.gnome_layout_state_file,
            self.gnome_settings_state_file,
            self.gnome_app_settings_state_file,
            self.theme_state_file,
            self.display_profile_state_file,
        )
        self._timezone = ""
        # Persistent media, as the live hook mounts it. The hook names the
        # running system layer after the ISO volume UUID, its build time.
        self.cowspace_dir = "/run/miso/cowspace"
        self.cow_directory_file = "/run/miso/cow_directory"
        self.boot_media_dir = "/run/miso/bootmnt"
        self.disk_uuid_dir = "/dev/disk/by-uuid"

    def _run_command(
        self,
        command: List[str],
        as_root: bool = False,
        read_only: bool = False,
        wait_for_completion: bool = False,
    ) -> Tuple[bool, str]:
        """
        Helper to run external commands.
        - If wait_for_completion or read_only is True, it runs synchronously and returns output.
        - Otherwise, it runs in the background (asynchronously) and detaches.
        """
        if self.test_mode and not read_only:
            logger.debug(
                f"[TEST MODE] Suppressed command: {'sudo ' if as_root else ''}{' '.join(command)}"
            )
            return True, ""

        if read_only:
            wait_for_completion = True

        if as_root:
            command.insert(0, "sudo")

        try:
            if wait_for_completion:
                # Run synchronously and capture output (for read-only commands)
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    check=True,
                    encoding="utf-8",
                )
                return True, result.stdout.strip()
            else:
                # Run in the background and detach
                # Redirect stdout/stderr to /dev/null to prevent terminal clutter
                subprocess.Popen(
                    command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                return True, ""  # Assume success on launch
        except FileNotFoundError:
            err_msg = f"Command not found: {command[0]}"
            logger.error(err_msg)
            return False, err_msg
        except subprocess.CalledProcessError as e:
            err_msg = f"Error running command '{' '.join(e.cmd)}': {e.stderr}"
            logger.error(err_msg)
            return False, e.stderr.strip()
        except Exception as e:
            err_msg = (
                f"An unexpected error occurred with command '{' '.join(command)}': {e}"
            )
            logger.error(err_msg)
            return False, str(e)

    def _write_live_state_file(self, filepath: str, content: str) -> bool:
        """Atomically commit one boot-scoped live state file."""
        if self.test_mode:
            logger.debug(
                f"[TEST MODE] Suppressed write to {filepath}: '{content[:50]}{'...' if len(content) > 50 else ''}'"
            )
            return True
        if os.path.dirname(filepath) != self.live_state_dir:
            logger.error("Refusing live state path outside the contract directory")
            return False
        temporary_path = ""
        try:
            directory_stat = os.lstat(self.live_state_dir)
            if not os.path.isdir(self.live_state_dir) or os.path.islink(
                self.live_state_dir
            ):
                raise OSError("live state directory is missing or unsafe")
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.live_state_dir,
                prefix=f".{os.path.basename(filepath)}.",
                delete=False,
            ) as temporary_file:
                temporary_path = temporary_file.name
                temporary_file.write(content)
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, filepath)
            temporary_path = ""
            directory_fd = os.open(
                self.live_state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
            try:
                verified_directory = os.fstat(directory_fd)
                if (verified_directory.st_dev, verified_directory.st_ino) != (
                    directory_stat.st_dev,
                    directory_stat.st_ino,
                ):
                    raise OSError("live state directory changed while writing")
            finally:
                os.close(directory_fd)
            return True
        except OSError as e:
            logger.error(f"Error writing to {filepath}: {e}")
            return False
        finally:
            if temporary_path:
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass

    def _remove_live_state_file(self, filepath: str) -> bool:
        if self.test_mode:
            logger.debug(f"[TEST MODE] Suppressed removal of {filepath}")
            return True
        if os.path.dirname(filepath) != self.live_state_dir:
            logger.error("Refusing live state path outside the contract directory")
            return False
        try:
            os.unlink(filepath)
        except FileNotFoundError:
            return True
        except OSError as error:
            logger.error(f"Error removing {filepath}: {error}")
            return False
        return True

    def _write_user_config_file(self, filepath: str, content: str) -> bool:
        if self.test_mode:
            return True
        try:
            write_user_config_text(filepath, content)
            return True
        except OSError as error:
            logger.error("Could not write user configuration: %s", error)
            return False

    def _update_ini_settings(
        self, filepath: str, section: str, settings: dict[str, str]
    ) -> bool:
        if self.test_mode:
            return True
        try:
            update_ini_file(filepath, section, settings)
            return True
        except (OSError, UnicodeError) as error:
            logger.error("Could not update user configuration: %s", error)
            return False

    def _apply_gtk_settings_ini(self, dark: bool, icon_theme: str):
        """Keep GTK settings.ini in sync for XFCE/Cinnamon sessions."""
        home = os.path.expanduser("~")
        gtk_theme = "adw-gtk3-dark" if dark else "adw-gtk3"
        prefer_dark = "true" if dark else "false"
        settings = {
            "gtk-application-prefer-dark-theme": prefer_dark,
            "gtk-theme-name": gtk_theme,
            "gtk-icon-theme-name": icon_theme,
        }

        for gtk_dir in ("gtk-3.0", "gtk-4.0"):
            settings_path = os.path.join(home, ".config", gtk_dir, "settings.ini")
            self._update_ini_settings(settings_path, "Settings", settings)

    def apply_language_settings(self, lang_code: str, timezone: str):
        """Applies language, locale, and timezone settings."""
        logger.info(f"Setting language to {lang_code} and timezone to {timezone}")
        self._timezone = timezone
        self._write_live_state_file(self.language_state_file, lang_code)

        self._run_command(["timedatectl", "set-timezone", timezone], as_root=True)
        self._run_command(["timedatectl", "set-ntp", "1"], as_root=True)
        self._run_command(
            ["localectl", "set-locale", f"LANG={lang_code}.UTF-8"], as_root=True
        )

    def apply_keyboard_layout(self, layout: str):
        """Applies the selected keyboard layout."""
        logger.info(f"Setting keyboard layout to: {layout}")
        layout_cleaned = layout.replace("\\", "")
        self._write_live_state_file(self.keyboard_state_file, layout_cleaned)
        self._apply_system_keymap(layout_cleaned)
        xkb_layout, xkb_variant = self._split_xkb_layout(layout_cleaned)

        home = os.path.expanduser("~")
        desktop_env = self.get_desktop_environment()

        if desktop_env == "Cinnamon":
            # Configure keyboard layout via dconf settings file for Cinnamon
            settings_file = settings_file_path(desktop_env)
            if settings_file:
                sources_value = f"[('xkb', '{layout_cleaned}')]"
                modify_settings_file(
                    self,
                    settings_file,
                    {
                        "org/cinnamon/desktop/input-sources": {
                            "sources": sources_value
                        },
                        "org/gnome/desktop/input-sources": {"sources": sources_value},
                    },
                )
                logger.info(
                    f"Configured keyboard layout '{layout_cleaned}' in settings.cinnamon"
                )
        elif desktop_env == "GNOME":
            xkb_id = f"{xkb_layout}+{xkb_variant}" if xkb_variant else xkb_layout
            self._gnome_input_sources = f"[('xkb', '{xkb_id}')]"
            settings_file = settings_file_path(desktop_env)
            self._stamp_gnome_input_sources(settings_file)
            logger.info(
                f"Configured keyboard layout '{layout_cleaned}' for GNOME input-sources"
            )
        else:
            # KDE/Plasma uses kxkbrc
            kxkbrc_path = os.path.join(home, ".config", "kxkbrc")
            kxkbrc_content = (
                "[Layout]\n"
                "DisplayNames=\n"
                f"LayoutList={xkb_layout}\n"
                "Model=pc105\n"
                "Options=terminate:ctrl_alt_bksp\n"
                "ResetOldOptions=true\n"
                "Use=true\n"
                f"VariantList={xkb_variant}\n"
            )
            self._write_user_config_file(kxkbrc_path, kxkbrc_content)

    def _apply_system_keymap(self, layout: str) -> None:
        self._run_command(["setxkbmap", layout])
        xkb_layout, xkb_variant = self._split_xkb_layout(layout)
        self._run_command(
            [
                "localectl",
                "set-x11-keymap",
                xkb_layout,
                "pc105",
                xkb_variant,
                "terminate:ctrl_alt_bksp",
            ],
            as_root=True,
        )

    def get_available_desktops(self) -> List[str]:
        """Returns a list of available desktop layout names."""
        if self.get_desktop_environment() == "GNOME":
            layouts = [entry["id"] for entry in self._get_gnome_layout_catalog()]
            if not layouts:
                logger.warning("No GNOME layouts reported by layout-switcher")
            return layouts

        if not os.path.exists(self.desktop_list_script):
            logger.warning(f"Desktop script not found at {self.desktop_list_script}")
            return []
        success, output = self._run_command([self.desktop_list_script], read_only=True)
        return output.splitlines() if success else []

    def apply_desktop_layout(self, layout: str):
        """Applies the selected desktop layout."""
        logger.info(f"Applying desktop layout: {layout}")
        if self.get_desktop_environment() == "GNOME":
            self.apply_gnome_desktop_layout(layout)
            return

        self._write_live_state_file(self.desktop_state_file, layout)
        self._run_command([self.desktop_apply_script, layout, "quiet"])

    def apply_gnome_desktop_layout(self, layout: str):
        """Prepare the selected GNOME layout for startgnome-community."""
        available = {entry["id"] for entry in self._get_gnome_layout_catalog()}
        if layout not in available:
            logger.error(f"GNOME layout not reported by layout-switcher: {layout}")
            return
        success, output = self._run_command(
            [self.gnome_layout_exporter, layout, "--manifest"],
            read_only=True,
        )
        if not success:
            logger.error(f"Could not export GNOME layout {layout}: {output}")
            return
        try:
            manifest = json.loads(output)
            settings_text = manifest["settings_gnome"]
            app_settings = manifest["app_settings"]
            if (
                manifest.get("layout") != layout
                or not isinstance(settings_text, str)
                or not settings_text.strip()
                or not isinstance(app_settings, dict)
                or not isinstance(app_settings.get("active_layout"), str)
            ):
                raise ValueError("invalid layout manifest")
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            logger.error(f"Invalid layout-switcher export for {layout}: {error}")
            return

        settings_file = settings_file_path("GNOME")
        if not self._write_user_config_file(settings_file, settings_text):
            return
        app_settings_text = (
            json.dumps(app_settings, ensure_ascii=False, indent=2) + "\n"
        )
        if not self._write_user_config_file(
            self.gnome_app_settings_file,
            app_settings_text,
        ):
            return

        self._stamp_gnome_input_sources(settings_file)

        self._write_live_state_file(self.desktop_state_file, layout)
        self._write_live_state_file(self.gnome_layout_state_file, layout)
        self._sync_gnome_settings_tmp()
        logger.info(f"Prepared GNOME layout '{layout}' in {settings_file}")

    def get_available_themes(self) -> List[str]:
        """Returns a list of available theme names."""
        return available_theme_names(self)

    def apply_theme(self, theme: str) -> bool:
        """Applies the selected theme."""
        return apply_packaged_theme(self, theme)

    def apply_simple_theme(self, theme: str) -> bool:
        """Apply an allowlisted light or dark desktop theme."""
        return apply_simple_desktop_theme(self, theme)

    def finalize_setup(self, config: SetupConfig):
        """
        Performs final setup steps, including creating flag files.

        State files are written to /tmp during the live session (see
        ``live_state_dir``). On install, biglinux-install-setup.sh copies them into
        /etc/big-default-config/ on the target system, renaming as it goes:

            /tmp/big_desktop_theme    -> /etc/big-default-config/theme
            /tmp/big_desktop_changed  -> /etc/big-default-config/desktop
            /tmp/big_gnome_layout     -> /etc/big-default-config/gnome-layout
            /tmp/big_improve_display  -> /etc/big-default-config/display-profile
            /tmp/big_gnome_settings   -> /etc/big-default-config/gnome-settings
                                         (also /etc/skel/.config/dconf/settings.gnome)

        A missing state file means "not selected": copy_live_config skips it and the
        installed system simply never sees the flag. The start<DE>-community scripts
        read /etc/big-default-config/ on first boot to apply these choices.

        Note that /run/biglinux-live/ is a different directory, used only by the
        Calamares and integrity helpers.

        A copy of the state also goes to ``setup_snapshot_file``, so the next
        boot of persistent media can offer to reuse it.
        """
        logger.info("Finalizing setup...")

        self._finalize_display_profile(config.enable_enhanced_contrast)
        self._save_setup_snapshot()
        # The portals the wizard started speak to its compositor and abort when
        # it goes away; the desktop session starts its own.
        self._run_command(
            [
                "systemctl",
                "--user",
                "stop",
                "*xdg-desktop-portal*.service",
            ],
            wait_for_completion=True,
        )
        self._run_command(["killall", "kwin_wayland"])

    def _running_layer(self) -> str:
        """The system layer this boot uses, such as ``@sys/<ISO UUID>/x86_64``."""
        try:
            return read_text(self.cow_directory_file).strip()
        except (OSError, UnicodeError) as error:
            logger.info("No persistent system layer: %s", error)
            return ""

    def _iso_build(self) -> str:
        """The boot media's volume UUID, which tells one ISO build from another.

        Read from udev's links, since the system layer named after it exists
        only with persist=sys; that name serves when copytoram unmounted the
        media. Empty when neither is there.
        """
        try:
            device = os.stat(self.boot_media_dir).st_dev
            for name in os.listdir(self.disk_uuid_dir):
                if os.stat(os.path.join(self.disk_uuid_dir, name)).st_rdev == device:
                    return name
        except OSError as error:
            logger.info("No live boot media: %s", error)
        layer = self._running_layer().split("/")
        return layer[1] if len(layer) > 1 and layer[0] == "@sys" else ""

    def _save_setup_snapshot(self) -> None:
        if self.test_mode or not self._timezone:
            return
        state = {}
        for path in self.snapshot_state_files:
            try:
                content = read_text(path)
            except FileNotFoundError:
                # A missing or empty file means the step was not selected.
                continue
            except (OSError, UnicodeError) as error:
                logger.error("Not saving the setup, %s is unreadable: %s", path, error)
                return
            if content:
                state[os.path.basename(path)] = content
        snapshot = {
            "build": self._iso_build(),
            "timezone": self._timezone,
            "state": state,
        }
        self._write_user_config_file(
            self.setup_snapshot_file, json.dumps(snapshot, ensure_ascii=False) + "\n"
        )

    def load_previous_setup(self) -> PreviousSetup | None:
        """Return the choices an earlier boot saved, or None if there are none."""
        names = {os.path.basename(path) for path in self.snapshot_state_files}
        try:
            snapshot = json.loads(read_text(self.setup_snapshot_file))
            state = snapshot["state"]
            timezone = snapshot["timezone"]
            build = snapshot["build"]
            if not (
                isinstance(state, dict)
                and all(
                    name in names and isinstance(content, str)
                    for name, content in state.items()
                )
                and isinstance(build, str)
                and isinstance(timezone, str)
                and TIMEZONE_PATTERN.fullmatch(timezone)
                and LANGUAGE_PATTERN.fullmatch(state.get("big_language", ""))
            ):
                raise ValueError("unexpected content")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
            logger.warning("Ignoring the saved setup: %s", error)
            return None
        # An unknown build on either side may be another one.
        current = self._iso_build()
        return PreviousSetup(state, timezone, bool(current) and build == current)

    def reuse_previous_setup(self, previous: PreviousSetup) -> bool:
        """Restore the saved choices as this boot's live state and finish.

        A write that fails puts back what the earlier ones replaced, so the
        wizard that runs instead starts from this boot's state.
        """
        replaced: list[tuple[str, str | None]] = []
        for name, content in previous.state.items():
            path = os.path.join(self.live_state_dir, name)
            try:
                before: str | None = read_text(path)
            except FileNotFoundError:
                before = None
            except (OSError, UnicodeError) as error:
                logger.error("Cannot read %s before restoring it: %s", path, error)
                before = ""
            if not self._write_live_state_file(path, content):
                for done, old in reversed(replaced):
                    if old is None:
                        self._remove_live_state_file(done)
                    else:
                        self._write_live_state_file(done, old)
                return False
            replaced.append((path, before))
        # The system layer may belong to another ISO build, or be new.
        self.apply_language_settings(previous.state["big_language"], previous.timezone)
        # The home kept the desktop's own keyboard settings, perhaps changed
        # since; only the system's keymap may be missing.
        if "big_keyboard" in previous.state:
            self._apply_system_keymap(previous.state["big_keyboard"])
        self.finalize_setup(
            SetupConfig(
                enable_enhanced_contrast="big_improve_display" in previous.state,
            )
        )
        return True

    def old_system_layers(self) -> list[str]:
        """Return the system layers older ISO builds left on persistent media.

        The live hook names the running layer in ``cow_directory_file`` as
        ``@sys/<ISO UUID>/<arch>``; without it nothing is offered for removal.
        A newer build's layer stays, so booting an older ISO keeps it.
        """
        current = self._running_layer().split("/")
        if (
            len(current) < 2
            or current[0] != "@sys"
            or not LAYER_NAME_PATTERN.fullmatch(current[1])
        ):
            return []
        root = os.path.join(self.cowspace_dir, "@sys")
        try:
            names = sorted(os.listdir(root))
        except (OSError, UnicodeError) as error:
            logger.info("No persistent system layers to list: %s", error)
            return []
        return [
            os.path.join(root, name)
            for name in names
            if LAYER_NAME_PATTERN.fullmatch(name)
            and name < current[1]
            and not os.path.islink(os.path.join(root, name))
            and os.path.isdir(os.path.join(root, name))
        ]

    def system_layers_size(self, layers: list[str]) -> int | None:
        """Bytes the layers take on disk, or None if they cannot be measured."""
        # Layers hold root-owned files the live user cannot read.
        success, output = self._run_command(
            ["du", "-sc", "--block-size=1", "--", *layers], as_root=True, read_only=True
        )
        try:
            return int(output.splitlines()[-1].split()[0]) if success else None
        except (IndexError, ValueError):
            logger.error("Unexpected du output: %s", output)
            return None

    def start_media_check(self) -> None:
        """Start the live media verification; the unit keeps it in the background."""
        self._run_command(
            ["systemctl", "start", "--no-block", "biglinux-integrity-check.service"],
            as_root=True,
        )

    def delete_system_layers(self, layers: list[str]) -> None:
        """Remove the layers in the background; the wizard does not wait."""
        logger.info("Removing system layers of other ISO builds: %s", layers)
        self._run_command(
            ["rm", "-rf", "--one-file-system", "--", *layers], as_root=True
        )

    def _finalize_display_profile(self, is_enabled: bool) -> None:
        action = "enable" if is_enabled else "disable"
        if is_enabled:
            self._write_live_state_file(self.display_profile_state_file, "enabled")
        else:
            self._remove_live_state_file(self.display_profile_state_file)
        # Before the wizard's KWin is killed: kscreen-doctor, which the script
        # runs, aborts when its compositor goes away under it.
        self._run_command(
            ["/usr/bin/icc_profile_apply", action],
            as_root=False,
            wait_for_completion=True,
        )

    def get_desktop_image_path(self, layout_name: str) -> str:
        if self.get_desktop_environment() == "GNOME":
            return os.path.join(self.gnome_layouts_icons_path, f"{layout_name}.svg")
        return self.desktop_image_path.format(layout_name)

    def get_theme_image_path(self, theme_name: str) -> str:
        return self.theme_image_path.format(theme_name)

    def get_desktop_display_name(self, layout_name: str) -> str:
        display_names = {
            entry["id"]: entry["display_name"]
            for entry in self._get_gnome_layout_catalog()
        }
        return display_names.get(layout_name, layout_name)

    def apply_icc_profile_settings(self, enabled: bool):
        """
        Applies ICC profile configuration immediately.
        This is called when a theme is selected, based on the switch state.
        """
        if enabled:
            logger.info("Applying ICC profile enabled settings...")
            self._write_live_state_file(self.display_profile_state_file, "enabled")
            self._run_command(
                ["/usr/bin/icc_profile_apply", "enable"],
                as_root=False,
            )
        else:
            logger.info("Applying ICC profile disabled settings...")
            self._remove_live_state_file(self.display_profile_state_file)
            self._run_command(
                ["/usr/bin/icc_profile_apply", "disable"],
                as_root=False,
            )

    def check_enhanced_contrast_availability(self) -> bool:
        """Checks for the AppleRGB ICC profile and if running on Wayland."""
        icc_profile_exists = os.path.exists("/usr/share/color/icc/colord/ECI-RGBv1.icc")
        logger.debug(f"ICC profile exists: {icc_profile_exists}")

        # Check if running on Wayland (works for GNOME, KDE, etc)
        wayland_running = False

        # Method 1: Check XDG_SESSION_TYPE environment variable
        session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        logger.debug(f"XDG_SESSION_TYPE: {session_type}")
        if session_type == "wayland":
            wayland_running = True

        # Method 2: Check if WAYLAND_DISPLAY is set
        wayland_display = os.environ.get("WAYLAND_DISPLAY", "")
        logger.debug(f"WAYLAND_DISPLAY: {wayland_display}")
        if not wayland_running and wayland_display:
            wayland_running = True

        # Method 3: Check for compositor processes (fallback)
        if not wayland_running:
            try:
                # Check for kwin_wayland (KDE) or gnome-shell on Wayland
                result = subprocess.run(
                    ["pgrep", "-x", "kwin_wayland"], capture_output=True, check=False
                )
                wayland_running = result.returncode == 0
            except FileNotFoundError:
                pass

        logger.info(
            f"Enhanced contrast availability: ICC={icc_profile_exists}, Wayland={wayland_running}, Result={icc_profile_exists and wayland_running}"
        )
        return icc_profile_exists and wayland_running

    def is_virtual_machine(self) -> bool:
        """Checks if the system is running inside a virtual machine using systemd-detect-virt."""
        try:
            # systemd-detect-virt returns 0 if in a VM, 1 otherwise.
            result = subprocess.run(
                ["systemd-detect-virt"], capture_output=True, check=False
            )
            return result.returncode == 0
        except FileNotFoundError:
            # Fallback if the command doesn't exist. Assume not a VM for safety.
            return False

    def get_desktop_environment(self) -> str:
        """Detects the desktop environment by checking specific startup files."""
        if os.path.exists("/usr/bin/startgnome-community"):
            return "GNOME"
        elif os.path.exists("/usr/bin/startcinnamon-community"):
            return "Cinnamon"
        elif os.path.exists("/usr/bin/startxfce-community"):
            return "XFCE"
        else:
            return "other"

    def is_simplified_environment(self) -> bool:
        """Checks if we should use simplified UI (GNOME/XFCE/Cinnamon)."""
        desktop_env = self.get_desktop_environment()
        return desktop_env in ["GNOME", "XFCE", "Cinnamon"]

    def uses_simple_theme_selector(self) -> bool:
        """Checks if the theme step should be light/dark only."""
        return self.get_desktop_environment() in ["GNOME", "XFCE", "Cinnamon"]

    def has_desktop_layout_step(self) -> bool:
        """Checks if the wizard should show the desktop layout step."""
        desktop_env = self.get_desktop_environment()
        return desktop_env == "GNOME" or not self.is_simplified_environment()

    def _get_gnome_layout_catalog(self) -> list[dict[str, str]]:
        if self._gnome_catalog_cache is not None:
            return self._gnome_catalog_cache
        success, output = self._run_command(
            [self.gnome_layout_exporter, "--catalog"],
            read_only=True,
        )
        if not success:
            logger.error(f"Could not query layout-switcher catalog: {output}")
            return []
        try:
            payload = json.loads(output)
            if not isinstance(payload, list):
                raise ValueError("catalog is not a list")
            catalog = []
            for entry in payload:
                if not isinstance(entry, dict):
                    raise ValueError("catalog entry is not an object")
                layout_id = entry.get("id")
                display_name = entry.get("display_name")
                if not isinstance(layout_id, str) or not re.fullmatch(
                    r"[a-z0-9]+(?:-[a-z0-9]+)*",
                    layout_id,
                ):
                    raise ValueError("invalid layout id")
                if not isinstance(display_name, str) or not display_name:
                    raise ValueError("invalid display name")
                catalog.append({"id": layout_id, "display_name": display_name})
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            logger.error(f"Invalid layout-switcher catalog: {error}")
            return []
        self._gnome_catalog_cache = catalog
        return catalog

    @staticmethod
    def _split_xkb_layout(layout: str) -> tuple[str, str]:
        match = re.fullmatch(r"([^()]+)\(([^()]+)\)", layout)
        if match:
            return match.group(1), match.group(2)
        return layout, ""

    def _stamp_gnome_input_sources(self, settings_file: str) -> None:
        if not self._gnome_input_sources or not os.path.isfile(settings_file):
            return
        modify_settings_file(
            self,
            settings_file,
            {"org/gnome/desktop/input-sources": {"sources": self._gnome_input_sources}},
        )

    def _ensure_gnome_settings_file(self):
        settings_file = settings_file_path("GNOME")
        if os.path.exists(settings_file):
            return
        catalog = self._get_gnome_layout_catalog()
        if not catalog:
            logger.error("Cannot create GNOME settings without layout-switcher catalog")
            return
        default_layout = catalog[0]["id"]
        logger.info(f"Creating GNOME settings from default layout: {default_layout}")
        self.apply_gnome_desktop_layout(default_layout)

    def _sync_gnome_settings_tmp(self):
        settings_file = settings_file_path("GNOME")
        if not os.path.exists(settings_file):
            return
        try:
            with open(settings_file, "r", encoding="utf-8") as f:
                self._write_live_state_file(self.gnome_settings_state_file, f.read())
        except OSError as e:
            logger.error(f"Failed to sync GNOME settings temp file: {e}")
        try:
            with open(self.gnome_app_settings_file, "r", encoding="utf-8") as f:
                self._write_live_state_file(
                    self.gnome_app_settings_state_file,
                    f.read(),
                )
        except OSError as e:
            logger.error(f"Failed to sync GNOME app settings temp file: {e}")

    _profile_cache: dict[str, object] | None = None

    def get_live_profile_data(self) -> dict[str, object]:
        """Read the profile metadata used by the live wizard and installer."""
        if SystemService._profile_cache is not None:
            return SystemService._profile_cache
        try:
            result = subprocess.run(
                ["/usr/lib/biglinux-livecd/resolve-profile", "--path"],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            profile_directory = result.stdout.strip()
            profile_path = os.path.join(profile_directory, "profile.json")
            with open(profile_path, encoding="utf-8") as profile_file:
                profile = json.load(profile_file)
            if not isinstance(profile, dict):
                raise ValueError("profile metadata is not an object")
            profile["directory"] = profile_directory
        # A hand-edited or truncated profile.json raises JSONDecodeError, and a
        # profile that is not an object raises ValueError below: neither was
        # caught, so either one aborted the wizard on startup instead of
        # falling back to the defaults this except clause exists to provide.
        except (
            OSError,
            ValueError,
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
        ):
            profile = {
                "id": "biglinux",
                "display_name": "BigLinux",
                "directory": "/usr/share/biglinux/calamares-profiles/biglinux",
            }
        SystemService._profile_cache = profile
        return profile

    def get_live_profile(self) -> str:
        """Return the selected profile ID."""
        profile_id = self.get_live_profile_data().get("id", "biglinux")
        return profile_id if isinstance(profile_id, str) else "biglinux"

    def get_profile_logo_path(self) -> str | None:
        """Return the wizard logo the selected profile explicitly declares.

        Only an explicit "wizard_logo" counts. Guessing
        branding/<id>/logo.svg made every profile override the wizard assets
        with the Calamares branding logo, which is the same BigLinux mark in
        all profiles, so BigCommunity lost its own header logo.
        """
        profile = self.get_live_profile_data()
        directory = profile.get("directory")
        logo = profile.get("wizard_logo")
        if not isinstance(logo, str) or not logo:
            return None
        if os.path.isabs(logo):
            logo_path = logo
        elif isinstance(directory, str):
            logo_path = os.path.join(directory, logo)
        else:
            return None
        return logo_path if os.path.isfile(logo_path) else None
