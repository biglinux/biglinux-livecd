# ui/desktop_view.py

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import os

from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk
from logging_config import get_logger
from services import SystemService
from translations import _
from ui.base_view import BaseItemView

logger = get_logger()


class DesktopListItem(GObject.Object):
    """GObject wrapper for desktop layout data."""

    __gtype_name__ = "DesktopListItem"

    def __init__(self, name, system_service: SystemService):
        super().__init__()
        self.name = name
        self.display_name = system_service.get_desktop_display_name(name)
        self.image_path = system_service.get_desktop_image_path(name)


class DesktopView(BaseItemView):
    __gtype_name__ = "DesktopView"
    sig_desktop_selected = GObject.Signal("desktop-selected", arg_types=[str])

    def get_title(self) -> str:
        return _("Choose a Desktop Layout")

    def get_items(self) -> list:
        return self.system_service.get_available_desktops()

    def spoken_name(self, item: GObject.Object) -> str:
        # Without a catalog the display name is the script's lowercase id
        name = super().spoken_name(item)
        return name.title() if name == getattr(item, "name", None) else name

    def create_item_gobject(self, name: str) -> GObject.Object:
        return DesktopListItem(name, self.system_service)

    def create_item_widget(self, item: GObject.Object):
        if not isinstance(item, DesktopListItem):
            raise TypeError("DesktopView requires a DesktopListItem")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_can_focus(True)
        # Accessible description for screen readers
        box.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Desktop Layout") + ": " + item.display_name],
        )
        try:
            cursor = Gdk.Cursor.new_from_name("pointer", None)
            box.set_cursor(cursor)
        except Exception:
            pass

        picture: Gtk.Widget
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
            picture = Gtk.Image.new_from_icon_name("image-missing-symbolic")

        box.append(picture)
        return box

    def emit_signal(self, name: str):
        self.sig_desktop_selected.emit(name)  # type: ignore[arg-type]
