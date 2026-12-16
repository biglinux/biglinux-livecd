"""Speech of the wizard's own voice (Kokoro), used only without Orca."""

import os
import subprocess
import tempfile
import threading
import time

import gi
import screen_reader

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk
from logging_config import get_logger

logger = get_logger()

_HAS_ANNOUNCE = hasattr(Gtk.Accessible, "announce")

# ── Kokoro TTS paths ────────────────────────────────────────
_KOKO_BIN = "/usr/bin/koko"
_KOKO_MODEL = "/usr/share/biglinux-kokoro-tts/model/model.onnx"
_KOKO_VOICES = "/usr/share/biglinux-kokoro-tts/voices/voices.bin"

_READY_SOUND = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "assets", "ready.wav"
)

# ── Global accessibility state ──────────────────────────────
_accessibility_enabled = False
_speak_gen = 0
_speak_lock = threading.Lock()
_play_process = None

# Set when a signal kills koko, as on CPUs without AVX2: it cannot work later
KOKORO_CRASHED = threading.Event()

# Voice configuration set by the language screen selection
_current_voice = "af_heart"
_current_lang_code = "en-us"


def is_accessibility_enabled() -> bool:
    return _accessibility_enabled


def set_accessibility_enabled(enabled: bool) -> None:
    global _accessibility_enabled
    _accessibility_enabled = enabled
    logger.info(f"Accessibility {'enabled' if enabled else 'disabled'}")


def set_speak_voice(voice: str, lang_code: str) -> None:
    """Set the voice and language for speak() calls (called when user selects a language)."""
    global _current_voice, _current_lang_code
    _current_voice = voice
    _current_lang_code = lang_code


def speak(text: str) -> None:
    """Speak text using koko directly. Non-blocking, cancels previous speech."""
    if not _accessibility_enabled or not text or screen_reader.active():
        return
    stop_speaking()
    global _speak_gen
    with _speak_lock:
        _speak_gen += 1
        gen = _speak_gen

    threading.Thread(target=_synthesize_and_play, args=(text, gen), daemon=True).start()


def _synthesize_and_play(text: str, generation: int) -> None:
    temporary_wav = ""
    if KOKORO_CRASHED.is_set() or not os.path.isfile(_KOKO_BIN):
        GLib.idle_add(_say_without_kokoro, text, generation)
        return
    try:
        descriptor, temporary_wav = tempfile.mkstemp(prefix="a11y-", suffix=".wav")
        os.close(descriptor)
        command = [
            _KOKO_BIN,
            "-m",
            _KOKO_MODEL,
            "-d",
            _KOKO_VOICES,
            "-l",
            _current_lang_code,
            "-s",
            _current_voice,
            "--force-style",
            "true",
            "--speed",
            "1.5",
            "text",
            text,
            "-o",
            temporary_wav,
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=15, check=False
            )
            if result.returncode < 0:
                KOKORO_CRASHED.set()
            spoke = result.returncode == 0 and os.path.getsize(temporary_wav) > 0
        except subprocess.TimeoutExpired:
            spoke = False
        if not spoke:
            # Kokoro crashes on CPUs without AVX2 and is too slow on some others
            logger.warning("Kokoro gave no speech")
            GLib.idle_add(_say_without_kokoro, text, generation)
            return
        with _speak_lock:
            is_current = generation == _speak_gen
        if is_current:
            _play_wav(temporary_wav)
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("Speech output failed: %s", error)
    finally:
        if temporary_wav:
            try:
                os.unlink(temporary_wav)
            except FileNotFoundError:
                pass


def _say_without_kokoro(text: str, generation: int) -> None:
    with _speak_lock:
        if generation != _speak_gen:
            return
    screen_reader.say(text, screen_reader.interface_language())


def play_ready_sound() -> None:
    """A quiet cue that the wizard is ready for keys such as Super+Alt+S."""
    threading.Thread(target=_play_ready_sound, daemon=True).start()


def _play_ready_sound() -> None:
    # At boot the sound server may still be starting
    for _attempt in range(5):
        try:
            result = subprocess.run(
                ["pw-play", _READY_SOUND],
                capture_output=True,
                timeout=10,
                check=False,
            )
            if result.returncode == 0:
                return
        except subprocess.TimeoutExpired:
            # Without an output device yet, pw-play waits instead of failing
            pass
        except OSError as error:
            logger.warning("Could not play the ready sound: %s", error)
            return
        time.sleep(1)
    logger.warning("No sound server to play the ready sound")


def _play_wav(path: str) -> None:
    global _play_process
    play = subprocess.Popen(
        ["pw-play", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    with _speak_lock:
        _play_process = play
    play.wait(timeout=15)


def stop_speaking() -> None:
    """Cancel any ongoing speech playback."""
    global _speak_gen, _play_process
    with _speak_lock:
        _speak_gen += 1
        if _play_process and _play_process.poll() is None:
            _play_process.terminate()
        _play_process = None
    screen_reader.stop_saying()


def announce(widget: Gtk.Accessible, message: str, assertive: bool = False) -> None:
    """Announce a message to screen readers via AT-SPI2 only (no TTS speak)."""
    if not message or not widget:
        return
    if _HAS_ANNOUNCE:
        try:
            priority = (
                Gtk.AccessibleAnnouncementPriority.HIGH
                if assertive
                else Gtk.AccessibleAnnouncementPriority.MEDIUM
            )
            widget.announce(message, priority)
        except Exception as e:
            logger.debug(f"announce() failed: {e}")
