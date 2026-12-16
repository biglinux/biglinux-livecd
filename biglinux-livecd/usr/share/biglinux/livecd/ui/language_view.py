import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import json
import os
import subprocess
import tempfile
import threading
import unicodedata
from urllib.parse import parse_qs, urlparse

import accessibility
import screen_reader
from accessibility import announce, set_speak_voice
from config import LanguageSelection
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk
from logging_config import get_logger
from suggested_locale import (
    SUGGESTION_PATH,
    language_sort_key,
    load_suggested_locale,
)
from translations import _

logger = get_logger()

_PAGE_ROWS = 5

# Clean native language names for screen reader pronunciation.
# Maps the 2-letter lang prefix to a short, clear native name.
_NATIVE_LANG_NAMES = {
    "be": "беларуская",
    "bg": "български",
    "cs": "čeština",
    "da": "dansk",
    "de": "Deutsch",
    "el": "ελληνικά",
    "en": "English",
    "es": "español",
    "et": "eesti",
    "fi": "suomi",
    "fr": "français",
    "he": "עברית",
    "hr": "hrvatski",
    "hu": "magyar",
    "is": "Íslenska",
    "it": "italiano",
    "ja": "日本語",
    "ko": "한국어",
    "nb": "norsk bokmål",
    "nl": "Nederlands",
    "nn": "norsk nynorsk",
    "pl": "polski",
    "pt": "Português",
    "ro": "română",
    "ru": "русский",
    "sk": "slovenčina",
    "sl": "slovenščina",
    "sv": "Svenska",
    "tr": "Türkçe",
    "uk": "українська",
    "zh": "中文",
}

# ─── Kokoro TTS integration ───────────────────────────────────────────────
_VOICE_MAP_PATH = "/usr/share/biglinux-kokoro-tts/locale-voice-map.conf"
_KOKO_BIN = "/usr/bin/koko"
_KOKO_MODEL = "/usr/share/biglinux-kokoro-tts/model/model.onnx"
_KOKO_VOICES = "/usr/share/biglinux-kokoro-tts/voices/voices.bin"
_HAS_KOKO = all(os.path.isfile(p) for p in (_KOKO_BIN, _KOKO_MODEL, _KOKO_VOICES))


