import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from accessibility import announce, is_accessibility_enabled, speak
from gi.repository import Adw, GLib, GObject, Gtk
from translations import _


class PreviousSetupView(Adw.Bin):
    """Asks whether to reuse the choices persistent media kept from a past boot.

    Choices saved by another ISO build may not fit this one, so setting up
    again is the recommended answer then, and the system layers older builds
    left on the drive can be removed.
    """

    __gtype_name__ = "PreviousSetupView"

    # True reuses the saved choices, False runs the wizard.
    sig_setup_chosen = GObject.Signal("setup-chosen", arg_types=[bool])

    def __init__(
        self, same_build: bool, old_layers: list[str], system_service, **kwargs
    ):
        super().__init__(**kwargs)
        title, description = self._texts(same_build)
        page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            valign=Gtk.Align.CENTER,
            margin_start=24,
            margin_end=24,
        )
        for widget in self._heading(title, description):
            page.append(widget)
        # Asked only once the ISO changed: the same build keeps using its layer.
        # Unchecked, since another edition on the same drive keeps its own.
        self.cleanup_check: Gtk.CheckButton | None = None
        if old_layers and not same_build:
            self.cleanup_check = Gtk.CheckButton(
                label=_("Delete the system data of earlier versions"),
                halign=Gtk.Align.CENTER,
            )
            self.cleanup_check.connect("notify::has-focus", self._on_check_spoken)
            self.cleanup_check.connect("notify::active", self._on_check_spoken)
            page.append(self.cleanup_check)
            threading.Thread(
                target=self._measure_layers,
                args=(system_service, old_layers),
                daemon=True,
            ).start()
        buttons, self._recommended = self._buttons(same_build)
        page.append(buttons)
        self.set_child(page)
        self._message = f"{title}. {description}"
        # A screen reader turned on now missed the announcement: it reads the
        # question with the focused answer
        self._recommended.update_property(
            [Gtk.AccessibleProperty.DESCRIPTION], [self._message]
        )
        self.connect("map", self._on_map)

    @staticmethod
    def _texts(same_build: bool) -> tuple[str, str]:
        if same_build:
            return _("Use your previous setup?"), _(
                "This drive kept the language, keyboard and appearance "
                "chosen in an earlier session."
            )
        return _("This drive was set up with another version"), _(
            "The language, keyboard and appearance kept on this drive were "
            "chosen in a different version of the system. Setting up again "
            "is recommended, so everything is applied to this version."
        )

    @staticmethod
    def _heading(title: str, description: str) -> list[Gtk.Widget]:
        # The drive icon of the BigLinux theme is an eject symbol.
        icon = Gtk.Image(
            icon_name="user-home-symbolic",
            pixel_size=96,
            accessible_role=Gtk.AccessibleRole.PRESENTATION,
        )
        icon.add_css_class("dim-label")
        title_label = Gtk.Label(
            label=title,
            wrap=True,
            justify=Gtk.Justification.CENTER,
            accessible_role=Gtk.AccessibleRole.HEADING,
        )
        title_label.add_css_class("title-2")
        description_label = Adw.Clamp(
            maximum_size=600,
            child=Gtk.Label(
                label=description, wrap=True, justify=Gtk.Justification.CENTER
            ),
        )
        return [icon, title_label, description_label]

    def _buttons(self, same_build: bool) -> tuple[Gtk.Box, Gtk.Button]:
        """The two answers, the recommended one first and highlighted."""
        reuse_button = Gtk.Button(label=_("Use Previous Setup"))
        reuse_button.connect("clicked", self._on_answer, True)
        redo_button = Gtk.Button(label=_("Set Up Again"))
        redo_button.connect("clicked", self._on_answer, False)
        recommended, other = (
            (reuse_button, redo_button) if same_build else (redo_button, reuse_button)
        )
        recommended.add_css_class("suggested-action")
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=12)
        for button in (recommended, other):
            button.add_css_class("pill")
            button.connect("notify::has-focus", self._on_button_focus)
            buttons.append(button)
        return buttons, recommended

    def _on_answer(self, _button: Gtk.Button, reuse: bool) -> None:
        # A second click would restore or delete twice.
        self.set_sensitive(False)
        self.emit("setup-chosen", reuse)

    def _on_button_focus(self, button: Gtk.Button, _param) -> None:
        if button.has_focus() and is_accessibility_enabled():
            speak(button.get_label() or "")

    def _on_check_spoken(self, check: Gtk.CheckButton, _param) -> None:
        if check.has_focus() and is_accessibility_enabled():
            state = _("enabled") if check.get_active() else _("disabled")
            speak(f"{check.get_label()}, {state}")

    def speak_page(self) -> None:
        """Speak the question and the focused answer, for the wizard's voice."""
        speak(f"{self._message}. {self._recommended.get_label()}")

    def delete_old_layers(self) -> bool:
        return self.cleanup_check is not None and self.cleanup_check.get_active()

    def _measure_layers(self, system_service, layers: list[str]) -> None:
        size = system_service.system_layers_size(layers)
        if size is not None:
            GLib.idle_add(self._show_layers_size, size)

    def _show_layers_size(self, size: int) -> bool:
        if self.cleanup_check is not None:
            self.cleanup_check.set_label(
                _("Delete the system data of earlier versions (%s)")
                % GLib.format_size(size)
            )
        return GLib.SOURCE_REMOVE

    def _on_map(self, *_args) -> None:
        # Deferred: switching pages moves the focus after this page maps.
        GLib.idle_add(self._focus_recommended)
        announce(self, self._message, assertive=True)

    def _focus_recommended(self) -> bool:
        self._recommended.grab_focus()
        return GLib.SOURCE_REMOVE
