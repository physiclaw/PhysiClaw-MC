"""Refresh the inline KiCad artwork and component index in the standalone HTML."""

import csv
import math
import re
from html import escape
from pathlib import Path
from xml.etree import ElementTree as ET

from board_data import read_guide_parts, ref_key
from board_routes import board_routes, trace_connections
from inspection_views import SVG, board_bounds, board_edges, draw, stroke_boxes
from kicad_board import children, loads, rotate, values
from routing_labels import area, bounds, routing_labels
from schematic_svg import read_sheets

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "tools/explorer"
GUIDE = ROOT / "docs/pcb-guide"
# English part names and fitted ratings for the guide's non-passive parts.
PARTS = {
    "U1": ("Buck regulator", "4.5–28 V input · 3 A · 400 kHz typical"),
    "U2": (
        "ESP32 motion controller",
        "3.0–3.6 V · 4 MB flash · up to 240 MHz · external antenna",
    ),
    "U3": ("USB ESD protection", "4 channels · 0.5 pF typical per channel"),
    "U4": ("USB-to-UART bridge", "Full-speed USB · 3.3 V · QFN-24"),
    "U5 U6": (
        "Stepper motor driver",
        "12 V motor rail · 16 microsteps · 0.800 A RMS/phase configured",
    ),
    "U9 U12": (
        "Output enable buffer",
        "3-state output · active-low enable · 1.65–5.5 V",
    ),
    "U10": ("Actuator interlock gate", "2-input Schmitt NAND · 1.65–5.5 V"),
    "U11": (
        "Reset supervisor",
        "3.08 V falling threshold · 200 ms release delay, typical",
    ),
    "D1": ("Gate clamp diode", "12 V Zener"),
    "D2": (
        "Transient suppressor",
        "13 V standoff · 21.5 V max clamp at 28 A (10/1000 µs)",
    ),
    "D3 D7": ("Green indicator LED", "0603 · green"),
    "D6": ("Solenoid command LED", "0603 · yellow"),
    "D8": ("Alarm LED", "0603 · red"),
    "D9": ("Solenoid output LED", "0603 · blue"),
    "D4": ("Flyback diode", "Schottky · 3 A average · 40 V reverse"),
    "F1": ("Input fuse", "Fast-acting · 5 A · 32 V"),
    "J1": ("DC power input", "12 V input · 5.5 × 2.5 mm · center positive"),
    "J2": ("USB programming port", "USB-C receptacle · USB 2.0 data"),
    "J3 J4": ("Motor connector", "JST XH · 4 pins · 2.50 mm pitch"),
    "J5": ("Solenoid connector", "2-position screw terminal · 5 mm pitch"),
    "L1": ("Buck inductor", "6.8 µH ±20% · 7.8 A typical saturation · 28.6 mΩ max DCR"),
    "Q1 Q6": ("P-channel MOSFET", "−30 V drain–source · ≤18.5 mΩ at −4.5 V and 25 °C"),
    "Q3 Q4 Q7": ("NPN transistor", "40 V collector–emitter · 200 mA collector limit"),
    "SW1": ("Reset switch", "Momentary, normally open · 5.1 × 5.1 mm"),
}
RATINGS = {ref: info for group, info in PARTS.items() for ref in group.split()}
BOARD_NAMES = {
    "U2": ("ESP 32", 0, -4.7),
    "J1": ("12V input", 6.4, 0),
    "J2": ("USB-C", 1.5, 2.25),
    "J3": ("X motor", 0, 0),
    "J4": ("Y motor", 0, 0),
    "J5": ("Solenoid", 0, 2.5),
}
# Map KiCad plot inks to the same drawing palette used by the inline PCB and legend.
SCHEMATIC_COLOURS = {
    "#840000": "var(--drawing-ink)",  # Symbol outlines and net labels
    "#A90000": "var(--copper-top)",  # Pin numbers
    "#006464": "var(--drawing-secondary)",  # Pin names and component values
    "#FFFFC2": "var(--symbol-fill)",
    "#009600": "var(--sheet-wire)",  # Wires and junctions
    "#0000C2": "var(--drawing-secondary)",  # Sheet notes
    "#000084": "var(--symbol-link)",
    "#000000": "var(--drawing-ink)",
    "#183C39": "var(--drawing-ink)",  # Native text without a KiCad stroke colour
}


def fmt(v):
    return f"{v:.4f}".rstrip("0").rstrip(".") or "0"


