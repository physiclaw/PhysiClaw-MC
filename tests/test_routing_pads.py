"""Rendering regressions for routing artwork and its electrical connections."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
    from board_explorer import SVG, footprint_pads, part_index, routing_art
    from kicad_board import Board


class RoutingPadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        board = Board(ROOT / "pcb/kicad/PCW-MC-01.kicad_pcb")
        cls.footprints = {fp.ref: fp for fp in board.footprints}
        cls.art = ET.fromstring(routing_art(board, part_index(board), set()))
        cls.by_id = {el.get("id"): el for el in cls.art.iter() if el.get("id")}

    def runs(self, net):
        return self.art.findall(SVG + f'g[@data-net="{net}"]')

    def test_trace_geometry_keeps_the_physical_contacts_of_each_leg(self):
        def contacts(trace):
            ends = set()
            for key in trace.get("data-ends").split():
                el = self.by_id[key]
                if el.get("class") == "land":
                    ends.add((key.split("-")[1], el.get("data-pin")))
                elif el.get("class") == "via":
                    ends.add(("Via", float(el.get("cx")), float(el.get("cy"))))
                else:
                    ends.add((el.get("data-name"),))
            return ends

        ground = [contacts(trace) for trace in self.runs("GND")]
        self.assertIn({("C32", "2"), ("Via", 127.45, 75.98)}, ground)
        self.assertIn({("R19", "2"), ("Junction",)}, ground)
        motor = {trace.get("class"): trace for trace in self.runs("X_A1")}
        motor_via = ("Via", 123, 82.92)
        self.assertEqual(contacts(motor["trace top"]), {("U5", "24"), motor_via})
        self.assertEqual(contacts(motor["trace bottom"]), {("J3", "1"), motor_via})
        self.assertEqual(len(motor["trace top"].findall(SVG + "line")), 2)
        self.assertIn(
            {("U3", "2"), ("U4", "3")}, [contacts(t) for t in self.runs("USB_DP_CONN")]
        )

    def test_routing_labels_stay_close_to_their_footprints(self):
        for ref in ("R43", "C35"):
            label = self.by_id["caption-" + ref].find(SVG + "text")
            fp = self.footprints[ref]
            self.assertLessEqual(abs(float(label.get("x")) - fp.xy[0]), 2)
            self.assertLessEqual(abs(float(label.get("y")) - fp.xy[1]), 2)

        for ref in ("J3", "J4"):
            with self.subTest(ref=ref):
                housing = self.by_id[ref].find(SVG + "rect")
                name, designator = self.by_id["caption-" + ref]
                center = float(housing.get("x")) + float(housing.get("width")) / 2
                bottom = float(housing.get("y")) + float(housing.get("height"))
                self.assertAlmostEqual(float(name.get("x")), center)
                self.assertTrue(0 < float(name.get("y")) - bottom <= 1)
                self.assertEqual(name.get("y"), designator.get("y"))
                self.assertGreater(float(designator.get("x")), center)

    def test_signal_selection_follows_branches_and_plane_returns_stay_local(self):
        def selection(net, start_pad):
            legs = self.runs(net)
            start = next(g for g in legs if start_pad in g.get("data-ends").split())
            selected = [
                g
                for g in legs
                if g.get("data-connection") == start.get("data-connection")
            ]
            self.assertEqual(sum(g.get("tabindex") == "0" for g in selected), 1)
            contacts = {key for g in selected for key in g.get("data-ends").split()}
            pins = {
                (key.split("-")[1], self.by_id[key].get("data-pin"))
                for key in contacts
                if key.startswith("pad-")
            }
            vias = {
                (float(self.by_id[key].get("cx")), float(self.by_id[key].get("cy")))
                for key in contacts
                if key.startswith("via-")
            }
            return pins, vias

        self.assertEqual(
            selection("DRIVERS_DISABLE", "pad-U9-3"),
            ({("U9", "4"), ("R9", "2"), ("U5", "2"), ("U6", "2"), ("TP5", "1")}, set()),
        )
        self.assertEqual(
            selection("X_A1", "pad-U5-27"),
            ({("U5", "24"), ("J3", "1")}, {(123, 82.92)}),
        )
        # J5 and D4 use the same ground via. Each wire has its own local pair.
        self.assertEqual(
            selection("GND", "pad-J5-1"), ({("J5", "2")}, {(103.4, 70.45)})
        )
        self.assertEqual(
            selection("GND", "pad-D4-1"), ({("D4", "2")}, {(103.4, 70.45)})
        )

    def test_thermal_arrays_stay_visible_above_the_exposed_pad(self):
        for ref, count in (("U2", 12), ("U5", 16), ("U6", 16), ("J1", 0)):
            pads = self.footprints[ref].pads
            drills = [p for p in pads if p.drill[0]]
            capped = {(*p.xy, p.drill[0]) for p in drills} if count else set()
            for order in (pads, list(reversed(pads))):
                with self.subTest(ref=ref):
                    group = ET.Element("g")
                    footprint_pads(group, order, capped)
                    last_land = max(
                        i for i, n in enumerate(group) if n.get("class") == "land"
                    )
                    features = list(group)[last_land + 1 :]
                    self.assertEqual(len(features), len(drills))
                    caps = [n for n in features if n.get("class") == "thermal-cap"]
                    self.assertEqual(len(caps), count)
                    self.assertEqual(
                        {
                            (
                                float(n.get("cx")),
                                float(n.get("cy")),
                                2 * float(n.get("r")),
                            )
                            for n in caps
                        },
                        capped,
                    )
                    self.assertEqual(
                        sum(n.get("class") == "hole" for n in features),
                        len(drills) - count,
                    )
