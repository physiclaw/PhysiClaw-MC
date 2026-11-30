"""Refresh the inline KiCad artwork and component index in the standalone HTML."""

import base64
import csv
import math
import subprocess
from collections import defaultdict
from html import escape
from pathlib import Path
from xml.etree import ElementTree as ET

from board_data import read_guide_parts, ref_key
from board_routes import board_routes, pad_id, trace_connections
from inspection_views import SVG, board_bounds, board_edges, draw, stroke_boxes
from kicad_board import children, loads, rotate, values
from routing_labels import area, bounds, routing_labels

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


def fab_line_contours(lines):
    """Walk the faces of a fabrication outline, even when strokes meet at a corner."""
    neighbors = defaultdict(set)
    for a, b in lines:
        neighbors[a].add(b)
        neighbors[b].add(a)
    around = {
        p: sorted(adjacent, key=lambda q: math.atan2(q[1] - p[1], q[0] - p[0]))
        for p, adjacent in neighbors.items()
    }
    visited = set()
    for start, adjacent in around.items():
        for end in adjacent:
            if (start, end) in visited:
                continue
            a, b = start, end
            contour = []
            while (a, b) not in visited:
                visited.add((a, b))
                contour.append(a)
                turns = around[b]
                a, b = b, turns[turns.index(a) - 1]
            yield contour


def contour_area(points):
    edges = zip(points, points[1:] + points[:1])
    return abs(sum(x * v - y * u for (x, y), (u, v) in edges)) / 2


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
    lines, contours = [], []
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
                lines.append((tuple(a), tuple(b)))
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

        if kind != "fp_line":
            contours.append(points)
        corners = [rotate(*point, fp.angle) for point in points]
        board_points = [(fp.xy[0] + u, fp.xy[1] + v) for u, v in corners]
        strokes.extend(stroke_boxes(board_points, 0.14))
    # Internal markings, screw heads and polarity symbols are smaller than the housing.
    contours.extend(fab_line_contours(lines))
    body = max(contours, key=contour_area, default=None)
    overlay = None
    if body and contour_area(body) > 1e-6:
        overlay = ET.Element(
            SVG + "polygon",
            {
                "class": "package-body",
                "transform": art.get("transform"),
                "points": " ".join(coords(p) for p in body),
            },
        )
    return strokes, overlay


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