def coords(point):
    return " ".join(map(fmt, point))


def rect(parent, x, y, w, h, **attrs):
    return draw(
        parent, "rect", x=fmt(x), y=fmt(y), width=fmt(w), height=fmt(h), **attrs
    )


def pad_rect(parent, pad, size, radius, **attrs):
    w, h = size
    return rect(
        parent,
        -w / 2,
        -h / 2,
        w,
        h,
        rx=fmt(radius),
        transform=f"translate({coords(pad.xy)}) rotate({fmt(-pad.angle)})",
        **attrs,
    )


def package_art(node, fp, group):
    """Use actual fabrication outlines, including rotated, off-centre connectors."""
    side = fp.layer[0]
    art = draw(
        group,
        "g",
        **{"class": "body-art"},
        transform=f"translate({coords(fp.xy)}) rotate({fmt(-fp.angle)})",
    )
    strokes = []
    for item in node:
        if not isinstance(item, list) or not str(item[0]).startswith("fp_"):
            continue
        if values(item, "layer") != [side + ".Fab"]:
            continue
        kind = str(item[0])
        if kind in ("fp_line", "fp_rect"):
            a, b = values(item, "start"), values(item, "end")
            points = [a, b]
            if kind == "fp_line":
                draw(art, "path", d=f"M{coords(a)}L{coords(b)}")
            else:
                points = [a, (a[0], b[1]), b, (b[0], a[1]), a]
                rect(
                    art,
                    min(a[0], b[0]),
                    min(a[1], b[1]),
                    abs(b[0] - a[0]),
                    abs(b[1] - a[1]),
                )
        elif kind == "fp_poly":
            pts = [p[1:] for p in values(item, "pts")]
            points = [*pts, pts[0]]
            draw(art, "polygon", points=" ".join(coords(p) for p in pts))
        elif kind == "fp_circle":
            x, y = values(item, "center")
            r = math.dist((x, y), values(item, "end"))
            draw(art, "circle", cx=fmt(x), cy=fmt(y), r=fmt(r))
            count = max(16, math.ceil(math.tau * r / 0.2))
            points = [
                (
                    x + r * math.cos(math.tau * i / count),
                    y + r * math.sin(math.tau * i / count),
                )
                for i in range(count + 1)
            ]
        elif kind == "fp_text":
            continue
        else:
            raise ValueError(f"Unsupported fabrication geometry: {kind}")

        corners = [rotate(*point, fp.angle) for point in points]
        board_points = [(fp.xy[0] + u, fp.xy[1] + v) for u, v in corners]
        strokes.extend(stroke_boxes(board_points, 0.14))
    return strokes


def pad_bounds(pad, size):
    # Lands can be rotated independently of their footprint.
    w, h = size
    x, y = pad.xy
    corners = [
        rotate(dx, dy, pad.angle) for dx in (-w / 2, w / 2) for dy in (-h / 2, h / 2)
    ]
    xs, ys = zip(*corners)
    return (
        x + min(xs) - 0.10,
        y + min(ys) - 0.10,
        x + max(xs) + 0.10,
        y + max(ys) + 0.10,
    )


def footprint_pads(group, pads, capped_drills):
    """Paint continuous copper lands first, then the drill features visible on them."""
    boxes = []
    copper = [
        (i, p) for i, p in enumerate(pads) if p.on_layer("F.Cu") or p.on_layer("B.Cu")
    ]
    # Viewed from the top, the exposed pad covers the smaller same-net lands inside it.
    for i, pad in sorted(
        copper, key=lambda item: (item[1].on_layer("F.Cu"), math.prod(item[1].size))
    ):
        pad_rect(
            group,
            pad,
            pad.size,
            pad.radius,
            data_net=pad.net,
            data_pin=pad.number,
            id=f"pad-{group.get('data-ref')}-{i}",
            **{"class": "land"},
        )
        boxes.append(pad_bounds(pad, pad.size))
    for pad in pads:
        diameter, height = pad.drill
        if not diameter:
            continue
        if diameter == height and (*pad.xy, diameter) in capped_drills:
            x, y = pad.xy
            draw(
                group,
                "circle",
                cx=fmt(x),
                cy=fmt(y),
                r=fmt(diameter / 2),
                **{"class": "thermal-cap"},
            )
        else:
            pad_rect(group, pad, pad.drill, min(pad.drill) / 2, **{"class": "hole"})
        boxes.append(pad_bounds(pad, pad.drill))
    return boxes


