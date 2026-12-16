# ui/theme_view.py

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import os

from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk, Pango
from logging_config import get_logger
from services import SystemService
from translations import _
from ui.base_view import BaseItemView

logger = get_logger()


class ThemeListItem(GObject.Object):
    """GObject wrapper for theme data."""

    __gtype_name__ = "ThemeListItem"

    def __init__(self, name, system_service: SystemService):
        super().__init__()
        self.name = name
        self.image_path = system_service.get_theme_image_path(name)


class ThemeView(BaseItemView):
    __gtype_name__ = "ThemeView"
    sig_theme_selected = GObject.Signal("theme-selected", arg_types=[str])

    def __init__(
        self,
        system_service: SystemService,
        simplified_mode: bool = False,
        **kwargs,
    ):
        self.simplified_mode = simplified_mode

        # Call the parent's __init__ which will build the UI
        super().__init__(system_service=system_service, **kwargs)

    def _build_ui(self):
        # Get the base UI from the parent class (a ScrolledWindow with a content box)
        root_widget = super()._build_ui()

        # The parent _build_ui created self.main_box and self.flow_box.
        # We can now modify them or add other widgets to the main_box.
        if self.simplified_mode:
            # Simplified mode: larger cards, centered
            self.flow_box.set_max_children_per_line(2)
            self.flow_box.set_min_children_per_line(2)
            self.flow_box.set_column_spacing(24)
            self.flow_box.set_row_spacing(24)
            self.flow_box.set_vexpand(False)
            self.flow_box.set_halign(Gtk.Align.CENTER)
            self.flow_box.set_valign(Gtk.Align.CENTER)
        else:
            # Full mode: many small cards
            self.flow_box.set_max_children_per_line(8)
            self.flow_box.set_min_children_per_line(4)
            self.flow_box.set_column_spacing(0)
            self.flow_box.set_row_spacing(12)
            self.flow_box.set_vexpand(True)
            self.flow_box.set_valign(Gtk.Align.CENTER)
            # By default the clamp starts narrowing its child far below the
            # maximum, which kept the previews small on common screens.
            self.clamp.set_tightening_threshold(self.get_clamp_width())

        return root_widget

    # --- Implementation of BaseItemView abstract methods ---

    def get_title(self) -> str:
        if self.simplified_mode:
            return _("Choose a Theme Style")
        return _("Choose a System Theme")

    def get_items(self) -> list:
        if self.simplified_mode:
            return ["light", "dark"]
        return self.system_service.get_available_themes()

    def spoken_name(self, item: GObject.Object) -> str:
        name = getattr(item, "name", "")
        if self.simplified_mode:
            return _("Dark Theme") if name == "dark" else _("Light Theme")
        return self._theme_title(name)

    @staticmethod
    def _theme_title(name: str) -> str:
        return name.replace("-", " ").title().replace("Biglinux", "BigLinux")

    def create_item_gobject(self, name: str) -> GObject.Object:
        return ThemeListItem(name, self.system_service)

    def emit_signal(self, name: str):
        self.sig_theme_selected.emit(name)  # type: ignore[arg-type]

    def create_item_widget(self, item: GObject.Object):
        if not isinstance(item, ThemeListItem):
            raise TypeError("ThemeView requires a ThemeListItem")
        if self.simplified_mode:
            return self._create_simple_theme_widget(item)
        return self._create_full_theme_widget(item)

    @staticmethod
    def _create_simple_theme_widget(item: ThemeListItem) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_can_focus(True)
        box.add_css_class("theme-card")
        box.set_size_request(300, 250)
        icon_name = "weather-clear-night" if item.name == "dark" else "weather-clear"
        label_text = _("Dark Theme") if item.name == "dark" else _("Light Theme")
        box.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
        icon_path = f"/usr/share/biglinux/livecd/assets/icons/{icon_name}.svg"
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_size(icon_path, 120, 120)
            icon = (
                Gtk.Image.new_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
                if pixbuf
                else Gtk.Image.new_from_icon_name(icon_name)
            )
        except GLib.Error:
            icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(120)
        icon.set_size_request(120, 120)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        icon.set_vexpand(True)
        box.append(icon)
        label = Gtk.Label(label=label_text, halign=Gtk.Align.CENTER)
        label.add_css_class("title-4")
        box.append(label)
        return box

    @staticmethod
    def _create_full_theme_widget(item: ThemeListItem) -> Gtk.Box:
        # Full mode: standard small theme cards
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_can_focus(True)

        outer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer_box.set_hexpand(True)
        outer_box.set_vexpand(True)

        try:
            cursor = Gdk.Cursor.new_from_name("pointer", None)
            outer_box.set_cursor(cursor)
        except Exception:
            pass

        if os.path.exists(item.image_path):
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file(item.image_path)
                picture = Gtk.Picture.new_for_pixbuf(pixbuf)
                picture.set_hexpand(True)
                picture.set_vexpand(True)
                picture.set_can_shrink(True)
                picture.set_halign(Gtk.Align.CENTER)
                picture.set_valign(Gtk.Align.CENTER)
                picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            except GLib.Error as e:
                logger.error(f"Error loading image {item.image_path}: {e}")
                picture = Gtk.Picture()
        else:
            picture = Gtk.Picture()

        outer_box.append(picture)
        box.append(outer_box)

        label = Gtk.Label()
        label.set_label(ThemeView._theme_title(item.name))
        label.set_halign(Gtk.Align.CENTER)
        label.set_margin_top(6)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(25)
        box.append(label)

        return box
