from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
CALAMARES = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares"
sys.path.insert(0, str(CALAMARES))

from src.infrastructure import file_operations, subprocesses  # noqa: E402
from src.profile import load_profile  # noqa: E402
from src.services import install_service, package_service, system_service  # noqa: E402


def test_atomic_text_write_preserves_old_file_on_replace_failure(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "settings.conf"
    target.write_text("old\n", encoding="utf-8")

    def fail_replace(_source, _target) -> None:
        raise OSError("simulated full filesystem")

    monkeypatch.setattr(file_operations.os, "replace", fail_replace)
    assert not file_operations.write_text_file("new\n", target)
    assert target.read_text(encoding="utf-8") == "old\n"
    assert list(tmp_path.glob(".settings.conf.*")) == []


def test_unpack_configuration_propagates_write_failure(monkeypatch) -> None:
    fake_service = SimpleNamespace(get_sfs_folder=lambda: "manjaro")
    monkeypatch.setattr(install_service, "write_text_file", lambda *_args: False)
    owner = SimpleNamespace(
        _current_config=SimpleNamespace(sfs_folder=""), system_service=fake_service
    )
    assert not install_service.InstallService._configure_unpack_settings(owner)


def test_ext4_configuration_rejects_read_failure(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "partition-template.conf"
    source.write_text('defaultFileSystemType:  "btrfs"\n', encoding="utf-8")
    output = tmp_path / "partition.conf"
    monkeypatch.setattr(install_service, "PARTITION_CONF_FILE", source)
    monkeypatch.setitem(install_service.CALAMARES_CONFIGS, "partition", output)
    monkeypatch.setattr(install_service, "read_text_file", lambda *_args: None)
    owner = SimpleNamespace(
        _current_config=SimpleNamespace(filesystem_type="ext4"),
        logger=SimpleNamespace(debug=lambda *_args: None, error=lambda *_args: None),
    )
    assert not install_service.InstallService._configure_partition_settings(owner)


def test_unpack_configuration_is_valid_yaml(monkeypatch, tmp_path: Path) -> None:
    output = tmp_path / "unpackfs.conf"
    fake_service = SimpleNamespace(get_sfs_folder=lambda: "manjaro")
    monkeypatch.setitem(install_service.CALAMARES_CONFIGS, "unpackfs", output)
    owner = SimpleNamespace(
        _current_config=SimpleNamespace(sfs_folder=""),
        system_service=fake_service,
        logger=SimpleNamespace(debug=lambda *_args: None, error=lambda *_args: None),
    )
    assert install_service.InstallService._configure_unpack_settings(owner)
    parsed = yaml.safe_load(output.read_text(encoding="utf-8"))
    sources = [entry["source"] for entry in parsed["unpack"]]
    assert sources == [
        "/run/miso/bootmnt/manjaro/x86_64/rootfs.sfs",
        "/run/miso/bootmnt/manjaro/x86_64/desktopfs.sfs",
    ]


def test_system_service_uses_canonical_image_detector(
    monkeypatch, tmp_path: Path
) -> None:
    image_directory = tmp_path / "alpha/x86_64"
    monkeypatch.setattr(system_service, "detect_iso_mount", lambda: image_directory)
    owner = SimpleNamespace(logger=SimpleNamespace(warning=lambda *_args: None))
    assert system_service.SystemService._detect_sfs_folder(owner) == "alpha"


def test_profile_metadata_is_loaded_from_the_materialized_directory(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "profile.json").write_text(
        json.dumps(
            {
                "id": "xivastudio",
                "display_name": "XivaStudio",
                "netinstall": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CALAMARES_PROFILE_DIRECTORY", str(tmp_path))

    assert load_profile() == {
        "id": "xivastudio",
        "display_name": "XivaStudio",
    }


def test_profile_metadata_falls_back_for_invalid_json(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "profile.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv("CALAMARES_PROFILE_DIRECTORY", str(tmp_path))

    assert load_profile() == {
        "id": tmp_path.name,
        "display_name": tmp_path.name,
    }


def test_calamares_branding_uses_current_os_release_substitutions() -> None:
    branding_files = sorted(
        (REPOSITORY / "biglinux-livecd").glob("usr/share/**/branding/*/branding.desc")
    )

    # One per product; there used to be a fourth, an incomplete copy of the
    # biglinux branding under usr/share/calamares that nothing loaded.
    assert len(branding_files) == 3
    expected_product_names = {
        "biglinux": "BigLinux",
        "xivastudio": "XivaStudio",
        "bigcommunity": "BigCommunity",
    }
    for branding_file in branding_files:
        branding = branding_file.read_text(encoding="utf-8")
        assert (
            f"productName: {expected_product_names[branding_file.parent.name]}"
            in branding
        )
        assert 'versionedName: "${PRETTY_NAME}"' in branding
        assert 'shortVersionedName: "' in branding
        assert "@{" not in branding


def test_packages_configuration_yaml_and_invalid_name(
    monkeypatch, tmp_path: Path
) -> None:
    output = tmp_path / "packages.conf"
    monkeypatch.setitem(install_service.CALAMARES_CONFIGS, "packages", output)
    config = SimpleNamespace(packages_to_remove=["old-package"])
    owner = SimpleNamespace(
        _current_config=config,
        logger=SimpleNamespace(debug=lambda *_args: None, error=lambda *_args: None),
    )
    assert install_service.InstallService._configure_package_settings(owner)
    configuration = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert configuration["skip_if_no_internet"] is False
    assert configuration["operations"] == [{"remove": ["old-package"]}]

    # Calamares reads a profile's template until the installer replaces it.
    config.packages_to_remove = []
    assert install_service.InstallService._configure_package_settings(owner)
    generated = yaml.safe_load(output.read_text(encoding="utf-8"))
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    for template in sorted(profiles.glob("*/modules/packages.conf")):
        assert yaml.safe_load(template.read_text(encoding="utf-8")) == generated, (
            template
        )

    config.packages_to_remove = ['bad"\nname']
    assert not install_service.InstallService._configure_package_settings(owner)
    config.packages_to_remove = ["--cascade"]
    assert not install_service.InstallService._configure_package_settings(owner)


def test_offline_installation_removes_unchecked_programs(
    monkeypatch, tmp_path: Path
) -> None:
    """Guards: regression: Calamares skipped the removals without internet."""
    module_file = Path("/usr/lib/calamares/modules/packages/main.py")
    if not module_file.is_file():
        pytest.skip("calamares is not installed")
    output = tmp_path / "packages.conf"
    monkeypatch.setitem(install_service.CALAMARES_CONFIGS, "packages", output)
    owner = SimpleNamespace(
        _current_config=SimpleNamespace(packages_to_remove=["kmines", "kpat"]),
        logger=SimpleNamespace(error=lambda *_args: None),
    )
    assert install_service.InstallService._configure_package_settings(owner)

    commands: list[list[str]] = []
    storage = {"hasInternet": False, "locale": "pt-br"}
    utils = SimpleNamespace(
        check_target_env_call=None,
        target_env_call=None,
        target_env_process_output=lambda command, *_args: commands.append(command),
        gettext_path=lambda: None,
        gettext_languages=list,
        debug=lambda *_args: None,
        warning=lambda *_args: None,
    )
    libcalamares = SimpleNamespace(
        globalstorage=SimpleNamespace(value=storage.get, contains=storage.__contains__),
        job=SimpleNamespace(
            configuration=yaml.safe_load(output.read_text(encoding="utf-8")),
            setprogress=lambda _fraction: None,
        ),
        utils=utils,
    )
    monkeypatch.setitem(sys.modules, "libcalamares", libcalamares)
    monkeypatch.setitem(sys.modules, "libcalamares.utils", utils)
    specification = importlib.util.spec_from_file_location("packages", module_file)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)

    assert module.run() is None
    assert [command[:2] for command in commands] == [["pacman", "-Rs"]]
    assert commands[0][-2:] == ["kmines", "kpat"]


def test_pacman_required_by_parses_wrapped_values(monkeypatch) -> None:
    output = (
        "Name            : libreoffice-fresh\n"
        "Required By     : libreoffice-fresh-pt-br\n"
        "                  kde-servicemenus-officeconverter\n"
        "Optional For    : None\n"
        "\n"
        "Name            : mintstick\n"
        "Required By     : None\n"
    )
    monkeypatch.setattr(subprocesses.shutil, "which", lambda _name: "/usr/bin/pacman")
    monkeypatch.setattr(subprocesses, "get_command_output", lambda *_a, **_k: output)
    assert subprocesses.pacman_required_by(["libreoffice-fresh", "mintstick"]) == {
        "libreoffice-fresh": [
            "libreoffice-fresh-pt-br",
            "kde-servicemenus-officeconverter",
        ],
        "mintstick": [],
    }


def test_minimal_removal_includes_installed_dependents(monkeypatch) -> None:
    # pacman -Rs aborts the whole installation when a package that stays
    # installed still requires one being removed.
    graph = {
        "libreoffice-fresh": ["libreoffice-fresh-pt-br", "not-installed"],
        "libreoffice-fresh-pt-br": ["pt-br-addon"],
        "steam": [],
    }
    monkeypatch.setattr(
        package_service,
        "pacman_required_by",
        lambda names: {name: graph.get(name, []) for name in names},
    )
    service = package_service.PackageService()
    service._installed_packages = {
        "libreoffice-fresh",
        "libreoffice-fresh-pt-br",
        "pt-br-addon",
        "steam",
    }
    assert service.with_dependents(["libreoffice-fresh", "steam", "missing"]) == [
        "libreoffice-fresh",
        "steam",
        "libreoffice-fresh-pt-br",
        "pt-br-addon",
    ]


def test_install_only_journey_generates_packages_configuration(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(
        install_service.TEMP_FILES, "wait_install", tmp_path / "wait_install"
    )
    monkeypatch.setitem(
        install_service.TEMP_FILES, "start_calamares", tmp_path / "start_calamares"
    )
    monkeypatch.setitem(
        install_service.TEMP_FILES, "live_packages", tmp_path / "live-packages"
    )
    service = install_service.InstallService(SimpleNamespace())
    called: list[str] = []
    monkeypatch.setattr(service, "_configure_partition_settings", lambda: True)
    monkeypatch.setattr(service, "_configure_unpack_settings", lambda: True)
    monkeypatch.setattr(
        service,
        "_configure_package_settings",
        lambda: called.append("packages") is None,
    )
    config = install_service.InstallationConfig()

    assert service.configure_installation(config)
    assert called == ["packages"]
    assert install_service.TEMP_FILES["start_calamares"].is_file()
    # The first page never offered the programs added in the live session.
    assert not install_service.TEMP_FILES["live_packages"].exists()

    service.keep_live_packages = True
    assert service.configure_installation(config)
    assert install_service.TEMP_FILES["live_packages"].is_file()

    service.cleanup()
    assert install_service.TEMP_FILES["start_calamares"].is_file()
    assert not install_service.TEMP_FILES["wait_install"].exists()


def test_profiles_mount_target_virtual_filesystems() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    mount_files = sorted(profiles.glob("*/modules/mount.conf"))
    assert {path.parents[1].name for path in mount_files} == {
        "bigcommunity",
        "biglinux",
        "xivastudio",
    }

    for mount_file in mount_files:
        config = yaml.safe_load(mount_file.read_text(encoding="utf-8"))
        extra_mounts = {entry["mountPoint"]: entry for entry in config["extraMounts"]}
        assert extra_mounts["/proc"] == {
            "device": "proc",
            "fs": "proc",
            "mountPoint": "/proc",
        }
        assert "/sys" in extra_mounts
        assert "/dev" in extra_mounts
        assert "/run" in extra_mounts
        assert "/run/udev" in extra_mounts
        assert extra_mounts["/sys/firmware/efi/efivars"]["efi"] is True
        assert "mountOptions" in config
        assert "mount" not in config


def test_profiles_hide_navigation_during_installation() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    settings_files = sorted(profiles.glob("*/settings*.conf"))
    assert settings_files

    for settings_file in settings_files:
        settings = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
        assert settings["hide-back-and-next-during-exec"] is True


def test_biglinux_pong_starts_only_when_slideshow_is_activated() -> None:
    pong = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles/biglinux"
        / "branding/biglinux/pong.qml"
    ).read_text(encoding="utf-8")

    assert "property bool slideshowActive: false" in pong
    assert "Component.onCompleted: gameArea.pause()" in pong
    assert "function onActivate()" in pong
    assert "gameArea.resetGame()" in pong
    assert "leftScore = 0" in pong
    assert "rightScore = 0" in pong


def test_pulse_rests_and_scores_like_android(tmp_path: Path) -> None:
    """Guards: regression: the unattended start screen drawing without end.

    The run follows the rules of the Android game: a hit is worth one point,
    whatever its bonus, and the bonuses are paid in orbs.
    """
    qml = shutil.which("qml6")
    if qml is None:
        pytest.skip("qml6 is not installed")

    game = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles/bigcommunity"
        / "branding/bigcommunity/BigPulse.qml"
    )
    # Calamares invokes these through the meta-object asking for a QVariant,
    # which Qt refuses for a function with a declared return type.
    source = game.read_text(encoding="utf-8")
    for hook in ("onActivate", "onLeave"):
        assert f"function {hook}() {{" in source

    probe = tmp_path / "probe.qml"
    probe.write_text(
        f"""
import QtQuick
Loader {{
    source: {json.dumps(game.as_uri())}
    onLoaded: {{
        const seen = {{ moving: item.needsFrames }};
        item.processFrame(item.menuMotionSec);
        seen.resting = !item.needsFrames;
        item.tap();
        item.onLeave();
        seen.left = !item.needsFrames;
        item.onActivate();
        for (let i = 0; i < 8; ++i) {{
            item.pointerS = item.targets[item.targetIndex];
            item.tap();
        }}
        seen.score = item.score;
        seen.shape = item.shapeIndex;
        seen.multiplier = item.multiplier;
        seen.paid = item.runOrbs > item.score;
        item.pointerS = item.targets[0] + item.perimeter / 2;
        item.tap();
        seen.over = item.gameOver;
        seen.best = item.best;
        console.log("seen", JSON.stringify(seen));
        Qt.exit(0);
    }}
}}
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [qml, str(probe)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "XDG_CONFIG_HOME": str(tmp_path),
            "QT_QPA_PLATFORM": "offscreen",
            "QT_FORCE_STDERR_LOGGING": "1",
        },
    )
    seen = re.search(r"seen (\{.*\})", result.stderr)
    assert seen, result.stderr
    assert json.loads(seen[1]) == {
        "moving": True,
        "resting": True,
        "left": True,
        "score": 8,
        "shape": 1,
        "multiplier": 9,
        "paid": True,
        "over": True,
        "best": 8,
    }


def test_biglinux_install_navigation_layout() -> None:
    navigation = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles/biglinux"
        / "branding/biglinux/calamares-navigation.qml"
    ).read_text(encoding="utf-8")

    assert "readonly property bool finalStep:" in navigation
    assert "ViewManager.currentStepIndex === steps.count - 1" in navigation
    # ListView.count only reports the model rows when a delegate exists.
    assert "delegate: Item {}" in navigation
    # Quit sits on the right whenever it is the only action: last step, and
    # while the installation hides back and next.
    assert "visible: root.actionsOnRight" in navigation
    assert navigation.index("visible: root.actionsOnRight") < navigation.index(
        "text: root.cleanLabel(ViewManager.quitLabel)"
    )
    assert (
        navigation.count("visible: ViewManager.backAndNextVisible && !root.finalStep")
        == 2
    )


def test_biglinux_installation_visual_adjustments() -> None:
    branding = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles/biglinux"
        / "branding/biglinux"
    )
    sidebar = (branding / "calamares-sidebar.qml").read_text(encoding="utf-8")
    users = (branding / "usersq.qml").read_text(encoding="utf-8")
    pong = (branding / "pong.qml").read_text(encoding="utf-8")
    stylesheet = (branding / "stylesheet.qss").read_text(encoding="utf-8")

    # The logo only joins the sidebar after the welcome page hands over, and
    # it animates in instead of appearing abruptly.
    assert "property real logoReveal" in sidebar
    assert "Behavior on logoReveal" in sidebar
    assert "RotationAnimator" not in sidebar
    assert "rings/" not in sidebar
    # The sidebar keeps the window color so the title bar never contrasts with
    # it; the steps live on a dark floating panel instead.
    assert "color: palette.window" in sidebar
    assert 'readonly property color panelBackground: "#16273C"' in sidebar
    assert "rings/" not in users
    assert 'text: "BigLinux"' not in pong
    assert "Installing BigLinux" not in pong
    assert "Player %1" not in pong
    assert 'text: "%1 — %2"' in pong

    assert "#mainApp QProgressBar" in stylesheet
    assert "#mainApp QProgressBar::chunk" in stylesheet
    # The progress chunk carries the brand blue instead of the Qt palette.
    assert "background-color: #1976C9" in stylesheet


def test_every_branding_qml_file_parses() -> None:
    """Calamares loads these at runtime, so a syntax error reaches an ISO.

    qmllint exits non-zero only when a file cannot be parsed; the style
    warnings it also prints do not fail this.
    """
    # Calamares runs on Qt 6; a Qt 5 qmllint first on PATH rejects its syntax.
    qmllint = shutil.which("qmllint", path="/usr/lib/qt6/bin") or shutil.which(
        "qmllint"
    )
    if qmllint is None:
        pytest.skip("qmllint is not installed")

    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    sources = sorted(profiles.glob("*/branding/*/**/*.qml"))
    assert sources

    for source in sources:
        result = subprocess.run(
            [qmllint, str(source)], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, f"{source}\n{result.stdout}{result.stderr}"


def test_every_branding_input_has_an_accessible_name() -> None:
    """A screen reader announces a field by its accessible name.

    Qt does not use the Label next to a field, nor its placeholder, as that
    name, so every input declares one: without it Orca reads "edit text".
    """
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    unnamed = []
    for source in sorted(profiles.glob("*/branding/*/**/*.qml")):
        text = source.read_text(encoding="utf-8")
        for match in re.finditer(r"\b(TextField|TextArea|ComboBox|SpinBox)\s*\{", text):
            depth, end = 0, match.end() - 1
            for end in range(match.end() - 1, len(text)):
                depth += {"{": 1, "}": -1}.get(text[end], 0)
                if depth == 0:
                    break
            if "Accessible.name" not in text[match.end() : end]:
                line = text.count("\n", 0, match.start()) + 1
                unnamed.append(
                    f"{source.relative_to(profiles)}:{line} {match.group(1)}"
                )
    assert unnamed == []


def test_every_branding_asset_referenced_by_qml_or_desc_exists() -> None:
    """A missing artwork file is invisible until the installer draws that page.

    This is what shipped a branding copy whose users page could not load at
    all: it referenced a components directory and three drawings that were
    never copied along with it.
    """
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    branding_directories = sorted(profiles.glob("*/branding/*"))
    assert branding_directories

    missing = []
    for branding in branding_directories:
        sources = sorted(branding.rglob("*.qml"))
        assert sources, branding
        for source in sources:
            text = source.read_text(encoding="utf-8")
            # QML imports a directory of components; the rest are file paths.
            for directory in re.findall(r'import\s+"([a-zA-Z0-9_/-]+)"', text):
                if not (source.parent / directory).is_dir():
                    missing.append(f"{source}: import {directory}")
            for reference in re.findall(
                r'"([a-z][a-z0-9_-]*/[^"]+\.(?:svg|png))"', text
            ):
                if not (branding / reference).is_file():
                    missing.append(f"{source}: {reference}")

        descriptor = branding / "branding.desc"
        for reference in re.findall(
            r'^\s*product(?:Logo|Icon|Welcome|Wallpaper):\s*"?([^"\n]+)"?',
            descriptor.read_text(encoding="utf-8"),
            re.MULTILINE,
        ):
            reference = reference.strip()
            # An absolute path belongs to another package, not to this branding.
            if reference.startswith("/"):
                continue
            if not (branding / reference).is_file():
                missing.append(f"{descriptor}: {reference}")

    assert not missing, "branding references files that are not shipped: " + ", ".join(
        missing
    )


def test_all_calamares_profile_configuration_is_valid_yaml() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    configuration_files = sorted(profiles.glob("*/modules/*.conf"))
    configuration_files.extend(sorted(profiles.glob("*/settings*.conf")))
    assert configuration_files

    for configuration_file in configuration_files:
        parsed = yaml.safe_load(configuration_file.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), configuration_file


def test_profiles_ship_complete_mhwd_configuration() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"

    for configuration_file in sorted(profiles.glob("*/modules/mhwdcfg.conf")):
        configuration = yaml.safe_load(configuration_file.read_text(encoding="utf-8"))
        assert configuration == {
            "identifier": {"net": [200, 280], "video": [300]},
            "bus": ["pci", "usb"],
            "driver": "free",
            "local": True,
            "repo": "/opt/pacman-mhwd.conf",
        }


def test_launcher_preserves_mhwd_configuration_and_skips_free_driver_job() -> None:
    launcher = (REPOSITORY / "biglinux-livecd/usr/bin/calamares-biglinux").read_text(
        encoding="utf-8"
    )

    assert "printf '%s\\n' '---' \"driver: $driver\"" not in launcher
    assert 'sed -i "s/^driver:.*/driver: $driver/"' in launcher
    assert "[[ $driver == free ]]" in launcher
    assert "- mhwdcfg[[:space:]]*$" in launcher


@pytest.mark.parametrize("profile_name", ["bigcommunity", "biglinux"])
def test_profile_installs_drivers_with_big_driver_manager_cli(profile_name) -> None:
    profile = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
        / profile_name
    )
    settings = yaml.safe_load((profile / "settings.conf").read_text(encoding="utf-8"))
    steps = [
        step for phase in settings["sequence"] for s in phase.values() for step in s
    ]

    assert "mhwdcfg" not in steps
    assert not (profile / "modules/mhwdcfg.conf").exists()
    assert "shellprocess@drivers" in steps
    # After the kernel and its initramfs exist, before the services are enabled
    assert steps.index("initcpio") < steps.index("shellprocess@drivers")
    assert steps.index("shellprocess@drivers") < steps.index("services")

    drivers = yaml.safe_load(
        (profile / "modules/shellprocess_drivers.conf").read_text(encoding="utf-8")
    )
    assert drivers["dontChroot"] is True
    [entry] = drivers["script"]
    assert entry["command"].startswith("-big-driver-manager-cli gpu install ")
    assert "--from-cmdline" in entry["command"]
    assert "--root ${ROOT}" in entry["command"]
    assert "--pmconfig /opt/mhwd/pacman-mhwd.conf" in entry["command"]
    assert entry["timeout"] >= 600


@pytest.mark.parametrize("profile_name", ["bigcommunity", "biglinux", "xivastudio"])
def test_whiteouts_removed_after_unpack(profile_name) -> None:
    profile = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
        / profile_name
    )
    settings = yaml.safe_load((profile / "settings.conf").read_text(encoding="utf-8"))
    steps = [
        step for phase in settings["sequence"] for s in phase.values() for step in s
    ]
    instances = {instance["id"]: instance for instance in settings["instances"]}

    assert steps.index("shellprocess@whiteouts") == steps.index("unpackfs") + 1
    assert instances["whiteouts"]["config"] == "shellprocess_whiteouts.conf"

    whiteouts = yaml.safe_load(
        (profile / "modules/shellprocess_whiteouts.conf").read_text(encoding="utf-8")
    )
    assert whiteouts["dontChroot"] is True
    assert whiteouts["script"] == [
        {
            "command": "-/usr/lib/biglinux-livecd/remove-whiteouts ${ROOT}",
            "timeout": 600,
        }
    ]


def test_whiteouts_remove_files_and_directories(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "usr/share/avatars/photos").mkdir(parents=True)
    (root / "usr/share/avatars/photos/sky.png").write_text("", encoding="utf-8")
    (root / "usr/share/applications").mkdir(parents=True)
    (root / "usr/share/applications/old.desktop").write_text("", encoding="utf-8")
    (root / "usr/share/applications/kept.desktop").write_text("", encoding="utf-8")
    fake = tmp_path / "bin/find"
    fake.parent.mkdir()
    # Creating a 0:0 device needs root, so find reports what stat would print.
    fake.write_text(
        "#!/bin/bash\nprintf '%s\\0' '0:0 ./usr/share/avatars/photos'"
        " '0:0 ./usr/share/applications/old.desktop'"
        " '1:3 ./usr/share/applications/kept.desktop'\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    subprocess.run(
        [
            str(
                REPOSITORY / "biglinux-livecd/usr/lib/biglinux-livecd/remove-whiteouts"
            ),
            str(root),
        ],
        env={"PATH": f"{fake.parent}:/usr/bin", "image": str(tmp_path)},
        check=True,
    )

    assert not (root / "usr/share/avatars/photos").exists()
    assert not (root / "usr/share/applications/old.desktop").exists()
    assert (root / "usr/share/applications/kept.desktop").exists()


def test_shellprocess_commands_use_only_calamares_variables() -> None:
    """Guards: regression: Calamares reads every $word and ${word} as its own
    variable, even inside single quotes, and fails the step on an unknown one."""
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    for conf in profiles.glob("*/modules/shellprocess_*.conf"):
        for entry in yaml.safe_load(conf.read_text(encoding="utf-8"))["script"]:
            command = entry["command"] if isinstance(entry, dict) else entry
            names = re.findall(r"\$(?:\{([^}]*)\}|(\w+))", command.replace("$$", ""))
            assert {braced or bare for braced, bare in names} <= {"ROOT", "USER"}, conf


def test_xivastudio_still_installs_drivers_with_mhwd() -> None:
    profile = (
        REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles/xivastudio"
    )
    settings = yaml.safe_load((profile / "settings.conf").read_text(encoding="utf-8"))
    steps = [
        step for phase in settings["sequence"] for s in phase.values() for step in s
    ]
    assert "mhwdcfg" in steps
    assert (profile / "modules/mhwdcfg.conf").is_file()


def test_launcher_accepts_profiles_without_mhwdcfg() -> None:
    launcher = (REPOSITORY / "biglinux-livecd/usr/bin/calamares-biglinux").read_text(
        encoding="utf-8"
    )

    assert "[[ -e $temporary_directory/modules/mhwdcfg.conf ]] &&" in launcher


@pytest.mark.parametrize(
    ("connectivity", "answered", "found"),
    [
        ("full", True, True),
        ("none", True, False),
        ("limited", True, False),
        ("portal", True, False),
        ("unknown", False, False),
        (None, False, False),
    ],
)
def test_internet_check_reads_networkmanager_answer(
    tmp_path: Path, connectivity: str | None, answered: bool, found: bool
) -> None:
    """Guards: regression: the first page waited a minute on a network that drops traffic."""
    launcher = (REPOSITORY / "biglinux-livecd/usr/bin/calamares-biglinux").read_text(
        encoding="utf-8"
    )
    block = re.search(
        r"^\tinternet_answer=.*?^\tesac$", launcher, re.DOTALL | re.MULTILINE
    )
    assert block is not None
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    welcome_files = sorted(profiles.glob("*/modules/welcome*.conf"))
    assert len(welcome_files) == 3

    # Only the tools the block runs and the fake nmcli: the host's own nmcli
    # must not answer.
    commands = tmp_path / "bin"
    commands.mkdir()
    for tool in ("rm", "sed"):
        path = shutil.which(tool)
        assert path is not None
        (commands / tool).symlink_to(path)
    if connectivity is not None:
        nmcli = commands / "nmcli"
        nmcli.write_text(f"#!/bin/sh\necho {connectivity}\n", encoding="utf-8")
        nmcli.chmod(0o755)
    state_directory = tmp_path / "state"
    state_directory.mkdir()
    internet_answer = state_directory / "internet"
    for welcome_file in welcome_files:
        configuration_directory = tmp_path / welcome_file.parents[1].name
        (configuration_directory / "modules").mkdir(parents=True)
        copy = configuration_directory / "modules" / welcome_file.name
        shutil.copyfile(welcome_file, copy)
        # An answer left by an earlier launch must not outlive this one.
        internet_answer.write_text("full\n", encoding="utf-8")
        subprocess.run(
            ["/usr/bin/bash", "-c", block.group(0)],
            env={
                "PATH": str(commands),
                "calamares_config_directory": str(configuration_directory),
                "calamares_state_directory": str(state_directory),
            },
            check=True,
        )

        configuration = yaml.safe_load(copy.read_text(encoding="utf-8"))
        expected = yaml.safe_load(welcome_file.read_text(encoding="utf-8"))
        if answered:
            expected["requirements"]["internetCheckUrl"] = f"file://{internet_answer}"
        assert configuration == expected, welcome_file
        assert internet_answer.exists() == found, welcome_file


def test_profiles_use_supported_password_requirement() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    configuration_files = sorted(profiles.glob("*/modules/users.conf"))
    configuration_files.append(profiles / "biglinux/modules/usersq.conf")

    for configuration_file in configuration_files:
        configuration = yaml.safe_load(configuration_file.read_text(encoding="utf-8"))
        assert configuration["passwordRequirements"] == {"minLength": 1}


def test_new_accounts_stay_out_of_input_group() -> None:
    """Guards: security: the input group reads every keyboard, the login screen's included."""
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"

    for module in ("users.conf", "usersq.conf"):
        configuration_file = profiles / "biglinux/modules" / module
        configuration = yaml.safe_load(configuration_file.read_text(encoding="utf-8"))
        # An entry is a group name or a mapping with its name.
        groups = {
            entry["name"] if isinstance(entry, dict) else entry
            for entry in configuration["defaultGroups"]
        }
        assert "input" not in groups, configuration_file


def test_profiles_make_luks_generation_explicit() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"

    for configuration_file in sorted(profiles.glob("*/modules/partition.conf")):
        configuration = yaml.safe_load(configuration_file.read_text(encoding="utf-8"))
        assert configuration["luksGeneration"] == "luks2"
        assert "defaultPartitionTableType" not in configuration


def test_custom_jobs_have_mapping_configuration_files() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"

    for profile in ("bigcommunity", "biglinux", "xivastudio"):
        for module in ("grubcfg-fix", "btrfs-fix", "filesystem-names"):
            configuration_file = profiles / profile / "modules" / f"{module}.conf"
            assert yaml.safe_load(configuration_file.read_text(encoding="utf-8")) == {}


def test_biglinux_qml_modules_use_branding_search_mode() -> None:
    modules = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles/biglinux/modules"
    )

    for module in ("finishedq", "summaryq", "usersq", "welcomeq"):
        configuration = yaml.safe_load(
            (modules / f"{module}.conf").read_text(encoding="utf-8")
        )
        assert configuration["qmlSearch"] == "branding"


def test_biglinux_finished_page_animates_on_entrance() -> None:
    branding = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles/biglinux"
        / "branding/biglinux"
    )
    finished = (branding / "finishedq.qml").read_text(encoding="utf-8")
    descriptor = (branding / "branding.desc").read_text(encoding="utf-8")

    # The installation work is over here, so the page may animate; what it
    # must not do is spin images the way the old artwork did.
    assert "RotationAnimator" not in finished
    assert "rings/" not in finished
    assert 'property: "reveal"' in finished
    assert "Easing.OutBack" in finished
    assert 'productLogo: "logo.svg"' in descriptor
    assert 'text: root.tr("Restart system")' in finished
    # The primary action paints its own background so the accent survives
    # whichever Qt Quick Controls style the live session provides.
    assert "root.palette.highlight" in finished
    # config.failed is the module's own notifying property; a binding on
    # Global.value() would never re-evaluate after the install finished.
    assert "readonly property bool installationSucceeded: !config.failed" in finished
    assert 'root.tr("Installation interrupted")' in finished


def test_biglinux_unmounts_before_showing_the_finished_page() -> None:
    profile = (
        REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles/biglinux"
    )

    settings = yaml.safe_load((profile / "settings.conf").read_text(encoding="utf-8"))
    execution = next(phase["exec"] for phase in settings["sequence"] if "exec" in phase)
    assert execution[-1] == "umount"

    navigation = (profile / "branding/biglinux/calamares-navigation.qml").read_text(
        encoding="utf-8"
    )
    # Global is only bound in module QML, so navigation cannot read it.
    assert "Global" not in navigation


def test_biglinux_tunes_luks_for_the_bootloader() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    for profile in (profiles / p for p in ("biglinux", "bigcommunity", "xivastudio")):
        check_luks_tuning(profile)


def test_every_module_instance_in_a_sequence_is_declared() -> None:
    # A "module@instance" step whose instance is not declared does not fail the
    # install: Calamares falls back to the module's stock configuration, and for
    # shellprocess that is the upstream example, which runs a command that does
    # not exist and aborts the install at the very end.
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    for settings_file in sorted(profiles.glob("*/settings*.conf")):
        settings = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
        declared = {
            instance["id"]: instance for instance in settings.get("instances", [])
        }
        for phase in settings["sequence"]:
            for steps in phase.values():
                for step in steps:
                    if "@" not in step:
                        continue
                    module, _, instance = step.partition("@")
                    assert instance in declared, (
                        f"{settings_file}: {step} has no instance"
                    )
                    assert declared[instance]["module"] == module
                    config = (
                        settings_file.parent / "modules" / declared[instance]["config"]
                    )
                    assert config.is_file(), (
                        f"{settings_file}: {config.name} is missing"
                    )


def test_every_profile_falls_back_to_the_live_timezone(tmp_path: Path) -> None:
    """Without a network, geoip cannot answer and Calamares uses region/zone.

    The setup wizard has already set the live session's timezone from the
    language the user picked, so the launcher copies that into the profile it
    materialises. Two profiles used to ship no locale.conf at all, which left
    them on the Calamares default of America/New_York.
    """
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    for profile in sorted(profiles.glob("*/")):
        configuration = profile / "modules/locale.conf"
        assert configuration.is_file(), f"{profile.name} ships no locale.conf"
        parsed = yaml.safe_load(configuration.read_text(encoding="utf-8"))
        assert parsed["region"] and parsed["zone"]

    # The launcher rewrites both keys; run its substitution over a real file.
    script = (REPOSITORY / "biglinux-livecd/usr/bin/calamares-biglinux").read_text(
        encoding="utf-8"
    )
    assert "live_timezone=$(readlink -f /etc/localtime" in script

    work = tmp_path / "locale.conf"
    for timezone, region, zone in (
        ("America/Sao_Paulo", "America", "Sao_Paulo"),
        ("Europe/Minsk", "Europe", "Minsk"),
        # Three-part names have to keep everything after the region.
        ("America/Argentina/Buenos_Aires", "America", "Argentina/Buenos_Aires"),
    ):
        work.write_text(
            (profiles / "biglinux/modules/locale.conf").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        subprocess.run(
            [
                "sed",
                "-i",
                "-e",
                f's|^region:.*|region: "{timezone.split("/", 1)[0]}"|',
                "-e",
                f's|^zone:.*|zone: "{timezone.split("/", 1)[1]}"|',
                str(work),
            ],
            check=True,
        )
        parsed = yaml.safe_load(work.read_text(encoding="utf-8"))
        assert (parsed["region"], parsed["zone"]) == (region, zone)
        # geoip still decides when it can reach the network.
        assert parsed["geoip"]["url"]


def test_every_module_named_in_a_sequence_exists() -> None:
    """A step naming a module that is not installed is skipped, not reported.

    The instance test above only covers "module@instance" steps, so a typo in
    a plain step name - postcfg written postcgf - would ship silently and the
    installed system would simply be missing whatever that step does.
    """
    packaged = {
        path.parent.name
        for path in (REPOSITORY / "biglinux-livecd/usr/lib/calamares/modules").glob(
            "*/module.desc"
        )
    }
    # The rest come from the calamares package itself.
    stock = {
        path.parent.name
        for path in Path("/usr/lib/calamares/modules").glob("*/module.desc")
    }
    if not stock:
        pytest.skip("calamares is not installed")
    available = packaged | stock

    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    for settings_file in sorted(profiles.glob("*/settings*.conf")):
        settings = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
        for phase in settings["sequence"]:
            for steps in phase.values():
                for step in steps:
                    module = step.partition("@")[0]
                    assert module in available, f"{settings_file}: no module {module}"


def test_profiles_share_one_branding_catalog() -> None:
    """Guards: regression: a translation added to one profile only.

    The installer refuses links inside a profile, so BigCommunity carries a
    copy of the BigLinux catalog instead of pointing at it.
    """
    branding = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    shared = (branding / "biglinux/branding/biglinux/i18n.js").read_bytes()
    copy = (branding / "bigcommunity/branding/bigcommunity/i18n.js").read_bytes()
    assert copy == shared


def test_branding_catalog_covers_every_string_and_language() -> None:
    """The installer's own screens are translated here, not through gettext.

    Calamares reads this catalog from the branding QML, so a string missing
    from a language shows up in English on that screen and nothing else
    notices. The file is evaluated rather than pattern-matched, because that
    is what the QML engine does with it.
    """
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node is not installed")

    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    branding = profiles / "biglinux/branding/biglinux"
    used = sorted(
        {
            match
            for source in profiles.glob("*/branding/**/*.qml")
            for match in re.findall(
                r'tr\("((?:[^"\\]|\\.)+)"\)', source.read_text(encoding="utf-8")
            )
        }
    )
    # One fewer since the review page dropped the description under its
    # title; the floor only guards against the regex matching nothing.
    assert len(used) >= 43

    # English is the source text; every other catalog the package ships needs
    # an entry for each of these.
    languages = sorted(
        path.stem
        for path in (REPOSITORY / "biglinux-livecd/locale").glob("*.po")
        if path.stem != "en"
    )

    # eval is deliberate and the input is not untrusted: it is this repository's
    # own i18n.js, and evaluating it is exactly what the QML engine does at
    # runtime. Parsing it as text instead would test the file's formatting
    # rather than the lookups the installer actually performs.
    program = f"""
const fs = require("fs");
const module_ = {{}};
eval(fs.readFileSync({json.dumps(str(branding / "i18n.js"))}, "utf8")
    .replace(".pragma library", "") + "; module_.b = byLanguage; module_.t = translate;");
const used = {json.dumps(used)};
const languages = {json.dumps(languages)};
const missing = [];
for (const language of languages) {{
    // Resolved as translate() does: the regional catalog, else the language's.
    const name = language.toLowerCase();
    const catalog = module_.b[name] !== undefined ? module_.b[name] : module_.b[name.split("_")[0]];
    if (catalog === undefined) {{ missing.push(language + ": absent"); continue; }}
    for (const source of used) {{
        const target = module_.t(source, language + "|marker");
        if (catalog[source] === undefined) missing.push(language + ": " + source);
        // A placeholder dropped in translation shows a literal %1 to the user.
        else if ((source.match(/%1/g) || []).length !== (target.match(/%1/g) || []).length)
            missing.push(language + ": placeholder in " + source);
    }}
}}
// An unknown locale has to fall back to the source text, not to undefined.
if (module_.t("Review", "xx_YY|marker") !== "Review") missing.push("fallback broken");
// Without its own catalog, zh_TW falls back to zh, which is Simplified.
if (module_.t("Password", "zh_TW|marker") !== "密碼") missing.push("zh_TW: Simplified");
// The live session offers Norwegian as nb_NO and nn_NO; the catalog is "no".
for (const name of ["nb_NO", "nn_NO"])
    if (module_.t("Password", name + "|marker") !== "Passord") missing.push(name + ": English");
console.log(JSON.stringify(missing));
"""
    result = subprocess.run(
        [node, "-e", program], capture_output=True, text=True, check=True
    )
    missing = json.loads(result.stdout)
    assert not missing, missing[:10]


def test_navigation_hint_points_at_the_partition_step() -> None:
    # The bar shows the accent warning on the partitioning page, and identifies
    # that page by position: the ViewManager exposes the current index but no
    # module name. So the index in the QML has to match the show sequence.
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    navigation = (
        profiles / "biglinux/branding/biglinux/calamares-navigation.qml"
    ).read_text(encoding="utf-8")
    declared = int(re.search(r"partitionStepIndex: (\d+)", navigation).group(1))
    for settings_file in sorted(profiles.glob("*/settings*.conf")):
        settings = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
        shown = next(phase["show"] for phase in settings["sequence"] if "show" in phase)
        assert shown.index("partition") == declared, settings_file


def test_partition_template_selects_luks2() -> None:
    # The wizard writes this template over the profile's partition.conf, so the
    # LUKS generation has to be set here too.
    template = yaml.safe_load(
        (CALAMARES / "data/partition.conf").read_text(encoding="utf-8")
    )
    assert template["luksGeneration"] == "luks2"


NOT_BTRFS = (
    "Erase disk and Replace partition would not format the system as Btrfs, "
    "which BigLinux snapshots and its subvolume layout need"
)


def test_installer_defaults_to_btrfs() -> None:
    """Guards: regression: Btrfs is the filesystem every installation starts from."""
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
    configurations = [CALAMARES / "data/partition.conf"]
    configurations += sorted(profiles.glob("*/modules/partition.conf"))

    for configuration_file in configurations:
        configuration = yaml.safe_load(configuration_file.read_text(encoding="utf-8"))
        assert configuration["defaultFileSystemType"] == "btrfs", (
            f"{NOT_BTRFS}: {configuration_file}"
        )
        assert "availableFileSystemTypes" not in configuration, configuration_file
    assert install_service.InstallationConfig().filesystem_type == "btrfs", NOT_BTRFS


def write_kpmcore_catalog(
    locale_directory: Path, language: str, translations: dict[str, str]
) -> None:
    if not shutil.which("msgfmt"):
        pytest.skip("gettext is not installed")
    catalog = locale_directory / language / "LC_MESSAGES"
    catalog.mkdir(parents=True)
    source = catalog / "kpmcore.po"
    entries = [
        'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n',
        *(
            f'msgctxt "@item filesystem name"\nmsgid "{name}"\nmsgstr "{shown}"\n'
            for name, shown in translations.items()
        ),
    ]
    source.write_text("\n".join(entries), encoding="utf-8")
    subprocess.run(
        ["msgfmt", "-o", str(catalog / "kpmcore.mo"), str(source)], check=True
    )


# Expected spellings come from Calamares 3.4.2 canonicalFilesystemName() run
# against kpmcore 26.12: "btrfs" resolves to an unknown type there, so the
# partition module falls back to ext4, while kpmcore's display name, "Btrfs"
# or its translation ("бтрфс" in kpmcore's Serbian catalog), resolves to Btrfs.
@pytest.mark.parametrize(
    ("partition_module", "kpmcore", "language", "expected"),
    [
        (b"FileSystem::typeForName", b"FileSystem::nameForType", "sr", "btrfs"),
        (b"FileSystem::typeForName", b"untranslatedNameForType", "pt_BR", "Btrfs"),
        (b"FileSystem::typeForName", b"untranslatedNameForType", "sr", "бтрфс"),
        (b"typeForUntranslatedName", b"untranslatedNameForType", "sr", "btrfs"),
    ],
)
def test_installer_spells_btrfs_for_calamares(
    monkeypatch,
    tmp_path: Path,
    partition_module: bytes,
    kpmcore: bytes,
    language: str,
    expected: str,
) -> None:
    """Guards: regression: kpmcore 26.12 made Calamares 3.4.2 install ext4."""
    module_file = tmp_path / "libcalamares_viewmodule_partition.so"
    module_file.write_bytes(b"\x7fELF" + partition_module)
    kpmcore_file = tmp_path / "libkpmcore.so"
    kpmcore_file.write_bytes(b"\x7fELF" + kpmcore)
    write_kpmcore_catalog(tmp_path / "locale", "sr", {"Btrfs": "бтрфс"})
    output = tmp_path / "partition.conf"
    monkeypatch.setattr(install_service, "CALAMARES_PARTITION_MODULE", module_file)
    monkeypatch.setattr(install_service, "KPMCORE_LIBRARY", kpmcore_file)
    monkeypatch.setattr(install_service, "LOCALE_DIRECTORY", tmp_path / "locale")
    monkeypatch.setitem(install_service.CALAMARES_CONFIGS, "partition", output)
    monkeypatch.setenv("LANGUAGE", language)

    service = install_service.InstallService(SimpleNamespace())
    assert service._configure_partition_settings()

    configuration = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert configuration["defaultFileSystemType"] == expected, NOT_BTRFS
    assert configuration["luksGeneration"] == "luks2"


def calamares_variant(value):
    """Copy a value the way Calamares stores what a Python job inserts."""
    if isinstance(value, dict):
        return {key: calamares_variant(item) for key, item in value.items()}
    if isinstance(value, list):
        return [calamares_variant(item) for item in value]
    if isinstance(value, int) and not -(1 << 63) <= value < 1 << 63:
        raise OverflowError("Python int too large to convert to C long")
    return value


def load_filesystem_names(monkeypatch, locale_directory: Path, partitions):
    storage = {"partitions": partitions}

    def insert(key, value) -> None:
        storage[key] = calamares_variant(value)

    libcalamares = SimpleNamespace(
        globalstorage=SimpleNamespace(value=storage.get, insert=insert)
    )
    monkeypatch.setitem(sys.modules, "libcalamares", libcalamares)
    module_file = (
        REPOSITORY
        / "biglinux-livecd/usr/lib/calamares/modules/filesystem-names/main.py"
    )
    specification = importlib.util.spec_from_file_location(
        "filesystem_names", module_file
    )
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    monkeypatch.setattr(module, "LOCALE_DIRECTORY", locale_directory)
    return module, storage


# Recorded names are what kpmcore 26.12 shows (FileSystem::nameForType, and
# its pt_BR catalog for the translated rows); untranslated names come from
# FileSystem::untranslatedNameForType. Names older kpmcore records stay.
@pytest.mark.parametrize(
    ("recorded", "untranslated"),
    [
        ("Btrfs", "btrfs"),
        ("FAT32", "fat32"),
        ("Linux swap", "linuxswap"),
        ("Swap do Linux", "linuxswap"),
        ("LUKS 2", "luks2"),
        ("LVM PV", "lvm2 pv"),
        ("HFS Plus", "hfsplus"),
        ("ISO 9660", "iso9660"),
        ("exFAT", "exfat"),
        ("ext4", "ext4"),
        ("não formatada", "unformatted"),
        ("btrfs", "btrfs"),
        ("linuxswap", "linuxswap"),
        ("lvm2 pv", "lvm2 pv"),
        ("unformatted", "unformatted"),
    ],
)
def test_installation_jobs_see_untranslated_filesystems(
    monkeypatch, tmp_path: Path, recorded: str, untranslated: str
) -> None:
    write_kpmcore_catalog(
        tmp_path,
        "pt_BR",
        {"Linux swap": "Swap do Linux", "unformatted": "não formatada"},
    )
    partition = {"device": "/dev/vda3", "fs": recorded, "fsName": recorded}
    module, storage = load_filesystem_names(monkeypatch, tmp_path, [partition])

    module.run()
    assert storage["partitions"] == [
        {**partition, "fs": untranslated, "fsName": untranslated}
    ]


def test_filesystem_names_keep_gpt_attribute_bits(monkeypatch, tmp_path: Path) -> None:
    """Guards: regression: a Windows recovery partition aborted the installation."""
    # GPT attributes of a Windows recovery partition: required (bit 0) and no
    # drive letter (bit 63). Calamares reads them back as an unsigned value.
    attributes = 0x8000000000000001
    recovery = {"device": "/dev/sda4", "fs": "NTFS", "fsName": "NTFS"}
    module, storage = load_filesystem_names(
        monkeypatch, tmp_path, [{**recovery, "partattrs": attributes}]
    )

    module.run()
    [stored] = storage["partitions"]
    assert stored["fs"] == "ntfs"
    assert stored["partattrs"] % (1 << 64) == attributes


def test_filesystem_names_precede_the_jobs_reading_them() -> None:
    profiles = REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles"

    for settings_file in sorted(profiles.glob("*/settings*.conf")):
        settings = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
        execution = next(
            phase["exec"] for phase in settings["sequence"] if "exec" in phase
        )
        position = execution.index("filesystem-names")
        # The partition jobs record the names, and mount is the first job to
        # compare them.
        assert execution.index("partition") < position, settings_file
        assert position < execution.index("mount"), settings_file


def check_luks_tuning(profile) -> None:
    partition = yaml.safe_load(
        (profile / "modules/partition.conf").read_text(encoding="utf-8")
    )
    # GRUB 2.14 unlocks LUKS2 with Argon2id, so LUKS1 is no longer required.
    assert partition["luksGeneration"] == "luks2"

    tuning = yaml.safe_load(
        (profile / "modules/luks-pbkdf.conf").read_text(encoding="utf-8")
    )
    # cryptsetup would default to 1 GiB, which costs about four seconds of
    # Argon2id in GRUB before the boot menu shows up.
    assert tuning["pbkdfMemory"] <= 262144

    for settings_file in sorted(profile.glob("settings*.conf")):
        settings = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
        execution = next(
            phase["exec"] for phase in settings["sequence"] if "exec" in phase
        )
        # The keyslot has to be retuned before anything writes to the volume.
        assert execution.index("luks-pbkdf") == execution.index("partition") + 1
        assert execution.index("luks-pbkdf") < execution.index("bootloader")
        # The themed prompt lives in the core image grub-install just wrote.
        assert (
            execution.index("shellprocess@grub_crypt")
            == execution.index("bootloader") + 1
        )

    module = (
        REPOSITORY / "biglinux-livecd/usr/lib/calamares/modules/luks-pbkdf/main.py"
    ).read_text(encoding="utf-8")
    assert "luksConvertKey" in module
    assert '"--pbkdf",\n            "argon2id",' in module
    # Only the volume GRUB unlocks is retuned, and a reused volume without a
    # recorded passphrase must not abort an install that already partitioned.
    assert 'partition.get("mountPoint") in ("/", "/boot")' in module
    assert "leaving its keyslots alone" in module


@pytest.mark.parametrize("profile_name", ["bigcommunity", "biglinux", "xivastudio"])
def test_secureboot_follows_the_boot_loader(profile_name) -> None:
    profile = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
        / profile_name
    )
    settings = yaml.safe_load((profile / "settings.conf").read_text(encoding="utf-8"))
    steps = [
        step for phase in settings["sequence"] for s in phase.values() for step in s
    ]
    # grub_crypt copies an unsigned GRUB over the fallback loader.
    assert steps.index("shellprocess@secureboot") == (
        steps.index("shellprocess@grub_crypt") + 1
    )
    assert steps.index("bootloader") < steps.index("shellprocess@secureboot")
    secureboot = yaml.safe_load(
        (profile / "modules/shellprocess_secureboot.conf").read_text(encoding="utf-8")
    )
    assert secureboot["script"][0]["command"] == (
        "/usr/lib/biglinux-livecd/secureboot-install ${ROOT}"
    )


SECUREBOOT_ON = b"\x06\x00\x00\x00\x01"
SECUREBOOT_OFF = b"\x06\x00\x00\x00\x00"
DISABLE = "/usr/bin/systemctl disable big-secureboot-status.service"
REMOVE = "/usr/bin/pacman -Rn --noconfirm --noscriptlet big-secureboot"


def run_secureboot_install(tmp_path: Path, state, package: bool, entry: str = "yes"):
    """Run secureboot-install over a fake root; what it ran in the chroot.

    ENTRY is what big-secureboot reports about its boot entry.
    """
    root = tmp_path / "root"
    (root / "usr/bin").mkdir(parents=True)
    if package:
        (root / "usr/bin/big-secureboot").write_text("", encoding="utf-8")
        (root / "usr/bin/big-secureboot").chmod(0o755)
    efivars = tmp_path / "efivars"
    efivars.mkdir()
    if state is not None:
        (efivars / "SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c").write_bytes(state)
    log = tmp_path / "chroot.log"
    log.touch()
    fake = tmp_path / "bin/chroot"
    fake.parent.mkdir()
    fake.write_text(
        f'#!/bin/bash\nshift\nprintf "%s\\n" "$*" >>{log}\n'
        f'[[ $2 != status ]] || echo \'{{"loaders":"yes","boot_entry":"{entry}"}}\'\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    script = REPOSITORY / "biglinux-livecd/usr/lib/biglinux-livecd/secureboot-install"
    result = subprocess.run(
        [str(script), str(root)],
        env={
            "PATH": f"{fake.parent}:/usr/bin",
            "secureboot_efivars": str(efivars),
            "no_boot_entry_marker": str(tmp_path / "no-boot-entry"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, log.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("state", "package", "expected"),
    [
        (
            SECUREBOOT_ON,
            True,
            ["/usr/bin/big-secureboot enable", "/usr/bin/big-secureboot status --json"],
        ),
        # Removed without its scriptlet, which would take out the loaders of
        # another BigLinux on the same EFI system partition.
        (SECUREBOOT_OFF, True, [DISABLE, REMOVE]),
        # BIOS, or firmware without Secure Boot.
        (None, True, [DISABLE, REMOVE]),
        (SECUREBOOT_OFF, False, []),
    ],
)
def test_secureboot_follows_the_firmware(tmp_path: Path, state, package, expected):
    assert run_secureboot_install(tmp_path, state, package) == (0, expected)


@pytest.mark.parametrize("grub_entry_refused", [True, False])
@pytest.mark.parametrize(("entry", "missing"), [("yes", False), ("no", True)])
def test_secureboot_entry_decides_the_warning(
    tmp_path: Path, grub_entry_refused: bool, entry: str, missing: bool
):
    marker = tmp_path / "no-boot-entry"
    if grub_entry_refused:
        marker.touch()

    returncode, _ = run_secureboot_install(tmp_path, SECUREBOOT_ON, True, entry)

    assert returncode == 0
    assert marker.exists() == missing


@pytest.mark.parametrize(
    ("state", "package"),
    [
        # The installed system would not start.
        (SECUREBOOT_ON, False),
        (b"\x06\x00\x00\x00\x07", True),
        (b"\x06\x00\x00\x00", True),
    ],
)
def test_secureboot_refuses_what_would_not_start(tmp_path: Path, state, package):
    returncode, ran = run_secureboot_install(tmp_path, state, package)

    assert returncode != 0
    assert ran == []


CRASH_DUMP = "dump-type0-1-1-1505029529-C-cfc8fc79-be2e-4ddc-97f0-9f98bfe298a0"
KEPT_VARIABLES = {
    "Boot0000-8be4df61-93ca-11d2-aa0d-00e098032b8c",
    "dump-type0-1-1-1505029529-C-8be4df61-93ca-11d2-aa0d-00e098032b8c",
    "other-cfc8fc79-be2e-4ddc-97f0-9f98bfe298a0",
}


def free_efi_variables(tmp_path: Path, space: str, efi: bool = True):
    """Run free-efi-variables on a store whose capacity statfs reports as SPACE."""
    root = tmp_path / "root"
    root.mkdir()
    efivars = tmp_path / "efivars"
    if efi:
        efivars.mkdir()
        for name in {CRASH_DUMP, *KEPT_VARIABLES}:
            (efivars / name).write_bytes(b"\x07\x00\x00\x00" + name.encode())
    stat = tmp_path / "bin/stat"
    stat.parent.mkdir()
    stat.write_text(f"#!/bin/sh\necho '{space}'\n", encoding="utf-8")
    stat.chmod(0o755)
    script = REPOSITORY / "biglinux-livecd/usr/lib/biglinux-livecd/free-efi-variables"
    subprocess.run(
        [str(script), str(root)],
        env={"PATH": f"{stat.parent}:/usr/bin", "efivars": str(efivars)},
        capture_output=True,
        check=True,
    )
    left = {path.name for path in efivars.iterdir()} if efi else set()
    return root / "var/lib/systemd/pstore/efi-variables", left


def test_full_efi_store_loses_only_crash_dumps(tmp_path: Path) -> None:
    archive, left = free_efi_variables(tmp_path, "131072 0")

    assert left == KEPT_VARIABLES
    assert [path.name for path in archive.iterdir()] == [CRASH_DUMP]
    assert (archive / CRASH_DUMP).read_bytes().endswith(CRASH_DUMP.encode())
    assert archive.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    ("space", "efi"),
    [
        ("131072 8192", True),
        # Firmware that does not tell its capacity.
        ("0 0", True),
        ("131072 0", False),
    ],
)
def test_efi_store_with_room_is_kept(tmp_path: Path, space: str, efi: bool) -> None:
    archive, left = free_efi_variables(tmp_path, space, efi)

    assert left == ({CRASH_DUMP, *KEPT_VARIABLES} if efi else set())
    assert not archive.exists()


EFI_INSTALL = ["--target=x86_64-efi", "--efi-directory=/boot/efi", "--force"]
BIOS_INSTALL = ["--target=i386-pc", "--recheck", "--force", "/dev/sda"]


@pytest.mark.parametrize(
    ("arguments", "statuses", "returncode", "runs", "marked"),
    [
        (EFI_INSTALL, [0], 0, [EFI_INSTALL], False),
        (EFI_INSTALL, [1, 0], 0, [EFI_INSTALL, ["--no-nvram", *EFI_INSTALL]], True),
        (EFI_INSTALL, [1, 3], 3, [EFI_INSTALL, ["--no-nvram", *EFI_INSTALL]], False),
        (BIOS_INSTALL, [0], 0, [BIOS_INSTALL], False),
        (BIOS_INSTALL, [4, 0], 4, [BIOS_INSTALL], False),
    ],
)
def test_grub_install_survives_refused_boot_entry(
    tmp_path: Path, arguments, statuses, returncode, runs, marked
) -> None:
    log = tmp_path / "runs"
    log.touch()
    marker = tmp_path / "no-boot-entry"
    # An earlier installation in the same live session.
    marker.touch()
    fake = tmp_path / "bin/grub-install"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$*" >>{log}\n'
        f"statuses=({' '.join(map(str, statuses))})\n"
        f"exit ${{statuses[$(wc -l <{log}) - 1]}}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    shim = REPOSITORY / "biglinux-livecd/usr/lib/biglinux-livecd/shims/grub-install"
    result = subprocess.run(
        [str(shim), *arguments],
        env={"PATH": f"{fake.parent}:/usr/bin", "no_boot_entry_marker": str(marker)},
        capture_output=True,
        check=False,
    )

    assert result.returncode == returncode
    ran = [line.split() for line in log.read_text(encoding="utf-8").splitlines()]
    assert ran == runs
    assert marker.exists() == marked


@pytest.mark.parametrize("profile_name", ["bigcommunity", "biglinux", "xivastudio"])
def test_boot_loader_step_reaches_its_shim(profile_name) -> None:
    profile = (
        REPOSITORY
        / "biglinux-livecd/usr/share/biglinux/calamares-profiles"
        / profile_name
    )
    settings = yaml.safe_load((profile / "settings.conf").read_text(encoding="utf-8"))
    execution = next(phase["exec"] for phase in settings["sequence"] if "exec" in phase)
    assert execution.index("shellprocess@efi_variables") == (
        execution.index("bootloader") - 1
    )

    # The file replaces the packaged one. Without efiBootLoader the module
    # succeeds and installs no boot loader; without the others it raises.
    boot_loader = yaml.safe_load(
        (profile / "modules/bootloader.conf").read_text(encoding="utf-8")
    )
    assert boot_loader["efiBootLoader"] == "grub"
    assert {"grubMkconfig", "grubCfg"} <= boot_loader.keys()

    mount = yaml.safe_load((profile / "modules/mount.conf").read_text(encoding="utf-8"))
    binds = {
        entry["mountPoint"]: entry["device"]
        for entry in mount["extraMounts"]
        if entry.get("options") == ["bind"]
    }
    directory, _, name = boot_loader["grubInstall"].rpartition("/")
    shim = REPOSITORY / "biglinux-livecd" / binds[directory].lstrip("/") / name
    assert os.access(shim, os.X_OK)
    assert binds["/run/biglinux-live/calamares"] == "/run/biglinux-live/calamares"


def test_live_user_launch_uses_the_users_home(monkeypatch) -> None:
    started = []

    class FakeProcess:
        def __init__(self, argv, **_kwargs):
            started.append(argv)

        def wait(self):
            return 0

    account = SimpleNamespace(pw_name="live", pw_dir="/home/live", pw_uid=1000)
    monkeypatch.setenv("BIGLINUX_LIVE_USER", "live")
    monkeypatch.setattr(subprocesses.pwd, "getpwnam", lambda _name: account)
    monkeypatch.setattr(subprocesses.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(subprocesses.os, "access", lambda _path, _mode: True)

    assert subprocesses.start_as_live_user(["/usr/bin/xdg-open", "https://x"])
    assert started == [
        [
            "/usr/bin/runuser",
            "-u",
            "live",
            "--",
            "/usr/bin/env",
            "HOME=/home/live",
            "XDG_RUNTIME_DIR=/run/user/1000",
            "/usr/bin/xdg-open",
            "https://x",
        ]
    ]


def test_forum_link_opens_for_the_live_user(monkeypatch) -> None:
    """Guards: regression: xdg-open exits at "--", so the forum never opened."""
    from src.pages import main_page

    started = []
    monkeypatch.setattr(
        subprocesses, "start_as_live_user", lambda argv: started.append(argv) or True
    )
    owner = SimpleNamespace(logger=SimpleNamespace(warning=print, error=print))
    uri = "https://forum.biglinux.com.br/t/1"

    assert main_page.MainPage._on_forum_link_activated(owner, None, uri)
    # xdg-utils' xdg-open takes exactly one argument and rejects any "-*".
    assert started == [["/usr/bin/xdg-open", uri]]


@pytest.mark.parametrize("uri", ["-x", "file:///etc/shadow", "http://example.com"])
def test_live_user_opens_only_https_links(monkeypatch, uri) -> None:
    started = []
    monkeypatch.setattr(
        subprocesses, "start_as_live_user", lambda argv: started.append(argv) or True
    )

    assert not subprocesses.open_uri_as_live_user(uri)
    assert started == []


def test_live_user_program_failure_is_logged(monkeypatch, caplog) -> None:
    """Guards: regression: a program that exited at once was reported as started."""

    class FailingProcess:
        def __init__(self, _argv, **_kwargs):
            pass

        def wait(self):
            return 1

    class InlineThread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    account = SimpleNamespace(pw_name="live", pw_dir="/home/live", pw_uid=1000)
    monkeypatch.setenv("BIGLINUX_LIVE_USER", "live")
    monkeypatch.setattr(subprocesses.pwd, "getpwnam", lambda _name: account)
    monkeypatch.setattr(subprocesses.subprocess, "Popen", FailingProcess)
    monkeypatch.setattr(subprocesses.threading, "Thread", InlineThread)
    monkeypatch.setattr(subprocesses.os, "access", lambda _path, _mode: True)

    with caplog.at_level("WARNING"):
        assert subprocesses.start_as_live_user(["/usr/bin/xdg-open", "https://x"])
    assert "/usr/bin/xdg-open https://x exited with status 1" in caplog.text


@pytest.mark.parametrize("user", [None, "nobody-such-user"])
def test_live_user_launch_refuses_without_account(monkeypatch, user) -> None:
    """Guards: privilege: a missing or unknown live user never falls back to root."""
    if user is None:
        monkeypatch.delenv("BIGLINUX_LIVE_USER", raising=False)
    else:
        monkeypatch.setenv("BIGLINUX_LIVE_USER", user)

    def refuse(*_args, **_kwargs):
        raise AssertionError("nothing may start")

    monkeypatch.setattr(subprocesses.subprocess, "Popen", refuse)

    assert subprocesses.start_as_live_user(["/usr/bin/true"]) is False


@pytest.mark.parametrize(
    ("uid", "program"),
    [(0, "/usr/bin/true"), (1000, "/usr/bin/no-such-program")],
)
def test_live_user_launch_refuses_root_and_missing_program(
    monkeypatch, uid, program
) -> None:
    """Guards: privilege: root is never the live user, and a program that is
    not there reports failure instead of a start that shows nothing."""
    account = SimpleNamespace(pw_name="live", pw_dir="/home/live", pw_uid=uid)
    monkeypatch.setenv("BIGLINUX_LIVE_USER", "live")
    monkeypatch.setattr(subprocesses.pwd, "getpwnam", lambda _name: account)

    def refuse(*_args, **_kwargs):
        raise AssertionError("nothing may start")

    monkeypatch.setattr(subprocesses.subprocess, "Popen", refuse)

    assert subprocesses.start_as_live_user([program]) is False


@pytest.mark.parametrize("profile", ["biglinux", "bigcommunity", "xivastudio"])
def test_installation_log_reaches_target_before_unmount(profile: str) -> None:
    """The finished page promises /var/log/installation.log in the new system."""
    profile_directory = (
        REPOSITORY / "biglinux-livecd/usr/share/biglinux/calamares-profiles" / profile
    )
    settings = yaml.safe_load((profile_directory / "settings.conf").read_text("utf-8"))
    execution = next(
        step["exec"]
        for step in settings["sequence"]
        if isinstance(step, dict) and "exec" in step
    )
    unmount = execution.index("umount")
    assert execution.index("preservefiles") < unmount
    assert execution.index("shellprocess@installlog") < unmount

    preserved = yaml.safe_load(
        (profile_directory / "modules/preservefiles.conf").read_text("utf-8")
    )
    assert {"from": "log", "dest": "/var/log/installation.log"}.items() <= next(
        iter(preserved["files"])
    ).items()
