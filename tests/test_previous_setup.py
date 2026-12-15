from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
LIVECD_SRC = REPOSITORY / "biglinux-livecd/usr/share/biglinux/livecd"
sys.path.insert(0, str(LIVECD_SRC))

from services import SystemService  # noqa: E402

CHOICES = {
    "big_keyboard": "br",
    "big_desktop_changed": "startkde-biglinux classic",
    "big_desktop_theme": "breeze",
}


def live_service(
    monkeypatch, tmp_path: Path
) -> tuple[SystemService, Path, list[list[str]]]:
    """A service whose home, live state and layer marker live under tmp_path."""
    home = tmp_path / "home"
    live = tmp_path / "live"
    home.mkdir(exist_ok=True)
    live.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    service = SystemService()
    service.live_state_dir = str(live)
    for name, value in list(vars(service).items()):
        if name.endswith("_state_file"):
            setattr(service, name, str(live / os.path.basename(value)))
    service.snapshot_state_files = tuple(
        str(live / os.path.basename(path)) for path in service.snapshot_state_files
    )
    service.setup_snapshot_file = str(home / ".local/state/biglinux-livecd/setup.json")
    build = tmp_path / "build"
    monkeypatch.setattr(
        service,
        "_iso_build",
        lambda: build.read_text(encoding="utf-8") if build.exists() else "",
    )
    commands: list[list[str]] = []
    monkeypatch.setattr(
        service,
        "_run_command",
        lambda command, **_kwargs: commands.append(command) or (True, ""),
    )
    return service, live, commands


def finish_wizard(service: SystemService, live: Path) -> None:
    service.apply_language_settings("pt_BR", "America/Sao_Paulo")
    for name, content in CHOICES.items():
        (live / name).write_text(content, encoding="utf-8")
    service.finalize_setup()


def new_boot(live: Path) -> None:
    for state in live.iterdir():
        state.unlink()


def test_reuse_restores_live_state(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "build").write_text("2026-10-03-05-00-20-00", encoding="utf-8")
    service, live, _ = live_service(monkeypatch, tmp_path)
    finish_wizard(service, live)
    new_boot(live)

    service, live, commands = live_service(monkeypatch, tmp_path)
    previous = service.load_previous_setup()
    assert previous is not None and previous.same_build
    assert service.reuse_previous_setup(previous)

    restored = {
        state.name: state.read_text(encoding="utf-8") for state in live.iterdir()
    }
    assert restored == {**CHOICES, "big_language": "pt_BR"}
    assert ["localectl", "set-locale", "LANG=pt_BR.UTF-8"] in commands
    assert ["timedatectl", "set-timezone", "America/Sao_Paulo"] in commands
    assert ["setxkbmap", "br"] in commands


def test_snapshot_with_the_retired_contrast_choice_is_reused(
    monkeypatch, tmp_path: Path
) -> None:
    """Guards: persisted format: a snapshot saved with the contrast option still loads."""
    service, live, _ = live_service(monkeypatch, tmp_path)
    finish_wizard(service, live)
    snapshot_file = Path(service.setup_snapshot_file)
    snapshot = json.loads(snapshot_file.read_text(encoding="utf-8"))
    snapshot["state"]["big_improve_display"] = "enabled"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    new_boot(live)

    service, live, _ = live_service(monkeypatch, tmp_path)
    previous = service.load_previous_setup()
    assert previous is not None
    assert "big_improve_display" not in previous.state


def test_failed_reuse_puts_back_this_boot_state(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "build").write_text("2026-10-03-05-00-20-00", encoding="utf-8")
    service, live, _ = live_service(monkeypatch, tmp_path)
    finish_wizard(service, live)
    new_boot(live)
    service, live, _ = live_service(monkeypatch, tmp_path)
    (live / "big_keyboard").write_text("us", encoding="utf-8")
    previous = service.load_previous_setup()
    assert previous is not None
    write = service._write_live_state_file
    calls: list[str] = []

    def failing_write(path: str, content: str) -> bool:
        calls.append(path)
        # The third restored file fails; the rollback's own writes go through.
        if len(calls) == 3:
            return False
        return write(path, content)

    monkeypatch.setattr(service, "_write_live_state_file", failing_write)

    assert not service.reuse_previous_setup(previous)
    assert {
        state.name: state.read_text(encoding="utf-8") for state in live.iterdir()
    } == {"big_keyboard": "us"}


