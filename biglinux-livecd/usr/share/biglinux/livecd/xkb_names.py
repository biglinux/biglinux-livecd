"""Readable names for XKB layouts, from the list xkeyboard-config ships."""

from functools import lru_cache
from pathlib import Path

XKB_LIST = Path("/usr/share/X11/xkb/rules/evdev.lst")


@lru_cache(maxsize=1)
def _descriptions(path: Path) -> dict[str, str]:
    """Map "br" and "us(intl)" style ids to their English descriptions."""
    names: dict[str, str] = {}
    section = ""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return names
    for line in lines:
        if line.startswith("!"):
            section = line[1:].strip()
            continue
        fields = line.split(None, 1)
        if len(fields) != 2:
            continue
        key, description = fields
        if section == "layout":
            names[key] = description.strip()
        elif section == "variant":
            layout, separator, text = description.partition(":")
            if separator:
                names[f"{layout.strip()}({key})"] = text.strip()
    return names


def layout_description(layout_id: str, path: Path = XKB_LIST) -> str | None:
    """Return the description of a layout, or None when it is not listed."""
    return _descriptions(path).get(layout_id)