def footprint_pads(group, pads, capped_drills, package_body=None):
    """Stack lands, the optional translucent body, and the visible drill features."""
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
            id=pad_id(group.get("data-ref"), i),
            **{"class": "land"},
        )
        boxes.append(pad_bounds(pad, pad.size))
    if package_body is not None:
        group.append(package_body)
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
    branch_refs = defaultdict(set)
    for i, route in enumerate(routes):
        connection = connections[i]
        branch_refs[connection].update(
            end.removeprefix("pad-").rsplit("-", 1)[0]
            for end in route.ends if end.startswith("pad-")
        )
        side = "top" if route.layer == "F.Cu" else "bottom"
        group = draw(
            art,
            "g",
            data_net=route.net,
            data_connection=connection,
            data_ends=" ".join(route.ends),
            **({"role": "button", "tabindex": "0"} if i == connection else {}),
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
        strokes, package_body = package_art(node, fp, g)
        artwork.extend(strokes)
        lands = footprint_pads(
            g, fp.pads, capped_drills, package_body if fp.ref in parts else None
        )
        artwork.extend(lands)
        physical_contacts.extend(lands)
        if strokes or lands:
            bodies[fp.ref] = bounds(strokes or lands)
        if fp.ref not in parts:
            continue
        footprints[fp.ref] = g
        anchors[fp.ref] = fp.xy
        hits[fp.ref] = bounds([bodies[fp.ref], *lands])

    positions = routing_labels(
        anchors,
        bodies,
        hits,
        artwork,
        physical_contacts,
        (x - 3, y - 3, x + w + 3, y + h + 3),
        branch_refs.values(),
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
    # Give both rulers the same clearance from the PCB, including any overhang.
    inset = max(x - a, y - b) + 0.8
    left, top = x - inset, y - inset
    art.set("viewBox", coords((left, top, c + 0.8 - left, d + 0.8 - top)))
    return art


def routing_ruler(axis, origin, length, view_origin, view_length):
    """Align ticks to the board viewBox, with tick heights and labels in CSS pixels."""
    along, across = ("x", "y") if axis == "x" else ("y", "x")
    svg = ET.Element(SVG + "svg", {
        "class": f"ruler ruler-{axis}",
        "role": "img",
        "aria-label": f"{axis.upper()} ruler, 0 to {fmt(length)} millimetres",
    })

    def position(mm):
        return f"{fmt(100 * (origin + mm - view_origin) / view_length)}%"

    # The baseline faces the board. Longer ticks mark each 5 mm and 10 mm.
    baseline = 30
    # Match the outer ink edges of the top digits and the right-aligned side labels.
    label_position = 15 if axis == "x" else 19
    draw(svg, "line", **{
        along + "1": position(0), along + "2": position(length),
        across + "1": baseline, across + "2": baseline,
    })
    for mm in [*range(math.ceil(length)), length]:
        endpoint = mm == 0 or mm == length
        major = endpoint or mm % 10 == 0
        tick = 9 if major else 6 if mm % 5 == 0 else 3
        offset = position(mm)
        draw(svg, "line", **{
            along + "1": offset, along + "2": offset,
            across + "1": baseline - tick, across + "2": baseline,
        })
        # Keep the exact edge dimension legible if it falls near a numbered tick.
        if endpoint or (major and length - mm >= 6):
            draw(svg, "text", **{along: offset, across: label_position}).text = fmt(mm)
    return ET.tostring(svg, encoding="unicode")


def schematic_html(schematic, folder, parts, pdf):
    sheets = {}
    for path in folder.glob("*.svg"):
        art = ET.parse(path).getroot()
        labels = [node.text or "" for node in art.iter(SVG + "text")]
        page = int(next(s for s in labels if s.startswith("Id: "))[4:].split("/")[0])
        sheet_path = next(s for s in labels if s.startswith("Sheet: "))
        name = sheet_path.removeprefix("Sheet: ").strip("/") or "System overview"
        # An SVG title becomes a tooltip over the entire drawing.
        art.remove(art.find(SVG + "title"))
        sheets[page] = name, art

        # KiCad draws each label twice: searchable text followed by its visible glyphs.
        for group in art.iter(SVG + "g"):
            for i, node in enumerate(group):
                if node.tag != SVG + "text" or node.text not in parts:
                    continue
                ref = node.text
                link = ET.Element(
                    SVG + "a", {"href": f"pcb-routing.html#{ref}", "aria-label": f"{ref} on PCB"}
                )
                end = i + 1
                if end < len(group) and group[end].get("class") == "stroked-text":
                    end += 1
                link.extend(group[i:end])
                group[i:end] = [link]

    root = loads(schematic.read_text(encoding="utf-8"))
    _, overview = sheets[1]
    for sheet in children(root, "sheet"):
        instances = children(sheet, "instances")[0]
        project_node = children(instances, "project")[0]
        page = int(values(children(project_node, "path")[0], "page")[0])
        name, _ = sheets[page]
        jump = draw(overview, "a", href=f"#sheet-{page}", aria_label=name)
        rect(jump, *values(sheet, "at"), *values(sheet, "size"), fill="transparent", stroke="none")

    sections = []
    for index, (page, (name, art)) in enumerate(sorted(sheets.items()), 1):
        # KiCad's PDF and SVG exporters position active-low pin overbars differently.
        # Print the PDF's own vector artwork, keeping each page's glyph IDs private.
        printed = subprocess.check_output(
            ["pdftocairo", "-f", str(index), "-l", str(index), "-svg", pdf, "-"]
        )
        src = base64.b64encode(printed).decode("ascii")
        sections.append(
            f'<section class="sheet" id="sheet-{page}" aria-label="{escape(name)}">'
            f'{ET.tostring(art, encoding="unicode")}'
            f'<img class="print-sheet" alt="" src="data:image/svg+xml;base64,{src}"></section>'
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
        package = row["Package"].replace("插件", "Through-hole").replace("Plugin", "Through-hole")
        package = ", ".join(field.strip() for field in package.split(","))
        body.append(
            f'<tr><th scope="row" class="component">{escape(part["name"])}'
            f'<span class="part-detail">{escape(part["spec"])}</span></th>'
            f'<td class="refs" data-label="References">{links}</td>'
            f'<td class="qty" data-label="Qty">{int(row["Quantity"])}</td>'
            f'<td class="mpn" data-label="Part number">{escape(row["MPN"])}'
            f'<span class="part-detail">{escape(package)} · {escape(row["Process"])}</span></td>'
            f'<td class="source" data-label="JLCPCB"><a href="https://jlcpcb.com/partdetail/{code}">{code}</a></td></tr>'
        )
    headings = ("Component", "References", "Qty", "Part number and package", "JLCPCB")
    return (
        '<section class="bom" id="parts" aria-labelledby="bom-title">'
        '<h2 id="bom-title">Bill of materials</h2>'
        f'<p class="metadata">{len(parts)} fitted components · {len(rows)} distinct parts</p>'
        '<table id="bom-table" aria-labelledby="bom-title"><thead><tr>'
        + "".join(f'<th scope="col">{heading}</th>' for heading in headings)
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></section>"
    )


def write_board_pages(output, board, schematic, plots, capped_drills):
    ET.register_namespace("", SVG[1:-1])
    parts = part_index(board)
    template = (UI / "page.html").read_text(encoding="utf-8")
    title_block = children(board.tree, "title_block")[0]
    board_name = escape(values(title_block, "title")[0])
    revision = escape(values(title_block, "rev")[0].removeprefix("v"))
    board_label = f"{board_name} · Rev {revision}"
    css = (UI / "explorer.css").read_text(encoding="utf-8")

    def write_page(view, title, content, script="", *, extra_css=""):
        html = template.format(
            view=view, title=title, css=css + extra_css, content=content, script=script
        )
        (output / f"{view}.html").write_text(html, encoding="utf-8", newline="\n")

    write_page(
        "schematic",
        "Motion controller schematic",
        schematic_html(schematic, plots, parts, output / "schematic.pdf"),
        extra_css="\n" + (UI / "schematic.css").read_text(encoding="utf-8"),
    )

    x, y, width, height = board_bounds(board_edges(board))
    art = routing_art(board, parts, capped_drills)
    vx, vy, vw, vh = map(float, art.get("viewBox").split())
    write_page(
        "pcb-routing",
        "PCB routing",
        f"""<div class="routing-intro"><h1>PCB routing</h1>
<p class="board-meta"><span>{board_label}</span><span>{width:g} × {height:g} mm</span><a href="#parts">Bill of materials <span aria-hidden="true">↓</span></a></p></div>
<figure class="routing-figure" aria-labelledby="board-view">
<figcaption><strong id="board-view">Component-side view</strong><span class="legend">
  <span><i class="top-key"></i>Top copper</span>
  <span><i class="bottom-key"></i>Bottom copper</span>
  <span><i class="via-key"></i>Via</span>
</span></figcaption>
<div class="drawing"><span class="ruler-unit" aria-hidden="true">mm</span>
{routing_ruler("x", x, width, vx, vw)}
{routing_ruler("y", y, height, vy, vh)}
{ET.tostring(art, encoding="unicode")}</div></figure>
{bom_html(output / "assembly/purchase.csv", parts)}""",
        "<script>" + (UI / "routing.js").read_text(encoding="utf-8") + "</script>",
    )