def routing_art(board, parts, capped_drills):
    edges = board_edges(board)
    x, y, w, h = board_bounds(edges)
    art = ET.Element(
        SVG + "svg",
        {
            "class": "board",
            "role": "group",
            "aria-label": "Component-side view of top and bottom copper. Select a trace to see the component pins it connects and where it reaches a plane.",
        },
    )
    rect(art, x, y, w, h, **{"class": "substrate"})
    artwork = [box for edge in edges for box in stroke_boxes(edge, 0.10)]
    if children(board.tree, "arc"):
        raise ValueError("Routed arcs need a matching SVG arc.")
    routes, markers = board_routes(board)
    connections = trace_connections(board, routes)
    for i, route in enumerate(routes):
        side = "top" if route.layer == "F.Cu" else "bottom"
        group = draw(
            art,
            "g",
            data_net=route.net,
            data_connection=connections[i],
            data_ends=" ".join(route.ends),
            **({"role": "button", "tabindex": "0"} if i == connections[i] else {}),
            **{"class": "trace " + side},
        )
        for start, end, width in route.segments:
            draw(
                group,
                "line",
                x1=fmt(start[0]),
                y1=fmt(start[1]),
                x2=fmt(end[0]),
                y2=fmt(end[1]),
                stroke_width=fmt(width),
            )
            artwork.extend(stroke_boxes([start, end], width / 2 + 0.10))
    for marker, ((cx, cy), name) in markers.items():
        draw(
            art,
            "circle",
            id=marker,
            cx=fmt(cx),
            cy=fmt(cy),
            r=".15",
            data_name=name,
            **{"class": "route-node"},
        )
    physical_contacts = []
    for i, via in enumerate(children(board.tree, "via")):
        cx, cy = values(via, "at")
        radius = values(via, "size")[0] / 2 + 0.10
        via_box = cx - radius, cy - radius, cx + radius, cy + radius
        artwork.append(via_box)
        physical_contacts.append(via_box)
        draw(
            art,
            "circle",
            cx=cx,
            cy=cy,
            r=fmt(values(via, "size")[0] / 2),
            data_net=values(via, "net")[0],
            id=f"via-{i}",
            **{"class": "via"},
        )
        draw(
            art,
            "circle",
            cx=cx,
            cy=cy,
            r=fmt(values(via, "drill")[0] / 2),
            **{"class": "hole"},
        )
    anchors, bodies, footprints, hits = {}, {}, {}, {}
    for node, fp in zip(
        children(board.tree, "footprint"), board.footprints, strict=True
    ):
        g = draw(art, "g", data_ref=fp.ref, **{"class": "footprint"})
        strokes = package_art(node, fp, g)
        artwork.extend(strokes)
        lands = footprint_pads(g, fp.pads, capped_drills)
        artwork.extend(lands)
        physical_contacts.extend(lands)
        if strokes or lands:
            bodies[fp.ref] = bounds(strokes or lands)
        if fp.ref not in parts:
            continue
        footprints[fp.ref] = g
        _, dx, dy = BOARD_NAMES.get(fp.ref, ("", 0, 0))
        anchors[fp.ref] = fp.xy[0] + dx, fp.xy[1] + dy
        hits[fp.ref] = bounds([bodies[fp.ref], *lands])

    positions = routing_labels(
        anchors,
        {ref: name for ref, (name, _, _) in BOARD_NAMES.items()},
        bodies,
        hits,
        artwork,
        physical_contacts,
        (x - 3, y - 3, x + w + 3, y + h + 3),
    )
    captions = ET.Element(SVG + "g", {"aria-hidden": "true"})
    # Draw smaller hit areas last when neighbours share a touch margin.
    for ref in sorted(hits, key=lambda k: area(hits[k]), reverse=True):
        g = footprints[ref]
        art.remove(g)
        art.append(g)
        a, b, c, d = hits[ref]
        hit = draw(
            g,
            "a",
            id=ref,
            href=f"#{ref}",
            aria_label=f"{ref}, {parts[ref]['name']}",
            **{"class": "part-hit"},
        )
        width, height = max(c - a, 1.9), max(d - b, 1.9)
        rect(hit, (a + c - width) / 2, (b + d - height) / 2, width, height)
        caption = draw(
            captions, "g", id=f"caption-{ref}", data_ref=ref, **{"class": "caption"}
        )
        for label, (a, b, c, _) in positions[ref]:
            draw(
                caption,
                "text",
                x=fmt((a + c) / 2),
                y=fmt(b + 0.87),
                **{"class": "ref-label" if label == ref else "board-name"},
            ).text = label
    art.append(captions)
    label_boxes = [box for labels in positions.values() for _, box in labels]
    a, b, c, d = bounds([(x, y, x + w, y + h), *hits.values(), *label_boxes])
    art.set("viewBox", coords((a - 0.8, b - 0.8, c - a + 1.6, d - b + 1.6)))
    return ET.tostring(art, encoding="unicode")