def _parse_voice_map():
    """Parse locale-voice-map.conf → {locale: (engine, voice, lang_code)}."""
    result = {}
    try:
        with open(_VOICE_MAP_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                locale, _, val = line.partition("=")
                locale = locale.strip()
                parts = [p.strip() for p in val.strip().split(":")]
                if len(parts) >= 2:
                    result[locale] = (
                        parts[0],
                        parts[1],
                        parts[2] if len(parts) > 2 else "",
                    )
    except FileNotFoundError:
        pass
    return result


_VOICE_MAP = _parse_voice_map()
_KOKORO_WAV_CACHE: dict[str, str] = {}
_KOKORO_CACHE_LOCK = threading.Lock()
_KOKORO_CACHE_CONDITION = threading.Condition(_KOKORO_CACHE_LOCK)
_KOKORO_GENERATING: set[str] = set()
_KOKORO_CACHE_DIRECTORY = tempfile.TemporaryDirectory(prefix="biglinux-kokoro-")


def _kokoro_command(voice: str, language: str, text: str, output: str) -> list[str]:
    return [
        _KOKO_BIN,
        "-m",
        _KOKO_MODEL,
        "-d",
        _KOKO_VOICES,
        "-l",
        language,
        "-s",
        voice,
        "--force-style",
        "true",
        "--speed",
        "1.5",
        "text",
        text,
        "-o",
        output,
    ]


def voice_config_for_locale(locale_code):
    """Look up TTS voice config for a locale, with fallback chain."""
    if locale_code in _VOICE_MAP:
        return _VOICE_MAP[locale_code]
    lang = locale_code.split("_")[0]
    for key, val in _VOICE_MAP.items():
        if key.startswith(lang + "_"):
            return val
    if "*" in _VOICE_MAP:
        return _VOICE_MAP["*"]
    # Without the map, espeak-ng still has a voice for each language
    voice = screen_reader.espeak_voice(locale_code)
    return ("espeak", voice, voice)


def normalize_string(s: str) -> str:
    """Normalizes a string by converting to lowercase and removing diacritics."""
    if not s:
        return ""
    return "".join(
        c
        for c in unicodedata.normalize("NFD", s.lower())
        if unicodedata.category(c) != "Mn"
    )


class LanguageListItem(GObject.Object):
    """GObject wrapper for language data. Holds an icon name."""

    __gtype_name__ = "LanguageListItem"

    def __init__(self, url, name, nameOrig, flag, code, countryOrig=""):
        super().__init__()
        self.url = url
        self.name = name
        self.name_orig = nameOrig
        self.code = code
        self.country_orig = countryOrig

        # This logic works for any path, including /usr/share/circle-flags-svg/br.svg
        self.flag_icon_name = os.path.splitext(os.path.basename(flag))[0]

        # Normalization is done on-the-fly, which is fast enough for this dataset.
        self.normalized_name = normalize_string(name)
        self.normalized_name_orig = normalize_string(nameOrig)
        self.normalized_country = normalize_string(countryOrig)

    @property
    def heading(self) -> str:
        """Language and country in that language, e.g. "Português, Brasil"."""
        native_name = _NATIVE_LANG_NAMES.get(self.code[:2], self.name_orig)
        country = self.country_orig or self.name.partition(" - ")[2]
        return f"{native_name}, {country}" if country else native_name


class LanguageChild(Gtk.FlowBoxChild):
    """The one row of a language.

    It is never given another language: screen readers remember the language of
    each object they have read, so a reused row would keep the previous voice.
    """

    def __init__(self, item: LanguageListItem):
        super().__init__()
        self.item = item
        self.set_child(self._build_row(item))
        self.update_property([Gtk.AccessibleProperty.LABEL], [item.heading])

    @staticmethod
    def _build_row(item: LanguageListItem) -> Gtk.Box:
        row = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
            margin_start=30,
            margin_end=30,
            height_request=100,
        )
        content_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=20,
            height_request=100,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        flag = Gtk.Image(
            icon_name=item.flag_icon_name,
            pixel_size=36,
            accessible_role=Gtk.AccessibleRole.PRESENTATION,
        )
        labels = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        # The child carries the accessible name; the labels are only visual
        for text, css_class in ((item.heading, "heading"), (item.name, "caption")):
            label = Gtk.Label(
                label=text,
                halign=Gtk.Align.START,
                wrap=True,
                justify=Gtk.Justification.LEFT,
                accessible_role=Gtk.AccessibleRole.PRESENTATION,
            )
            label.add_css_class(css_class)
            labels.append(label)
        content_box.append(flag)
        content_box.append(labels)
        row.append(content_box)
        row.set_cursor_from_name("pointer")
        return row


