"""The wizard must stay usable without sight."""

from __future__ import annotations

import json
import locale
import os
import shutil
import subprocess
import sys
import threading
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE = REPOSITORY / "biglinux-livecd"
sys.path.insert(0, str(PACKAGE / "usr/share/biglinux/livecd"))

import accessibility  # noqa: E402
import screen_reader  # noqa: E402
from gi.repository import Gdk  # noqa: E402
from services import SystemService  # noqa: E402
from ui import app_window, language_view  # noqa: E402


@pytest.fixture(autouse=True)
def working_kokoro(monkeypatch):
    monkeypatch.setattr(accessibility, "KOKORO_CRASHED", threading.Event(), False)


@pytest.fixture
def declared(monkeypatch):
    """A system that only has some locales, recording the one declared."""
    available = {"C", "en_US.UTF-8", "pt_BR.UTF-8"}
    current = ["C"]

    def setlocale(_category, name=None):
        if name is not None:
            if name not in available:
                raise locale.Error(name)
            current[0] = name
        return current[0]

    monkeypatch.setattr(screen_reader.locale, "setlocale", setlocale)
    monkeypatch.setattr(screen_reader, "_base_locale", None)
    monkeypatch.setattr(screen_reader, "_ui_locale", None)
    monkeypatch.setattr(screen_reader, "_interface_code", None, False)
    return current


def test_the_focused_language_is_declared(declared) -> None:
    assert screen_reader.follow_language("pt_BR") == "pt_BR"
    assert declared == ["pt_BR.UTF-8"]


def test_missing_locale_resets_language(declared) -> None:
    screen_reader.follow_language("pt_BR")
    # Another country of the same language first
    assert screen_reader.follow_language("en_PH") == "en_US"
    screen_reader.follow_language("pt_BR")
    # Nothing for the language: back to the session's own
    assert screen_reader.follow_language("ja_JP") is None
    assert declared == ["C"]


def test_leaving_list_restores_interface_language(declared) -> None:
    screen_reader.keep_language("pt_BR")
    screen_reader.follow_language("en_US")
    screen_reader.restore_language()
    assert declared == ["pt_BR.UTF-8"]


def test_orca_gets_bus_and_language(monkeypatch) -> None:
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/private")
    monkeypatch.setenv("WIZARD_SESSION_BUS_ADDRESS", "unix:path=/session")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    environment = screen_reader._environment("de_DE")
    assert environment["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/session"
    assert environment["LANG"] == "de_DE.UTF-8"
    assert "LC_ALL" not in environment


def test_a_system_without_orca_is_reported(monkeypatch) -> None:
    monkeypatch.setattr(screen_reader.shutil, "which", lambda _name: None)
    assert screen_reader.start(lambda: None) is False
    assert screen_reader.active() is False


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="needs espeak-ng")
def test_each_language_has_a_voice() -> None:
    entries = json.loads(
        (PACKAGE / "usr/share/biglinux/livecd/assets/localization.json").read_text(
            encoding="utf-8"
        )
    )
    voices = {
        entry["code"]: screen_reader.espeak_voice(entry["code"]) for entry in entries
    }
    silent = [
        code
        for code, voice in voices.items()
        if subprocess.run(
            ["espeak-ng", "-q", "-v", voice, "--", "a"],
            check=False,
            capture_output=True,
        ).returncode
    ]
    assert silent == []


def test_wizard_records_screen_reader(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    service = SystemService()
    service.test_mode = False
    service.set_screen_reader(True)
    assert (tmp_path / "big_screen_reader").is_file()
    service.set_screen_reader(False)
    assert not (tmp_path / "big_screen_reader").exists()


def test_desktop_keeps_screen_reader_on(tmp_path: Path) -> None:
    home = tmp_path / "home"
    autostart = home / ".config/autostart/orca-autostart.desktop"
    autostart.parent.mkdir(parents=True)
    # An entry that hides Orca, as persistent media may hold
    autostart.write_text("[Desktop Entry]\nHidden=true\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()

    source = (PACKAGE / "usr/bin/startbiglive").read_text(encoding="utf-8")
    start = source.index("_keep_screen_reader_on() {")
    function = source[start : source.index("\n}\n", start) + 3]
    script = f"""
set -euo pipefail
_log() {{ :; }}
gsettings() {{ :; }}
runtime_dir={state}
{function}
_keep_screen_reader_on
grep -q Hidden=true "$HOME/.config/autostart/orca-autostart.desktop"
touch "$runtime_dir/big_screen_reader"
_keep_screen_reader_on
"""
    result = subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "HOME": str(home)},
    )

    assert result.returncode == 0, result.stderr
    content = autostart.read_text(encoding="utf-8")
    assert "Exec=orca --replace" in content
    assert "Hidden" not in content


def test_ready_sound_is_quiet() -> None:
    with wave.open(accessibility._READY_SOUND, "rb") as sound:
        assert sound.getnframes() / sound.getframerate() < 1
        assert sound.getsampwidth() == 2
        samples = array("h", sound.readframes(sound.getnframes()))
    # Below -18 dBFS: someone may be starting the computer at night
    assert 0 < max(map(abs, samples)) < 32767 * 0.125


