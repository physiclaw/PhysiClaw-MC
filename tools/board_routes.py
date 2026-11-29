"""Resolve the physical endpoints of selectable top and bottom copper runs."""

import math
from collections import defaultdict
from dataclasses import dataclass

from kicad_board import children, values


@dataclass
class Route:
    layer: str
    net: str
    segments: list
    ends: list


def board_routes(board):
    layers = ("B.Cu", "F.Cu")
    points = defaultdict(set)
    pads = defaultdict(list)
    vias = defaultdict(list)
    tracks = defaultdict(list)
    markers = {}
    for fp in board.footprints:
        for i, pad in enumerate(fp.pads):
            for layer in layers:
                if pad.net and pad.on_layer(layer):
                    key = layer, pad.net
                    points[key].add(pad.xy)
                    pads[key].append((f"pad-{fp.ref}-{i}", pad))
    for i, via in enumerate(children(board.tree, "via")):
        xy = tuple(values(via, "at"))
        for layer in values(via, "layers"):
            key = layer, values(via, "net")[0]
            points[key].add(xy)
            vias[key, xy].append(f"via-{i}")
    for seg in children(board.tree, "segment"):
        layer = values(seg, "layer")[0]
        if layer in layers:
            key = layer, values(seg, "net")[0]
            start, end = (tuple(values(seg, attr)) for attr in ("start", "end"))
            tracks[key].append((start, end, values(seg, "width")[0]))
            points[key].update((start, end))

    routes = []
    for key, tracks_on_net in sorted(tracks.items()):
        segments = []
        incident = defaultdict(list)
        for start, end, width in tracks_on_net:
            # KiCad can place a pad or a branch in the middle of a straight segment.
            dx, dy = end[0] - start[0], end[1] - start[1]
            if start == end:
                continue
            length_squared = dx * dx + dy * dy
            tolerance = 1e-6 * math.hypot(dx, dy)
            interior = []
            for point in points[key]:
                x, y = point[0] - start[0], point[1] - start[1]
                along = dx * x + dy * y
                if 0 < along < length_squared and abs(dx * y - dy * x) <= tolerance:
                    interior.append((along, point))
            path = [start, *(p for _, p in sorted(interior)), end]
            for a, b in zip(path, path[1:]):
                incident[a].append(len(segments))
                incident[b].append(len(segments))
                segments.append((a, b, width))

        stops = {}
        for xy, edges in incident.items():
            contacts = [pid for pid, pad in pads[key] if pad.edge_distance(xy) <= 1e-6]
            contacts.extend(vias.get((key, xy), ()))
            if not contacts and len(edges) != 2:
                marker = f"node-{len(markers)}"
                markers[marker] = xy, "Junction" if len(edges) > 2 else "Trace end"
                contacts.append(marker)
            if contacts:
                stops[xy] = contacts

        # Bends and changes in track width belong to one run. Stop at every contact.
        seen = set()
        for index in range(len(segments)):
            if index in seen:
                continue
            run, ends, pending = [], [], [index]
            while pending:
                edge = pending.pop()
                if edge in seen:
                    continue
                seen.add(edge)
                a, b, width = segments[edge]
                run.append((a, b, width))
                for xy in (a, b):
                    if xy in stops:
                        ends.extend(stops[xy])
                    else:
                        pending.extend(incident[xy])
            routes.append(Route(*key, run, list(dict.fromkeys(ends))))
    return routes, markers


def trace_connections(board, routes):
    """Join signal runs through actual shared copper contacts, including layer changes."""
    plane_nets = {
        net for zone in children(board.tree, "zone") for net in values(zone, "net", [])
    }
    touching = defaultdict(list)
    for i, route in enumerate(routes):
        for contact in route.ends:
            # A plane return ends at its pad or via. A drawn tee still has real branches.
            if route.net not in plane_nets or contact.startswith("node-"):
                touching[route.net, contact].append(i)

    connections = {}
    for start in range(len(routes)):
        if start in connections:
            continue
        pending = [start]
        while pending:
            i = pending.pop()
            if i in connections:
                continue
            connections[i] = start
            route = routes[i]
            for contact in route.ends:
                pending.extend(touching.get((route.net, contact), ()))
    return connections