SHEETS = (
    "System overview",
    "Power supply",
    "ESP32 and reset",
    "USB programming",
    "X motor driver",
    "Y motor driver",
    "Solenoid output",
    "Status indicators",
    "Actuator interlock",
)


def schematic_html(project, folder, board_label):
    sheets = read_sheets(project, folder, include_overview=True)
    root = loads((project / "PCW-MC-01.kicad_sch").read_text(encoding="utf-8"))
    for sheet in children(root, "sheet"):
        filename = next(
            p[2] for p in children(sheet, "property") if p[1] == "Sheetfile"
        )
        page = int(filename.split("/")[-1][:2]) + 1
        jump = draw(
            sheets[1][0], "a", href=f"#sheet-{page}", aria_label=SHEETS[page - 1]
        )
        rect(
            jump,
            *values(sheet, "at"),
            *values(sheet, "size"),
            **{"class": "sheet-link"},
        )
    sections = []
    for page, (art, symbols, _) in sheets.items():
        art.attrib.pop("id", None)
        title = SHEETS[page - 1]
        for parent in list(art.iter()):
            for attr in ("style", "fill", "stroke"):
                if value := parent.get(attr):
                    parent.set(
                        attr,
                        re.sub(
                            r"#[0-9A-Fa-f]{6}",
                            lambda m: SCHEMATIC_COLOURS.get(m[0].upper(), m[0]),
                            value,
                        ),
                    )
            for index, node in enumerate(parent):
                if node.tag != SVG + "text":
                    continue
                node.set(
                    "font-size", fmt(max(1.85, float(node.get("font-size")) * 1.25))
                )
                if node.text in symbols:
                    ref = node.text
                    link = ET.Element(
                        SVG + "a",
                        {
                            "href": f"pcb-routing.html#{ref}",
                            "aria-label": f"{ref} on PCB",
                        },
                    )
                    parent[index] = link
                    node.set("class", "symbol-ref")
                    link.append(node)
        svg = ET.Element(SVG + "svg", {"viewBox": "0 0 297 210", "aria-label": title})
        draw(svg, "title").text = title
        svg.append(art)
        sections.append(
            f'<section class="sheet" id="sheet-{page}" aria-labelledby="title-{page}">'
            f'<h2 id="title-{page}">{title}</h2>'
            f'<div class="sheet-drawing">{ET.tostring(svg, encoding="unicode")}</div>'
            f'<footer class="sheet-footer"><span>{board_label}</span>'
            f"<span>{page:02} / {len(sheets):02}</span></footer></section>"
        )
    return "\n".join(sections)


def part_index(board):
    guide = {p["ref"]: p for p in read_guide_parts(GUIDE / "parts.js")}
    result = {}
    for fp in sorted(board.footprints, key=lambda f: ref_key(f.ref)):
        ref = fp.ref
        if fp.attributes.intersection({"board_only", "dnp"}):
            continue
        p = guide[ref]
        if fp.fields["MPN"] != p["mpn"] or fp.fields["LCSC"] != p["code"]:
            raise ValueError(f"Review the guide ratings for the changed part {ref}")
        if ref.startswith(("C", "R")):
            name = "Resistor" if ref.startswith("R") else "Capacitor"
            spec = (
                p["spec"]
                .replace("铝电解", "aluminum electrolytic")
                .replace("跳线", "jumper")
            )
        else:
            name, spec = RATINGS[ref]
        result[ref] = {"name": name, "spec": spec}
    return result