@pytest.mark.parametrize(
    ("saved", "current"),
    [
        ("2026-10-03-05-00-20-00", "2026-11-01-10-00-00-00"),
        # copytoram without a system layer: no build is known.
        ("", ""),
    ],
)
def test_other_build_is_detected(
    monkeypatch, tmp_path: Path, saved: str, current: str
) -> None:
    build = tmp_path / "build"
    build.write_text(saved, encoding="utf-8")
    service, live, _ = live_service(monkeypatch, tmp_path)
    finish_wizard(service, live)
    build.write_text(current, encoding="utf-8")

    previous = service.load_previous_setup()
    assert previous is not None and not previous.same_build


def test_build_falls_back_to_system_layer(tmp_path: Path) -> None:
    service = SystemService()
    service.boot_media_dir = str(tmp_path / "bootmnt")
    service.disk_uuid_dir = str(tmp_path / "by-uuid")
    service.cow_directory_file = str(tmp_path / "cow_directory")
    Path(service.cow_directory_file).write_text(
        "@sys/2026-10-03-05-00-20-00/x86_64\n", encoding="utf-8"
    )

    assert service._iso_build() == "2026-10-03-05-00-20-00"


@pytest.mark.parametrize(
    "content",
    [
        "{",
        json.dumps({"build": "", "timezone": "UTC", "state": {}}),
        json.dumps(
            {
                "build": "",
                "timezone": "UTC",
                "state": {"big_language": "pt_BR", "../etc/passwd": "x"},
            }
        ),
        json.dumps(
            {"build": "", "timezone": "UTC", "state": {"big_language": "pt_BR;x"}}
        ),
        json.dumps(
            {"build": "", "timezone": "../x", "state": {"big_language": "pt_BR"}}
        ),
    ],
)
def test_invalid_snapshot_is_ignored(monkeypatch, tmp_path: Path, content) -> None:
    service, _, _ = live_service(monkeypatch, tmp_path)
    snapshot = Path(service.setup_snapshot_file)
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text(content, encoding="utf-8")

    assert service.load_previous_setup() is None


def layered_cowspace(tmp_path: Path, current: str | None) -> SystemService:
    service = SystemService()
    service.cowspace_dir = str(tmp_path / "cowspace")
    service.cow_directory_file = str(tmp_path / "cow_directory")
    layers = tmp_path / "cowspace/@sys"
    for name in (
        "2026-10-03-05-00-20-00",
        "2026-11-01-10-00-00-00",
        "2026-12-01-08-00-00-00",
        "2026-old",
        ".hidden",
    ):
        (layers / name / "x86_64/upper").mkdir(parents=True, exist_ok=True)
    (layers / "linked").symlink_to(tmp_path)
    (layers / "file").write_text("", encoding="utf-8")
    if current is not None:
        service_marker = Path(service.cow_directory_file)
        service_marker.write_text(f"{current}\n", encoding="utf-8")
    return service


def test_old_layers_keep_the_running_and_newer_ones(tmp_path: Path) -> None:
    service = layered_cowspace(tmp_path, "@sys/2026-11-01-10-00-00-00/x86_64")

    assert service.old_system_layers() == [
        str(tmp_path / "cowspace/@sys/2026-10-03-05-00-20-00")
    ]


@pytest.mark.parametrize(
    "current", [None, "persistent_BIGLINUX/x86_64", "@sys", "@sys/custom/x86_64"]
)
def test_no_old_layers_without_running_one(tmp_path: Path, current) -> None:
    assert layered_cowspace(tmp_path, current).old_system_layers() == []


def test_layers_are_measured_and_deleted_as_root(monkeypatch) -> None:
    service = SystemService()
    commands: list[tuple[list[str], dict[str, object]]] = []
    monkeypatch.setattr(
        service,
        "_run_command",
        lambda command, **kwargs: (
            commands.append((command, kwargs)) or (True, "100\t/a\n250\ttotal")
        ),
    )

    assert service.system_layers_size(["/a"]) == 250
    service.delete_system_layers(["/a"])

    assert commands[1] == (
        ["rm", "-rf", "--one-file-system", "--", "/a"],
        {"as_root": True},
    )