def test_ready_sound_waits_for_server(monkeypatch) -> None:
    # Failing, hanging without an output device, then playing
    results = [1, None, 0]
    played = []

    def run(command, **_options):
        played.append(command)
        status = results.pop(0)
        if status is None:
            raise subprocess.TimeoutExpired(command, 10)
        return subprocess.CompletedProcess(command, status)

    monkeypatch.setattr(accessibility.subprocess, "run", run)
    monkeypatch.setattr(accessibility.time, "sleep", lambda _seconds: None)
    accessibility._play_ready_sound()
    assert len(played) == 3


@pytest.mark.parametrize("failure", ["illegal instruction", "timeout"])
def test_broken_kokoro_still_speaks(monkeypatch, tmp_path: Path, failure) -> None:
    koko = tmp_path / "koko"
    koko.touch()
    said = []

    def run(command, **_options):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 15)
        return subprocess.CompletedProcess(command, -4)

    monkeypatch.setattr(accessibility, "_KOKO_BIN", str(koko))
    monkeypatch.setattr(accessibility.subprocess, "run", run)
    monkeypatch.setattr(screen_reader, "say", lambda text, _code: said.append(text))
    monkeypatch.setattr("gi.repository.GLib.idle_add", lambda call, *args: call(*args))
    accessibility._synthesize_and_play("Teclado", accessibility._speak_gen)
    assert said == ["Teclado"]


def test_choice_falls_back_to_sibling(declared) -> None:
    assert screen_reader.keep_language("en_PH") == "en_US"


def test_hung_message_is_killed(monkeypatch) -> None:
    class Hung:
        killed = False

        def poll(self):
            return None

        def terminate(self):
            pass

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            if not self.killed:
                assert timeout is not None, "would block the interface"
                raise subprocess.TimeoutExpired("espeak-ng", timeout)

    message = Hung()
    monkeypatch.setattr(screen_reader, "_message", message)
    screen_reader.stop_saying()
    assert message.killed


def test_fallback_speaks_interface_language(declared, monkeypatch) -> None:
    said = []
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setattr(screen_reader, "say", lambda _text, code: said.append(code))
    screen_reader.keep_language("pt_BR")
    accessibility._say_without_kokoro("Teclado", accessibility._speak_gen)
    assert said == ["pt_BR"]


def test_crashed_kokoro_is_not_retried(monkeypatch, tmp_path: Path) -> None:
    koko = tmp_path / "koko"
    koko.touch()
    runs = []

    def run(command, **_options):
        runs.append(command)
        return subprocess.CompletedProcess(command, -4)

    monkeypatch.setattr(accessibility, "_KOKO_BIN", str(koko))
    monkeypatch.setattr(accessibility.subprocess, "run", run)
    monkeypatch.setattr(screen_reader, "say", lambda *_args: None)
    monkeypatch.setattr("gi.repository.GLib.idle_add", lambda call, *args: call(*args))
    for _ in range(2):
        accessibility._synthesize_and_play("Teclado", accessibility._speak_gen)
    language_view.LanguageView._precache_worker(
        SimpleNamespace(_kokoro_generate=lambda *args: runs.append(args)),
        [(0, "pf_dora", "pt-br", "Teclado", "uncached")],
    )
    assert len(runs) == 1


def test_preview_survives_kokoro_crash(monkeypatch) -> None:
    spoken = []
    monkeypatch.setattr(
        language_view.subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(command, -4),
    )
    monkeypatch.setattr(language_view.GLib, "idle_add", lambda call, *args: call(*args))
    view = SimpleNamespace(
        _tts_gen=1,
        _do_espeak=lambda voice, text: spoken.append((voice, text)),
    )
    view._kokoro_generate = lambda *args: language_view.LanguageView._kokoro_generate(
        view, *args
    )
    language_view.LanguageView._kokoro_generate_and_play(
        view, "pf_dora", "pt-br", "Teclado", "crashing", 1
    )
    assert spoken == [("pt-br", "Teclado")]
    assert accessibility.KOKORO_CRASHED.is_set()


@pytest.mark.parametrize(
    ("key", "row"), [(Gdk.KEY_Page_Down, 16), (Gdk.KEY_Page_Up, 0)]
)
def test_page_keys_move_focus(key, row) -> None:
    focused = []
    rows = [
        SimpleNamespace(grab_focus=lambda i=i: focused.append(i)) for i in range(30)
    ]
    view = SimpleNamespace(
        flow_box=SimpleNamespace(
            get_focus_child=lambda: rows[1], get_max_children_per_line=lambda: 3
        ),
        _visible_children=lambda: rows,
    )
    assert language_view.LanguageView._move_focus(view, key)
    assert focused == [row]


def test_starting_orca_keeps_focused_locale(declared, monkeypatch) -> None:
    started = []
    monkeypatch.setattr(accessibility, "_accessibility_enabled", True)
    monkeypatch.setattr(screen_reader, "say", lambda *_args: None)
    monkeypatch.setattr(
        screen_reader, "start", lambda _fail, code: started.append(code) or True
    )
    screen_reader.keep_language("pt_BR")
    screen_reader.follow_language("en_US")
    window = SimpleNamespace(
        config=SimpleNamespace(language=object()),
        previous_setup=None,
        system_service=SimpleNamespace(set_screen_reader=lambda _enabled: None),
        _spoken_language="pt_BR",
        _reading_code="pt_BR",
        _use_own_voice=None,
    )
    app_window.AppWindow._enable_screen_reader(window)
    assert started == ["pt_BR"]
    assert declared == ["en_US.UTF-8"]