class LanguageView(Adw.Bin):
    __gtype_name__ = "LanguageView"
    sig_language_selected = GObject.Signal(
        "language-selected",
        arg_types=[GObject.TYPE_PYOBJECT],  # type: ignore[list-item]
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.set_vexpand(True)
        self._children: list[LanguageChild] = []
        self._rank: dict[str, int] = {}
        self._init_speech_state()
        self.filter_timeout_id = 0
        self._suggestion_monitor: Gio.FileMonitor | None = None

        self.set_child(self._build_ui())
        # Deferred: switching pages moves the focus after this page maps.
        self.connect("map", lambda *_args: GLib.idle_add(self._focus_selected_item))
        GLib.idle_add(self._load_languages)

    def _build_ui(self):
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.title_label = Gtk.Label(label=_("Choose your language"), margin_top=24)
        self.title_label.add_css_class("title-2")
        root_box.append(self.title_label)

        search_clamp = Adw.Clamp(maximum_size=400, margin_top=6, margin_bottom=10)
        self.search_entry = Gtk.SearchEntry(
            placeholder_text=_("Search for a language...")
        )
        self.search_entry.set_focusable(False)
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Search for a language...")]
        )
        self.search_entry.connect("search-changed", self._on_search_changed)
        search_clamp.set_child(self.search_entry)
        root_box.append(search_clamp)

        scrolled_window = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            vexpand=True,
        )
        root_box.append(scrolled_window)

        grid_clamp = Adw.Clamp(maximum_size=1000)
        scrolled_window.set_child(grid_clamp)

        self.flow_box = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            activate_on_single_click=True,
            max_children_per_line=3,
            min_children_per_line=3,
            homogeneous=True,
            valign=Gtk.Align.START,
        )
        self.flow_box.add_css_class("language-list")
        self.flow_box.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Choose your language")]
        )
        self.flow_box.set_filter_func(lambda child: self._filter_func(child.item))
        self.flow_box.set_sort_func(
            lambda a, b: self._rank[a.item.code] - self._rank[b.item.code]
        )
        self.flow_box.connect(
            "child-activated", lambda _box, child: self._activate_item(child.item)
        )
        self.flow_box.connect("selected-children-changed", self._on_selection_changed)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_args: screen_reader.restore_language())
        self.flow_box.add_controller(focus)
        grid_clamp.set_child(self.flow_box)

        return root_box

    def _retranslate_ui(self):
        """Updates translatable text within the language view."""
        self.title_label.set_label(_("Choose your language"))
        self.search_entry.set_placeholder_text(_("Search for a language..."))
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Search for a language...")]
        )
        self.flow_box.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Choose your language")]
        )

    def _load_languages(self):
        try:
            # Point back to the original, non-preprocessed JSON file.
            path = os.path.join(
                os.path.dirname(__file__), "..", "assets", "localization.json"
            )
            with open(path, "r", encoding="utf-8") as f:
                raw_data = json.load(f)

            language_data = [LanguageListItem(**item) for item in raw_data]
            supported_locales = {item.code for item in language_data}
            suggested_locale = load_suggested_locale(supported_locales)
            language_data.sort(
                key=lambda item: language_sort_key(
                    item.code, item.name, suggested_locale
                )
            )
            self._rank = {item.code: rank for rank, item in enumerate(language_data)}
            for item in language_data:
                self._add_language(item)
            GLib.idle_add(self._post_load_setup)
            # Save for later precache when voice preview is enabled
            self._language_data = language_data
            if suggested_locale is None:
                self._watch_for_suggestion(supported_locales)

        except (FileNotFoundError, json.JSONDecodeError) as e:
            logger.error(f"Error loading languages: {e}")
            self.set_child(Gtk.Label(label=_("Could not load language data.")))

        return GLib.SOURCE_REMOVE

    def _init_speech_state(self):
        self._espeak_proc = None
        self._speak_timeout_id = 0
        self._tts_gen = 0
        self._voice_preview_enabled = (
            False  # The wizard's own voice, used only without Orca
        )
        # speech-dispatcher client for fast cancel (avoids subprocess overhead)
        self._spd_client = None
        self._spd_scope_all = None
        self._speechd_connection_attempted = False

    def _add_language(self, item):
        child = LanguageChild(item)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda *_args: self._on_child_focused(child))
        child.add_controller(focus)
        self._children.append(child)
        self.flow_box.append(child)

    def _on_child_focused(self, child):
        # Before the screen reader asks for it, which happens later in the loop
        screen_reader.follow_language(child.item.code)
        # Tab moves the focus alone; Enter must choose what was just read
        self.flow_box.select_child(child)

    def _selected_child(self):
        selected = self.flow_box.get_selected_children()
        return selected[0] if selected else None

    def _move_focus(self, keyval) -> bool:
        """Arrow, page, Home and End keys over the rows the search left visible.

        FlowBox only moves from a cursor it set itself, not from a row that
        was given the focus, which is how this page starts and follows a search.
        """
        current = self.flow_box.get_focus_child()
        visible = self._visible_children()
        if current not in visible:
            return False
        position = visible.index(current)
        columns = self.flow_box.get_max_children_per_line()
        target = {
            Gdk.KEY_Left: position - 1,
            Gdk.KEY_Right: position + 1,
            Gdk.KEY_Up: position - columns,
            Gdk.KEY_Down: position + columns,
            Gdk.KEY_Page_Up: max(position - columns * _PAGE_ROWS, 0),
            Gdk.KEY_Page_Down: min(position + columns * _PAGE_ROWS, len(visible) - 1),
            Gdk.KEY_Home: 0,
            Gdk.KEY_End: len(visible) - 1,
        }[keyval]
        if 0 <= target < len(visible):
            visible[target].grab_focus()
        # At an edge the focus stays, instead of leaving the list
        return True

    def _visible_children(self):
        shown = [c for c in self._children if self._filter_func(c.item)]
        return sorted(shown, key=lambda child: self._rank[child.item.code])

    def _connect_speechd(self):
        if self._speechd_connection_attempted:
            return
        self._speechd_connection_attempted = True
        try:
            import speechd

            self._spd_client = speechd.SSIPClient("biglinux-wizard")
            self._spd_scope_all = speechd.Scope.ALL
        except Exception:
            pass

    def enable_voice_preview(self):
        """Enable TTS voice preview and start WAV precache."""
        self._connect_speechd()
        self._voice_preview_enabled = True
        if hasattr(self, "_language_data") and self._language_data:
            self._start_kokoro_precache(self._language_data)

    def _cancel_speechd(self):
        """Cancel ALL speech-dispatcher clients (including ORCA) instantly."""
        if self._spd_client and self._spd_scope_all:
            try:
                self._spd_client.cancel(scope=self._spd_scope_all)
            except Exception:
                pass

    def _on_selection_changed(  # noqa: C901 - coordinates cancellable TTS backends
        self, _flow_box
    ):
        """Without Orca, speak the selected language with the wizard's own voice."""
        # Cancel any pending delayed speak
        if self._speak_timeout_id > 0:
            GLib.source_remove(self._speak_timeout_id)
            self._speak_timeout_id = 0
        # Kill any ongoing TTS process. Terminating is not enough: without a
        # wait the child stays a zombie, and hovering the language list leaves
        # one behind per language.
        if self._espeak_proc and self._espeak_proc.poll() is None:
            self._espeak_proc.terminate()
            try:
                self._espeak_proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._espeak_proc.kill()
                self._espeak_proc.wait()
        self._espeak_proc = None
        self._tts_gen += 1
        child = self._selected_child()
        if child is None:
            return
        item = child.item
        # Always update the global speak voice for other screens
        engine, voice, lang_code = voice_config_for_locale(item.code)
        if engine == "kokoro":
            set_speak_voice(voice, lang_code)
        # Orca reads the row itself; two voices at once are unintelligible
        if not self._voice_preview_enabled or screen_reader.active():
            return
        self._cancel_speechd()
        # Build text to speak
        text = item.heading
        kokoro = _HAS_KOKO and not accessibility.KOKORO_CRASHED.is_set()
        if engine == "kokoro" and kokoro:
            cache_key = f"{voice}:{lang_code}:{text}"
            with _KOKORO_CACHE_LOCK:
                cached_wav = _KOKORO_WAV_CACHE.get(cache_key)
            if cached_wav and os.path.isfile(cached_wav):
                # Kokoro WAV is cached — play it instantly
                self._speak_timeout_id = GLib.timeout_add(
                    50, self._play_wav, cached_wav
                )
            else:
                # Not cached yet — generate in background and play when ready
                gen = self._tts_gen
                threading.Thread(
                    target=self._kokoro_generate_and_play,
                    args=(voice, lang_code, text, cache_key, gen),
                    daemon=True,
                ).start()
        else:
            espeak_voice = lang_code if engine == "kokoro" else voice
            if not espeak_voice:
                espeak_voice = item.code.replace("_", "-")
            self._speak_timeout_id = GLib.timeout_add(
                50, self._do_espeak, espeak_voice, text
            )

    def _do_espeak(self, voice, text):
        """Speak with espeak-ng in native voice."""
        self._speak_timeout_id = 0
        self._cancel_speechd()
        try:
            self._espeak_proc = subprocess.Popen(
                ["espeak-ng", "-v", voice, "--", text],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            logger.debug("espeak-ng not found")
        return GLib.SOURCE_REMOVE

    def _play_wav(self, wav_path):
        """Play a cached WAV file instantly."""
        self._speak_timeout_id = 0
        self._cancel_speechd()
        try:
            self._espeak_proc = subprocess.Popen(
                ["pw-play", wav_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            pass
        return GLib.SOURCE_REMOVE

    def _kokoro_generate(self, voice, lang_code, text, cache_key):
        """Background: generate WAV with koko and cache it (does not play)."""
        with _KOKORO_CACHE_CONDITION:
            while cache_key in _KOKORO_GENERATING:
                _KOKORO_CACHE_CONDITION.wait()
            if cache_key in _KOKORO_WAV_CACHE:
                return
            _KOKORO_GENERATING.add(cache_key)
        tmpwav = None
        try:
            fd, tmpwav = tempfile.mkstemp(
                prefix="voice-", suffix=".wav", dir=_KOKORO_CACHE_DIRECTORY.name
            )
            os.close(fd)
            proc = subprocess.run(
                _kokoro_command(voice, lang_code, text, tmpwav),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            if proc.returncode < 0:
                accessibility.KOKORO_CRASHED.set()
            if (
                proc.returncode == 0
                and os.path.isfile(tmpwav)
                and os.path.getsize(tmpwav) > 0
            ):
                with _KOKORO_CACHE_LOCK:
                    _KOKORO_WAV_CACHE[cache_key] = tmpwav
                    tmpwav = None
            else:
                logger.warning("Kokoro could not generate a voice preview")
        except (OSError, subprocess.SubprocessError):
            logger.warning("Kokoro voice preview generation failed")
        finally:
            if tmpwav:
                try:
                    os.unlink(tmpwav)
                except FileNotFoundError:
                    pass
            with _KOKORO_CACHE_CONDITION:
                _KOKORO_GENERATING.discard(cache_key)
                _KOKORO_CACHE_CONDITION.notify_all()

    def _kokoro_generate_and_play(self, voice, lang_code, text, cache_key, gen):
        """Background: generate WAV with koko, cache it, and play if still current."""
        self._kokoro_generate(voice, lang_code, text, cache_key)
        with _KOKORO_CACHE_LOCK:
            cached_wav = _KOKORO_WAV_CACHE.get(cache_key)
        if self._tts_gen != gen:
            return
        if cached_wav:
            GLib.idle_add(self._play_wav, cached_wav)
        else:
            GLib.idle_add(self._do_espeak, lang_code, text)

    def _start_kokoro_precache(self, language_data):
        """Launch background pre-generation of Kokoro WAVs for all supported locales."""
        if not _HAS_KOKO:
            return
        # Build list of (voice, lang_code, text, cache_key) — thread-safe, no GObjects
        tasks = []
        favorites = {"en_US": 0, "pt_BR": 1, "es_ES": 2}
        for item in language_data:
            engine, voice, lang_code = voice_config_for_locale(item.code)
            if engine != "kokoro":
                continue
            text = item.heading
            cache_key = f"{voice}:{lang_code}:{text}"
            priority = favorites.get(item.code, 999)
            tasks.append((priority, voice, lang_code, text, cache_key))
        tasks.sort(key=lambda t: t[0])
        threading.Thread(
            target=self._precache_worker, args=(tasks,), daemon=True
        ).start()

    def _precache_worker(self, tasks):
        """Background: sequentially generate Kokoro WAVs, favorites first."""
        for _priority, voice, lang_code, text, cache_key in tasks:
            if accessibility.KOKORO_CRASHED.is_set():
                return
            with _KOKORO_CACHE_LOCK:
                if cache_key in _KOKORO_WAV_CACHE:
                    continue
            self._kokoro_generate(voice, lang_code, text, cache_key)

    def _watch_for_suggestion(self, supported_locales):
        # The boot probe waits up to several seconds for the network to ask
        # GeoIP, so the wizard often opens before it has an answer. The
        # directory exists while the probe runs; watching it costs nothing
        # until the result is written.
        if not SUGGESTION_PATH.parent.is_dir():
            return
        try:
            monitor = Gio.File.new_for_path(
                str(SUGGESTION_PATH.parent)
            ).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        except GLib.Error as error:
            logger.warning(f"Cannot watch for the language suggestion: {error}")
            return
        monitor.connect(
            "changed",
            lambda *_args: self._apply_late_suggestion(supported_locales),
        )
        self._suggestion_monitor = monitor
        # The result may have landed between the first read and the watch.
        self._apply_late_suggestion(supported_locales)

    def _stop_watching_suggestion(self):
        if self._suggestion_monitor is not None:
            self._suggestion_monitor.cancel()
            self._suggestion_monitor = None

    def _apply_late_suggestion(self, supported_locales):
        suggested_locale = load_suggested_locale(supported_locales)
        if suggested_locale is None:
            return
        self._stop_watching_suggestion()
        # Moving the list under someone who already searched or picked another
        # language would take their choice away; the suggestion only replaces
        # the untouched default.
        selected = self._selected_child()
        if self.search_entry.get_text() or (
            selected is not None and self._rank[selected.item.code] != 0
        ):
            return
        language_data = sorted(
            self._language_data,
            key=lambda item: language_sort_key(item.code, item.name, suggested_locale),
        )
        self._language_data = language_data
        self._rank = {item.code: rank for rank, item in enumerate(language_data)}
        self.flow_box.invalidate_sort()
        had_focus = self.flow_box.get_focus_child() is not None
        self._select_first_item_after_filter(focus=had_focus)

    def _activate_item(self, item):
        if not item:
            return
        self._stop_watching_suggestion()
        params = parse_qs(urlparse(item.url).query)
        params_flat = {k: v[0] for k, v in params.items()}
        self.sig_language_selected.emit(  # type: ignore[arg-type]
            LanguageSelection(code=item.code, name=item.name, url_params=params_flat)
        )

    def _on_search_changed(self, entry):
        if self.filter_timeout_id > 0:
            GLib.source_remove(self.filter_timeout_id)
        self.filter_timeout_id = GLib.timeout_add(50, self._trigger_filter_update)

    def _trigger_filter_update(self):
        self.flow_box.invalidate_filter()
        count = len(self._visible_children())
        # Focus moves too, so the first match is what gets read
        GLib.idle_add(self._select_first_item_after_filter, True)
        # Announce results count for screen readers
        GLib.idle_add(lambda c=count: announce(self, _("%d results") % c))
        self.filter_timeout_id = 0
        return GLib.SOURCE_REMOVE

    def _select_first_item_after_filter(self, focus=False):
        visible = self._visible_children()
        if visible:
            self.flow_box.select_child(visible[0])
            if focus and self.get_mapped():
                visible[0].grab_focus()
        return GLib.SOURCE_REMOVE

    def _post_load_setup(self):
        self._select_first_item_after_filter()
        # Another page may be in front, and would lose the keyboard to this one.
        if self.get_mapped():
            self._focus_selected_item()

    def _focus_selected_item(self):
        # Another page may have been shown since this callback was queued.
        if not self.get_mapped():
            return GLib.SOURCE_REMOVE
        child = self._selected_child()
        if child is not None:
            child.grab_focus()
        return GLib.SOURCE_REMOVE

    def _filter_func(self, item):
        query = normalize_string(self.search_entry.get_text())
        if not query:
            return True
        return (
            query in item.normalized_name
            or query in item.normalized_name_orig
            or query in item.normalized_country
        )

    def handle_global_key_press(self, keyval):
        if keyval in (
            Gdk.KEY_Left,
            Gdk.KEY_Right,
            Gdk.KEY_Up,
            Gdk.KEY_Down,
            Gdk.KEY_Page_Up,
            Gdk.KEY_Page_Down,
            Gdk.KEY_Home,
            Gdk.KEY_End,
        ):
            return self._move_focus(keyval)
        if keyval == Gdk.KEY_Return or keyval == Gdk.KEY_KP_Enter:
            child = self._selected_child()
            if child is not None and child in self._visible_children():
                self._activate_item(child.item)
                return True
        elif keyval == Gdk.KEY_BackSpace:
            current_text = self.search_entry.get_text()
            if current_text:
                self.search_entry.set_text(current_text[:-1])
                self._on_search_changed(self.search_entry)
                return True
        else:
            char = Gdk.keyval_to_unicode(keyval)
            if char and char >= 32:
                self.search_entry.set_text(self.search_entry.get_text() + chr(char))
                self._on_search_changed(self.search_entry)
                return True
        return False
