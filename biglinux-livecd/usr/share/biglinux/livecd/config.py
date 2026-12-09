from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class LanguageSelection:
    """Stores data from the selected language entry."""

    code: str
    name: str
    url_params: Dict[str, str]


@dataclass
class SetupConfig:
    """Holds the complete configuration state for the wizard."""

    language: Optional[LanguageSelection] = None
    keyboard_layout: Optional[str] = None
    desktop_layout: Optional[str] = None
    theme: Optional[str] = None
    simple_theme: Optional[str] = None  # "light" or "dark" for simplified environments
    enable_enhanced_contrast: bool = False


@dataclass
class PreviousSetup:
    """Wizard choices saved in the home by an earlier boot of persistent media."""

    state: Dict[str, str]  # live state file name -> content
    timezone: str
    same_build: bool  # saved by this same ISO build
