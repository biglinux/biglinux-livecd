# ui/keyboard_view.py

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import os

from accessibility import is_accessibility_enabled, speak
from gi.repository import Adw, Gdk, GLib, GObject, Gtk
from translations import _, xkb_gettext
from xkb_names import layout_description

ASSETS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets"))


class LayoutFlowBoxChild(Gtk.FlowBoxChild):
    layout_data: dict[str, str]


class KeyboardView(Adw.Bin):
    __gtype_name__ = "KeyboardView"
    sig_keyboard_selected = GObject.Signal("keyboard-selected", arg_types=[str])

    def __init__(self, primary_layout: str, **kwargs):
        super().__init__(**kwargs)
        self.primary_layout = primary_layout

        self.set_vexpand(True)
        self.set_child(self._build_ui())
        self.load_layouts()
        self.connect("map", self._on_map)

    def _build_ui(self):
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root_box.set_margin_top(24)
        root_box.set_margin_bottom(24)
        root_box.set_margin_start(24)
        root_box.set_margin_end(24)

        self.title_label = Gtk.Label(
            label=_("Choose Your Keyboard Layout"), halign=Gtk.Align.CENTER
        )
        self.title_label.add_css_class("title-2")
        root_box.append(self.title_label)

        # Centered vertical box for keyboard selection and image
        center_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        center_box.set_vexpand(True)
        center_box.set_valign(Gtk.Align.CENTER)
        center_box.set_halign(Gtk.Align.CENTER)
        center_box.set_margin_bottom(70)  # Add space between title and buttons
        root_box.append(center_box)

        clamp = Adw.Clamp(maximum_size=800)
        clamp.set_halign(Gtk.Align.CENTER)
        center_box.append(clamp)

        self.flow_box = self._build_flow_box()
        clamp.set_child(self.flow_box)

        image_path = os.path.join(ASSETS_DIR, "keyboard.svg")
        if os.path.exists(image_path):
            from gi.repository import Gio

            image = Gtk.Picture.new_for_file(Gio.File.new_for_path(image_path))
            image.set_content_fit(Gtk.ContentFit.SCALE_DOWN)
            image.update_property(
                [Gtk.AccessibleProperty.LABEL], [_("Keyboard layout preview")]
            )
            self.preview_image = image
            center_box.append(image)
        return root_box

    def _build_flow_box(self) -> Gtk.FlowBox:
        flow_box = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.SINGLE,
            activate_on_single_click=True,
            max_children_per_line=2,
            min_children_per_line=2,
            homogeneous=True,
            column_spacing=12,
            row_spacing=12,
            hexpand=False,
            vexpand=False,
            margin_bottom=18,
        )
        flow_box.set_can_focus(True)
        flow_box.set_halign(Gtk.Align.CENTER)
        flow_box.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Choose Your Keyboard Layout")],
        )

        # Connect to FlowBox-level signals
        flow_box.connect("child-activated", self._on_child_activated)
        flow_box.connect("activate-cursor-child", self._on_activate_cursor_child)
        flow_box.connect("selected-children-changed", self._on_selection_changed)

        # Add key controller for Enter key handling
        key_controller = Gtk.EventControllerKey.new()
        key_controller.connect("key-pressed", self._on_key_pressed)
        flow_box.add_controller(key_controller)

        # Controller to clear selection when mouse leaves the entire flow box
        flow_motion_controller = Gtk.EventControllerMotion.new()
        flow_motion_controller.connect("leave", self._on_flow_leave)
        flow_box.add_controller(flow_motion_controller)
        return flow_box

    def _retranslate_ui(self):
        """Updates the view's title to the current language."""
        if hasattr(self, "title_label"):
            self.title_label.set_label(_("Choose Your Keyboard Layout"))
            self.flow_box.update_property(
                [Gtk.AccessibleProperty.LABEL], [_("Choose Your Keyboard Layout")]
            )
        if hasattr(self, "preview_image"):
            self.preview_image.update_property(
                [Gtk.AccessibleProperty.LABEL], [_("Keyboard layout preview")]
            )

    def load_layouts(self):
        # Clear existing children
        child = self.flow_box.get_first_child()
        while child:
            self.flow_box.remove(child)
            child = self.flow_box.get_first_child()

        # Determine layouts to show, avoiding duplicates.
        # The primary layout (e.g., 'br') comes first, followed by 'us' as an alternative.
        layouts = []
        if self.primary_layout:
            name = self._layout_name(self.primary_layout)
            layouts.append((name, self.primary_layout))

        if self.primary_layout != "us":
            layouts.append((self._layout_name("us"), "us"))

        # Create FlowBoxChild widgets for each layout
        for name, layout_id in layouts:
            child = self._create_layout_child(name, layout_id)
            self.flow_box.append(child)

        # Selection and announce are handled by _select_first_and_announce via _on_map

    @staticmethod
    def _layout_name(layout_id):
        """Readable, translated name of a layout; its code if unknown."""
        description = layout_description(layout_id)
        if not description:
            return layout_id.upper()
        name = xkb_gettext(description)
        # The default Brazilian layout is the one printed on ABNT2 keyboards
        return f"{name} \u00b7 ABNT2" if layout_id == "br" else name

    def _create_layout_child(self, name, layout_id):
        """Create a FlowBoxChild with a keyboard layout card."""
        flow_child = LayoutFlowBoxChild()
        # Speech reads the middle dot aloud, so it gets a comma instead
        spoken = name.replace(" \u00b7", ",")
        flow_child.layout_data = {"name": spoken, "layout_id": layout_id}

        # Accessible label for screen readers
        flow_child.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Keyboard layout: %s") % spoken],
        )

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.CENTER,
            css_classes=["keyboard-item-card"],
        )

        try:
            cursor = Gdk.Cursor.new_from_name("pointer", None)
            box.set_cursor(cursor)
        except Exception:
            pass

        # The card's min-height is taller than one line of text: the label
        # fills it so its yalign centers the text on the key.
        label = Gtk.Label(
            label=name,
            wrap=True,
            justify=Gtk.Justification.CENTER,
            max_width_chars=26,
            vexpand=True,
        )
        label.add_css_class("layout-name")
        box.append(label)

        flow_child.set_child(box)

        # Add motion controller for hover-to-select
        motion_controller = Gtk.EventControllerMotion.new()
        motion_controller.connect("enter", self._on_item_enter, flow_child)
        box.add_controller(motion_controller)

        # Gtk.GestureClick is not needed because the FlowBox has
        # activate_on_single_click=True, which emits the 'child-activated' signal.

        return flow_child

    def _select_first_item(self):
        child = self.flow_box.get_first_child()
        if isinstance(child, Gtk.FlowBoxChild):
            self.flow_box.select_child(child)
        return GLib.SOURCE_REMOVE

    def _on_child_activated(self, flow_box, child):
        """Handle FlowBox child-activated signal."""
        self._activate_child(child)

    def _on_activate_cursor_child(self, flow_box):
        """Handle activate-cursor-child signal (Enter key on selected item)."""
        selected = flow_box.get_selected_children()
        if selected:
            self._activate_child(selected[0])

    def _on_key_pressed(self, controller, keyval, keycode, state):
        """Handle key press events, specifically Enter key."""
        if keyval == Gdk.KEY_Return:  # GDK_KEY_Return
            selected = self.flow_box.get_selected_children()
            if selected:
                self._activate_child(selected[0])
                return True
        return False

    def _activate_child(self, child):
        """Activate a FlowBoxChild and emit the selection signal."""
        if isinstance(child, LayoutFlowBoxChild):
            layout_id = child.layout_data["layout_id"]
            self.sig_keyboard_selected.emit(layout_id)  # type: ignore[arg-type]

    def _on_item_enter(self, controller, x, _y, child):
        """Select the item when the mouse pointer enters it."""
        if isinstance(child, Gtk.FlowBoxChild):
            self.flow_box.select_child(child)

    def _on_selection_changed(self, flow_box):
        """Speak the selected layout name when selection changes (mouse or keyboard)."""
        if getattr(self, "_suppress_speak", False) or not self.get_mapped():
            return
        selected = flow_box.get_selected_children()
        if selected and is_accessibility_enabled():
            child = selected[0]
            if isinstance(child, LayoutFlowBoxChild):
                speak(child.layout_data["name"])

    def _on_flow_leave(self, controller, *args):
        """Clear selection when the mouse pointer leaves the flow box."""
        self.flow_box.unselect_all()

    def _on_map(self, *args):
        from logging_config import get_logger

        logger = get_logger()
        logger.info(
            f"KeyboardView._on_map called, accessibility={is_accessibility_enabled()}"
        )
        self.grab_focus()
        # Suppress selection-changed speak during initial selection
        self._suppress_speak = True
        GLib.idle_add(self._select_first_and_announce)

    def _select_first_and_announce(self):
        """Select first item and announce page title (without race condition)."""
        child = self.flow_box.get_first_child()
        if isinstance(child, Gtk.FlowBoxChild):
            self.flow_box.select_child(child)
        self._suppress_speak = False
        if is_accessibility_enabled():
            speak(_("Choose Your Keyboard Layout"))
        return GLib.SOURCE_REMOVE

    def update_primary_layout(self, new_layout):
        self.primary_layout = new_layout
        self.load_layouts()
