import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import json
import os
import subprocess
import tempfile
import threading
import unicodedata
from typing import Any
from urllib.parse import parse_qs, urlparse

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
    return ("espeak", "en", "en")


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

    def __init__(self, url, name, nameOrig, flag, code):
        super().__init__()
        self.url = url
        self.name = name
        self.name_orig = nameOrig
        self.code = code

        # This logic works for any path, including /usr/share/circle-flags-svg/br.svg
        self.flag_icon_name = os.path.splitext(os.path.basename(flag))[0]

        # Normalization is done on-the-fly, which is fast enough for this dataset.
        self.normalized_name = normalize_string(name)
        self.normalized_name_orig = normalize_string(nameOrig)


class LanguageRow(Gtk.Box):
    """Typed widget references owned by a recycled language row."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.flag = Gtk.Image()
        self.name_label = Gtk.Label()
        self.orig_label = Gtk.Label()
        # The row outlives the language shown in it: GridView recycles rows as
        # the list scrolls or is filtered. The click handler reads this rather
        # than closing over whichever item happened to be bound at the time.
        self.item: LanguageListItem | None = None


class LanguageView(Adw.Bin):
    __gtype_name__ = "LanguageView"
    sig_language_selected = GObject.Signal(
        "language-selected",
        arg_types=[GObject.TYPE_PYOBJECT],  # type: ignore[list-item]
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.set_vexpand(True)
        self._store = Gio.ListStore(item_type=LanguageListItem)
        self.filter_timeout_id = 0
        self._suggestion_monitor: Gio.FileMonitor | None = None

        self.set_child(self._build_ui())
        # Deferred: switching pages moves the focus after this page maps.
        self.connect("map", lambda *_args: GLib.idle_add(self._focus_selected_item))
        GLib.idle_add(self._load_languages)

    def _build_ui(self):
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        search_clamp = Adw.Clamp(maximum_size=400, margin_top=45, margin_bottom=10)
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

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_factory_setup)
        factory.connect("bind", self._on_factory_bind)

        self.grid_view = Gtk.GridView(
            model=self._create_filtered_model(),
            factory=factory,
            max_columns=3,
            min_columns=3,
        )
        self.grid_view.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Search for a language...")],
        )
        self.grid_view.connect("activate", self._on_grid_view_activate)
        grid_clamp.set_child(self.grid_view)

        return root_box

    def _retranslate_ui(self):
        """Updates translatable text within the language view."""
        self.search_entry.set_placeholder_text(_("Search for a language..."))
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Search for a language...")]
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
            self._store.splice(0, 0, language_data)
            GLib.idle_add(self._post_load_setup)
            # Save for later precache when voice preview is enabled
            self._language_data = language_data
            if suggested_locale is None:
                self._watch_for_suggestion(supported_locales)

        except (FileNotFoundError, json.JSONDecodeError) as e:
            logger.error(f"Error loading languages: {e}")
            self.set_child(Gtk.Label(label=_("Could not load language data.")))

        return GLib.SOURCE_REMOVE

    def _create_filtered_model(self):
        self.filter = Gtk.CustomFilter.new(self._filter_func, None)
        self.filter_model = Gtk.FilterListModel(model=self._store, filter=self.filter)
        self.selection_model = Gtk.SingleSelection(model=self.filter_model)
        self.selection_model.connect("selection-changed", self._on_selection_changed)
        self._espeak_proc = None
        self._speak_timeout_id = 0
        self._tts_gen = 0
        self._voice_preview_enabled = (
            False  # TTS off by default; Super+Alt+S enables it
        )
        # speech-dispatcher client for fast cancel (avoids subprocess overhead)
        self._spd_client = None
        self._spd_scope_all = None
        self._speechd_connection_attempted = False

        return self.selection_model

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

    def _cancel_orca(self):
        """Cancel ALL speech-dispatcher clients (including ORCA) instantly."""
        if self._spd_client and self._spd_scope_all:
            try:
                self._spd_client.cancel(scope=self._spd_scope_all)
            except Exception:
                pass

    def _on_selection_changed(  # noqa: C901 - coordinates cancellable TTS backends
        self, selection_model, position, _n_items
    ):
        """Speak the selected language name using Kokoro TTS or espeak-ng fallback."""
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
        # Always update the global speak voice for other screens
        selected = selection_model.get_selected()
        if selected != Gtk.INVALID_LIST_POSITION:
            item = selection_model.get_item(selected)
            if item:
                engine, voice, lang_code = voice_config_for_locale(item.code)
                if engine == "kokoro":
                    set_speak_voice(voice, lang_code)
        # Voice preview is off by default until user activates accessibility
        if not self._voice_preview_enabled:
            return
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        item = selection_model.get_item(selected)
        if not item:
            return
        # Cancel ORCA speech for ALL languages
        self._cancel_orca()
        # Build text to speak
        parts = item.name.split(" - ", 1)
        country = parts[1] if len(parts) > 1 else ""
        native_name = _NATIVE_LANG_NAMES.get(item.code[:2], item.name_orig)
        text = f"{native_name}, {country}" if country else native_name
        # voice and lang_code already set above
        if engine == "kokoro" and _HAS_KOKO:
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
        self._cancel_orca()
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
        self._cancel_orca()
        try:
            self._espeak_proc = subprocess.Popen(
                ["paplay", wav_path],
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
        if cached_wav and self._tts_gen == gen:
            GLib.idle_add(self._play_wav, cached_wav)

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
            parts = item.name.split(" - ", 1)
            country = parts[1] if len(parts) > 1 else ""
            native_name = _NATIVE_LANG_NAMES.get(item.code[:2], item.name_orig)
            text = f"{native_name}, {country}" if country else native_name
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
        if self.search_entry.get_text() or self.selection_model.get_selected() not in (
            0,
            Gtk.INVALID_LIST_POSITION,
        ):
            return
        language_data = sorted(
            self._language_data,
            key=lambda item: language_sort_key(item.code, item.name, suggested_locale),
        )
        self._store.splice(0, self._store.get_n_items(), language_data)
        self._language_data = language_data
        self._select_first_item_after_filter()

    def _activate_item(self, item):
        if not item:
            return
        self._stop_watching_suggestion()
        params = parse_qs(urlparse(item.url).query)
        params_flat = {k: v[0] for k, v in params.items()}
        self.sig_language_selected.emit(  # type: ignore[arg-type]
            LanguageSelection(code=item.code, name=item.name, url_params=params_flat)
        )

    def _on_grid_view_activate(self, grid_view, position):
        selection_model = grid_view.get_model()
        item = selection_model.get_item(position)
        if item:
            self._activate_item(item)

    def _on_search_changed(self, entry):
        if self.filter_timeout_id > 0:
            GLib.source_remove(self.filter_timeout_id)
        self.filter_timeout_id = GLib.timeout_add(50, self._trigger_filter_update)

    def _trigger_filter_update(self):
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        GLib.idle_add(self._select_first_item_after_filter)
        # Announce results count for screen readers
        count = self.filter_model.get_n_items()
        GLib.idle_add(lambda c=count: announce(self, _("%d results") % c))
        self.filter_timeout_id = 0
        return GLib.SOURCE_REMOVE

    def _select_first_item_after_filter(self):
        if self.selection_model.get_n_items() > 0:
            self.selection_model.set_selected(0)

    def _post_load_setup(self):
        self._select_first_item_after_filter()
        # Another page may be in front, and would lose the keyboard to this one.
        if self.get_mapped():
            self._focus_selected_item()

    def _focus_selected_item(self):
        # Another page may have been shown since this callback was queued.
        if not self.get_mapped():
            return GLib.SOURCE_REMOVE
        selected = self.selection_model.get_selected()
        if selected != Gtk.INVALID_LIST_POSITION:
            self.grid_view.scroll_to(selected, Gtk.ListScrollFlags.FOCUS, None)
        self.grid_view.grab_focus()
        return GLib.SOURCE_REMOVE

    def _filter_func(self, item, _user_data):
        query = normalize_string(self.search_entry.get_text())
        if not query:
            return True
        return query in item.normalized_name or query in item.normalized_name_orig

    def _on_factory_setup(self, factory, list_item):
        root_box = LanguageRow(
            orientation=Gtk.Orientation.VERTICAL,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
            margin_top=0,
            margin_bottom=0,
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

        flag_widget = Gtk.Image(
            pixel_size=36,
            accessible_role=Gtk.AccessibleRole.PRESENTATION,
        )

        labels = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        name_label, orig_name_label = self._build_language_labels()
        labels.append(name_label)
        labels.append(orig_name_label)
        content_box.append(flag_widget)
        content_box.append(labels)
        root_box.append(content_box)
        root_box.flag = flag_widget
        root_box.name_label = name_label
        root_box.orig_label = orig_name_label
        # Once per row, not once per bind: a controller added on bind stays on
        # the recycled row, so after a little scrolling one click fired several
        # times, each for a language the row no longer showed.
        click_gesture = Gtk.GestureClick.new()
        click_gesture.connect("released", self._on_item_clicked)
        root_box.add_controller(click_gesture)
        list_item.set_child(root_box)
        try:
            root_box.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
        except Exception:
            pass

    @staticmethod
    def _build_language_labels() -> tuple[Gtk.Label, Gtk.Label]:
        name_label = Gtk.Label(
            halign=Gtk.Align.START,
            wrap=True,
            justify=Gtk.Justification.LEFT,
        )
        name_label.add_css_class("heading")
        orig_name_label = Gtk.Label(
            halign=Gtk.Align.START,
            wrap=True,
            justify=Gtk.Justification.LEFT,
            accessible_role=Gtk.AccessibleRole.PRESENTATION,
        )
        orig_name_label.add_css_class("caption")
        return name_label, orig_name_label

    def _on_factory_bind(self, factory, list_item):
        item = list_item.get_item()
        root_box = list_item.get_child()
        if not isinstance(item, LanguageListItem) or not isinstance(
            root_box, LanguageRow
        ):
            return

        # Build native name heading: e.g. "Português, Brazil" or "English, United States"
        parts = item.name.split(" - ", 1)
        country = parts[1] if len(parts) > 1 else ""
        native_name = _NATIVE_LANG_NAMES.get(item.code[:2], item.name_orig)
        heading_text = f"{native_name}, {country}" if country else native_name

        # Heading: visual text
        root_box.name_label.set_label(heading_text)
        # Caption: English name (PRESENTATION — ORCA doesn't read)
        root_box.orig_label.set_label(item.name)

        root_box.flag.set_from_icon_name(item.flag_icon_name)
        root_box.item = item

    def _on_item_clicked(self, gesture, n_press, _x, _y):
        if n_press != 1 or gesture.get_current_button() != Gdk.BUTTON_PRIMARY:
            return
        row = gesture.get_widget()
        if isinstance(row, LanguageRow) and row.item is not None:
            self._activate_item(row.item)

    def handle_global_key_press(self, keyval):
        if keyval == Gdk.KEY_Return or keyval == Gdk.KEY_KP_Enter:
            selection_model = self.selection_model
            if (
                selection_model
                and selection_model.get_selected() != Gtk.INVALID_LIST_POSITION
            ):
                item = selection_model.get_item(selection_model.get_selected())
                if item:
                    self._activate_item(item)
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
