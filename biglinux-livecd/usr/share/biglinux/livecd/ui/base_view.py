# ui/base_view.py

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from accessibility import is_accessibility_enabled, speak
from gi.repository import Adw, Gdk, GLib, GObject, Gtk
from logging_config import get_logger
from services import SystemService

logger = get_logger()


class ItemFlowBoxChild(Gtk.FlowBoxChild):
    """Flow-box child carrying the domain item represented by the row."""

    item_data: GObject.Object


class BaseItemView(Adw.Bin):
    __gtype_name__ = "BaseItemView"

    def __init__(self, system_service: SystemService, **kwargs):
        super().__init__(**kwargs)
        self.system_service = system_service
        self.set_vexpand(True)
        self.items_loaded = False
        self.items_loading = False

        self.set_child(self._build_ui())
        self.connect("map", self._on_map)

    def _on_map(self, *args):
        """Load items only when the view is first mapped (made visible)."""
        if not self.items_loaded and not self.items_loading:
            self.load_items()
        self.grab_focus()
        # Suppress selection-changed speak during initial selection
        self._suppress_speak = True
        GLib.idle_add(self._select_first_and_announce)

    def _build_ui(self):
        scrolled_window = Gtk.ScrolledWindow(
            vexpand=True,
            hexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )

        # This box will contain all scrollable content
        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.main_box.set_margin_top(24)
        self.main_box.set_margin_bottom(24)
        self.main_box.set_margin_start(24)
        self.main_box.set_margin_end(24)
        scrolled_window.set_child(self.main_box)

        self.title_label = Gtk.Label(label=self.get_title(), halign=Gtk.Align.CENTER)
        self.title_label.add_css_class("title-2")
        self.main_box.append(self.title_label)

        # This container centers the FlowBox vertically within the available space.
        centering_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, vexpand=True, valign=Gtk.Align.FILL
        )
        self.main_box.append(centering_box)

        self.clamp = Adw.Clamp(maximum_size=self.get_clamp_width())
        self.clamp.set_halign(Gtk.Align.CENTER)
        centering_box.append(self.clamp)

        self.flow_box = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            activate_on_single_click=True,
            max_children_per_line=self.get_max_columns(),
            min_children_per_line=self.get_min_columns(),
            homogeneous=True,
            column_spacing=12,
            row_spacing=12,
            hexpand=True,
            vexpand=True,
            valign=Gtk.Align.CENTER,
        )
        self.flow_box.set_can_focus(True)
        self.flow_box.set_halign(Gtk.Align.CENTER)
        self.flow_box.update_property(
            [Gtk.AccessibleProperty.LABEL], [self.get_title()]
        )

        self.flow_box.connect("child-activated", self._on_child_activated)
        self.flow_box.connect("activate-cursor-child", self._on_activate_cursor_child)
        self.flow_box.connect("selected-children-changed", self._on_selection_changed)

        key_controller = Gtk.EventControllerKey.new()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.flow_box.add_controller(key_controller)

        flow_motion_controller = Gtk.EventControllerMotion.new()
        flow_motion_controller.connect("leave", self._on_flow_leave)
        self.flow_box.add_controller(flow_motion_controller)

        self.clamp.set_child(self.flow_box)

        return scrolled_window

    def _retranslate_ui(self):
        """Updates the view's title to the current language."""
        if hasattr(self, "title_label"):
            self.title_label.set_label(self.get_title())
        if hasattr(self, "flow_box"):
            self.flow_box.update_property(
                [Gtk.AccessibleProperty.LABEL], [self.get_title()]
            )

    def load_items(self):
        if self.items_loaded or self.items_loading:
            return
        self.items_loading = True
        threading.Thread(target=self._load_items, daemon=True).start()

    def _load_items(self) -> None:
        try:
            items = self.get_items()
        except Exception as error:
            GLib.idle_add(self._finish_loading_error, error)
            return
        GLib.idle_add(self._populate_items, items)

    def _finish_loading_error(self, error: Exception) -> bool:
        self.items_loading = False
        logger.error("Could not load selection items: %s", error)
        return GLib.SOURCE_REMOVE

    def _populate_items(self, items: list) -> bool:
        self.items_loading = False
        self.items_loaded = True
        if not items:
            self.emit_signal("default")
            return GLib.SOURCE_REMOVE

        for name in items:
            item_obj = self.create_item_gobject(name)
            child_widget = self.create_item_widget(item_obj)

            flow_child = ItemFlowBoxChild()
            flow_child.set_child(child_widget)
            flow_child.set_can_focus(True)
            flow_child.item_data = item_obj

            # Accessible label for screen readers
            item_label = self.spoken_name(item_obj)
            flow_child.update_property([Gtk.AccessibleProperty.LABEL], [item_label])

            # Hover-to-select functionality
            item_motion_controller = Gtk.EventControllerMotion.new()
            item_motion_controller.connect("enter", self._on_item_enter, flow_child)
            flow_child.add_controller(item_motion_controller)

            self.flow_box.append(flow_child)

        GLib.idle_add(self._select_first_item)
        return GLib.SOURCE_REMOVE

    def grab_focus(self):
        self.flow_box.grab_focus()

    def _select_first_item(self):
        first_child = self.flow_box.get_first_child()
        if isinstance(first_child, Gtk.FlowBoxChild):
            self.flow_box.select_child(first_child)
            self.grab_focus()
        return GLib.SOURCE_REMOVE

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Return or keyval == Gdk.KEY_KP_Enter:
            selected = self.flow_box.get_selected_children()
            if selected:
                self._on_child_activated(self.flow_box, selected[0])
                return True
        return False

    def _on_child_activated(self, flow_box, child):
        if isinstance(child, ItemFlowBoxChild):
            item_name = str(getattr(child.item_data, "name", ""))
            logger.info(
                f"BaseItemView: child activated - emitting signal for: {item_name}"
            )
            self.emit_signal(item_name)
        else:
            logger.warning("BaseItemView: child activated but no item_data found")

    def _on_flow_leave(self, controller, *args):
        self.flow_box.unselect_all()

    def _on_item_enter(self, controller, x, _y, flow_child):
        self.flow_box.select_child(flow_child)

    def _on_selection_changed(self, flow_box):
        """Speak the selected item name when selection changes (mouse or keyboard)."""
        # Preloaded pages select their first item while hidden
        if getattr(self, "_suppress_speak", False) or not self.get_mapped():
            return
        selected = flow_box.get_selected_children()
        if selected and is_accessibility_enabled():
            child = selected[0]
            if isinstance(child, ItemFlowBoxChild):
                speak(self.spoken_name(child.item_data))

    def _select_first_and_announce(self):
        """Select first item and announce page title (without race condition)."""
        first_child = self.flow_box.get_first_child()
        if isinstance(first_child, Gtk.FlowBoxChild):
            self.flow_box.select_child(first_child)
            self.grab_focus()
        self._suppress_speak = False
        if is_accessibility_enabled():
            text = self.get_title() or ""
            if text:
                speak(text)
        return GLib.SOURCE_REMOVE

    def _on_activate_cursor_child(self, flow_box):
        selected = flow_box.get_selected_children()
        if selected:
            self._on_child_activated(flow_box, selected[0])

    def spoken_name(self, item: GObject.Object) -> str:
        """The name a screen reader says for an item."""
        return str(getattr(item, "display_name", None) or getattr(item, "name", ""))

    def get_title(self) -> str:
        raise NotImplementedError

    def get_items(self) -> list:
        raise NotImplementedError

    def create_item_gobject(self, name: str) -> GObject.Object:
        raise NotImplementedError

    def create_item_widget(self, item: GObject.Object):
        raise NotImplementedError

    def emit_signal(self, name: str):
        raise NotImplementedError

    def get_clamp_width(self) -> int:
        return 1600

    def get_max_columns(self) -> int:
        return 3

    def get_min_columns(self) -> int:
        return 3