def bom_html(purchase, parts):
    with purchase.open(encoding="utf-8", newline="") as stream:
        rows = sorted(
            csv.DictReader(stream),
            key=lambda row: ref_key(row["Designators"].split(",")[0]),
        )
    body = []
    for row in rows:
        refs = row["Designators"].split(",")
        part = parts[refs[0]]
        code = escape(row["LCSC"])
        links = ", ".join(
            f'<a id="bom-{escape(ref)}" href="#{escape(ref)}">{escape(ref)}</a>'
            for ref in refs
        )
        body.append(
            f'<tr><th scope="row">{links}</th><td>{int(row["Quantity"])}</td>'
            f'<td><strong class="part-name">{escape(part["name"])}</strong>'
            f'<div class="part-spec">{escape(part["spec"])}</div></td>'
            f"<td>{escape(row['MPN'])}</td>"
            f"<td>{escape(row['Package'])}<div>{escape(row['Process'])}</div></td>"
            f'<td><a class="part-source" href="https://jlcpcb.com/partdetail/{code}">{code}</a></td></tr>'
        )
    headings = (
        "References",
        "Qty",
        "Component",
        "Manufacturer part number",
        "Package",
        "JLCPCB",
    )
    return (
        '<section class="bom" aria-labelledby="bom-title"><h2 id="bom-title">Bill of materials</h2>'
        f'<p class="metadata">{len(parts)} fitted components · {len(rows)} distinct parts</p>'
        '<div class="bom-scroll" tabindex="0" aria-label="Bill of materials table">'
        '<table aria-labelledby="bom-title"><thead><tr>'
        + "".join(f'<th scope="col">{heading}</th>' for heading in headings)
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div></section>"
    )


def write_board_pages(output, board, project, plots, capped_drills):
    ET.register_namespace("", SVG[1:-1])
    parts = part_index(board)
    template = (UI / "page.html").read_text(encoding="utf-8")
    title_block = children(board.tree, "title_block")[0]
    board_name = escape(values(title_block, "title")[0])
    revision = escape(values(title_block, "rev")[0].removeprefix("v"))
    board_label = f"{board_name} · Rev {revision}"
    css = (UI / "explorer.css").read_text(encoding="utf-8")

    def write_page(view, title, meta, content, script, *, extra_css="", action=""):
        tokens = {
            "VIEW": view,
            "TITLE": title,
            "META": meta,
            "BOARD_LABEL": board_label,
            "CONTENT": content,
            "SCRIPT": script,
            "CSS": css + extra_css,
            "PRINT_ACTION": action,
            "SCHEM_CURRENT": 'aria-current="page"' if view == "schematic" else "",
            "PCB_CURRENT": 'aria-current="page"' if view == "pcb-routing" else "",
        }
        html = re.sub(r"@@([A-Z_]+)@@", lambda match: tokens[match[1]], template)
        (output / f"{view}.html").write_text(html, encoding="utf-8", newline="\n")

    # Trim the schematic printer margins to use the available reading width.
    crop = """<script>
for (const svg of document.querySelectorAll('.sheet svg')) {
  const box = svg.querySelector('g').getBBox();
  svg.setAttribute('viewBox', [box.x-3, box.y-3, box.width+6, box.height+6].join(' '));
}
</script>"""
    write_page(
        "schematic",
        "Motion controller schematic",
        f"{len(SHEETS)} sheets",
        schematic_html(project, plots, board_label),
        crop,
        extra_css="\n" + (UI / "schematic.css").read_text(encoding="utf-8"),
        action='<button class="print-schematic" type="button" onclick="window.print()">Print schematic</button>',
    )

    _, _, width, height = board_bounds(board_edges(board))
    write_page(
        "pcb-routing",
        "PCB routing",
        f"{width:g} × {height:g} mm · Component-side view",
        f"""<div class="legend">
  <span><i class="top-key"></i>Top copper</span>
  <span><i class="bottom-key"></i>Bottom copper</span>
  <span><i class="via-key"></i>Via</span>
  <span><i class="cap-key"></i>Filled and capped thermal via</span>
</div>
<figure class="routing-figure">
  <div class="route-scroll" tabindex="0" aria-label="Board routing drawing">{routing_art(board, parts, capped_drills)}</div>
  <figcaption class="net-readout" role="status" hidden>
    <div class="net-ident"><strong class="net-name"></strong><span class="route-layer"></span></div>
    <div class="net-endpoints"></div>
    <button type="button" class="clear-net" aria-label="Clear selection">×</button>
  </figcaption>
</figure>
{bom_html(output / "assembly/purchase.csv", parts)}""",
        "<script>" + (UI / "routing.js").read_text(encoding="utf-8") + "</script>",
    )
