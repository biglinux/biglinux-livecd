"""Orca, the screen reader of the wizard, and the language it reads in.

Orca picks its voice from the locale the application declares (GTK answers
with LC_MESSAGES), so the wizard changes it to follow the focused language.
"""

import functools
import json
import locale
import os
import shutil
import subprocess

from gi.repository import GLib
from logging_config import get_logger

logger = get_logger()

# A screen reader that cannot run at all exits within this time
_START_CHECK_SECONDS = 3
_LANGUAGES = os.path.join(os.path.dirname(__file__), "assets", "localization.json")

_process: subprocess.Popen | None = None
_message: subprocess.Popen | None = None
_base_locale: str | None = None
_ui_locale: str | None = None
_interface_code: str | None = None


def active() -> bool:
    """Whether the Orca the wizard started is running."""
    return _process is not None and _process.poll() is None


def _environment(code: str | None) -> dict[str, str]:
    environment = dict(os.environ)
    # The wizard runs on a private session bus, where Orca cannot start
    session_bus = environment.get("WIZARD_SESSION_BUS_ADDRESS")
    if session_bus:
        environment["DBUS_SESSION_BUS_ADDRESS"] = session_bus
    if code:
        environment.pop("LC_ALL", None)
        environment["LANG"] = environment["LC_MESSAGES"] = f"{code}.UTF-8"
        environment["LANGUAGE"] = code
    return environment


def start(on_failure, code: str | None = None) -> bool:
    """Start Orca; ``on_failure`` is called if it dies right away."""
    global _process
    if active():
        return True
    command = shutil.which("orca")
    if command is None:
        return False
    try:
        process = subprocess.Popen(
            [command, "--replace"],
            env=_environment(code),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as error:
        logger.warning("Could not start Orca: %s", error)
        return False
    _process = process

    def check() -> bool:
        global _process
        if process is _process and process.poll() is not None:
            logger.warning("Orca exited with status %s", process.returncode)
            _process = None
            on_failure()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add_seconds(_START_CHECK_SECONDS, check)
    return True


def stop() -> None:
    global _process
    process, _process = _process, None
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def restart(on_failure, code: str) -> None:
    """Restart a running Orca so that all it says is in ``code``.

    It keeps the voice it started with for its own words, and the language of
    every widget it has already read.
    """
    if active():
        stop()
        start(on_failure, code)


def espeak_voice(code: str) -> str:
    """The espeak-ng voice for a locale such as pt_BR or ja_JP.UTF-8."""
    language = code.split(".")[0].lower().replace("_", "-") or "en"
    if language not in ("en-us", "en-gb", "pt-br"):
        language = language.split("-")[0]
    if language in ("c", "posix"):
        language = "en"
    # espeak-ng has no Nynorsk voice and stays silent when asked for one
    return "nb" if language == "nn" else language


def say(text: str, code: str) -> None:
    """Speak a short message before a screen reader can."""
    global _message
    stop_saying()
    language = espeak_voice(code)
    for command in (
        ["espeak-ng", "-v", language, "--", text],
        ["spd-say", "-l", language, "--", text],
    ):
        if shutil.which(command[0]):
            try:
                _message = subprocess.Popen(
                    command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
            except OSError as error:
                logger.warning("Could not speak a message: %s", error)
            return


def stop_saying() -> None:
    global _message
    if _message is not None:
        if _message.poll() is None:
            _message.terminate()
        try:
            _message.wait(timeout=1)
        except subprocess.TimeoutExpired:
            _message.kill()
            _message.wait()
        _message = None


def _set_locale(name: str) -> bool:
    try:
        locale.setlocale(locale.LC_MESSAGES, name)
    except locale.Error:
        return False
    return True


@functools.cache
def _language_codes() -> tuple[str, ...]:
    with open(_LANGUAGES, encoding="utf-8") as languages:
        return tuple(entry["code"] for entry in json.load(languages))


def follow_language(code: str) -> str | None:
    """Declare ``code`` as the language being read.

    Without that locale, another country of the same language is used, or the
    session's own: never the language read before. Returns the code declared.
    Main thread only: the locale belongs to the whole process.
    """
    global _base_locale
    if _base_locale is None:
        _base_locale = locale.setlocale(locale.LC_MESSAGES, None)
    language = code.split("_")[0]
    others = [c for c in _language_codes() if c != code and c.split("_")[0] == language]
    for candidate in [code, *others]:
        if _set_locale(f"{candidate}.UTF-8"):
            return candidate
    logger.info("No locale for %s; reading it with the default voice", code)
    _set_locale(_base_locale)
    return None


def keep_language(code: str) -> str | None:
    """Declare the language of the interface itself, once it is chosen."""
    global _interface_code, _ui_locale
    _interface_code = code
    resolved = follow_language(code)
    _ui_locale = locale.setlocale(locale.LC_MESSAGES, None)
    return resolved


def interface_language() -> str:
    """The language chosen for the interface, or the session's before that."""
    return _interface_code or os.environ.get("LANG", "en_US")


def restore_language() -> None:
    """Go back to the language of the interface."""
    name = _ui_locale or _base_locale
    if name:
        _set_locale(name)
