"""REAgent CAD reconstruction addon package."""

from pathlib import Path
import xml.etree.ElementTree as ET


def _read_version() -> str:
    """Read the top-level version from the sibling package.xml."""
    try:
        root = ET.parse(Path(__file__).with_name("package.xml")).getroot()
    except (OSError, ET.ParseError):
        return ""
    for child in root:
        if child.tag.rsplit("}", 1)[-1] == "version":
            return (child.text or "").strip()
    return ""


__version__ = _read_version()
