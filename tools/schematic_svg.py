"""Read KiCad schematic SVG plots with native, searchable symbol labels."""

import math
import re
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

from inspection_views import SVG
from kicad_board import children, loads, values


def read_plot(path):
    art = ET.Element(SVG + "g")
    labels = defaultdict(list)
    for group in ET.parse(path).getroot().findall(SVG + "g"):
        # KiCad plots both searchable text and its stroked outline. Keep the native
        # text with KiCad's colour, glyph widths and anchors.
        for parent in group.iter():
            for child in list(parent):
                if child.get("class") == "stroked-text":
                    parent.remove(child)
                elif child.tag == SVG + "text":
                    colour = re.search(
                        r"(?:^|;)\s*stroke:(#[0-9a-fA-F]+)", parent.get("style", "")
                    )
                    child.set("fill", colour[1] if colour else "#183c39")
                    child.set("opacity", "1")
                    labels[child.text].append(
                        (float(child.get("x")), float(child.get("y")))
                    )
        art.append(group)
    return art, labels


def read_sheets(project, folder, *, include_overview=False):
    pages = {}
    plots = {p.stem: read_plot(p) for p in Path(folder).glob("*.svg")}
    sheets = sorted((project / "schematics").glob("*.kicad_sch"))
    if include_overview:
        sheets.insert(0, project / "PCW-MC-01.kicad_sch")
    for path in sheets:
        overview = path.parent == project
        page = 1 if overview else int(path.name[:2]) + 1
        symbols = {}
        for node in children(loads(path.read_text(encoding="utf-8")), "symbol"):
            ref = next(p[2] for p in children(node, "property") if p[1] == "Reference")
            if not ref.startswith("#"):
                symbols[ref] = values(node, "at")[:2]
        if overview:
            art, labels = plots[path.stem]
        else:
            matches = [
                (art, labels)
                for art, labels in plots.values()
                if symbols.keys() <= labels.keys()
            ]
            ((art, labels),) = matches
        art.attrib.update({"id": f"sheet-{page}", "font-family": "sans-serif"})
        ref_labels = {
            ref: min(labels[ref], key=lambda xy: math.dist(xy, centre))
            for ref, centre in symbols.items()
        }
        pages[page] = (art, symbols, ref_labels)
    return pages
