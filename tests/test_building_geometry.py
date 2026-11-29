"""Tests for the multi-zone surface model (milestone 4b).

Two rooms side by side, sharing the wall at x = 4.0 .. 4.2 (T = 0.20 m).
Footprints as the cross-zone midplane rule places them: both end at x = 4.1.
Room A: x 0..4.1, room B: x 4.1..8, both y 0..5, z 0..3; south walls exterior.

Run from the repository root:   python -m unittest discover tests
"""
import math
import unittest

from _addon import addon
from test_bem_geometry import face


def unit(name, zone, x0, x1, y1=5.0, z=(0.0, 3.0), windows=()):
    walls = [face((x0, 0), (x1, 0), (0, -1), 0.30, True, f"{name}-south"),
             face((x1, 0), (x1, y1), (1, 0), 0.20, False, f"{name}-east"),
             face((x0, y1), (x1, y1), (0, 1), 0.20, False, f"{name}-north"),
             face((x0, 0), (x0, y1), (-1, 0), 0.20, False, f"{name}-west")]
    return {"id": name, "zone": zone, "z_lo": z[0], "z_hi": z[1],
            "ring": [(x0, 0), (x1, 0), (x1, y1), (x0, y1)],
            "evidence": {"walls": walls, "windows": list(windows), "floors": [], "ceilings": []},
            "floor_pieces": [{"ring": [(x0, 0), (x1, 0), (x1, y1), (x0, y1)]}],
            "ceiling_pieces": [{"ring": [(x0, 0), (x1, 0), (x1, y1), (x0, y1)]}]}


def area(verts):
    nx, ny, nz = addon._newell_normal(verts)
    return 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)


def unit_normal(verts):
    n = addon._newell_normal(verts)
    length = math.sqrt(sum(c * c for c in n))
    return tuple(round(c / length, 6) for c in n)


class WallSplitting(unittest.TestCase):
    WALL = addon._footprint_walls([(0, 0), (4, 0), (4, 5), (0, 5)], 0.0, 3.0)[0]   # south, 4 m

    def test_pieces_cover_the_wall_exactly(self):
        pieces = addon._split_wall(self.WALL, [(1.0, 2.5, 0.0, 2.0, "pair")])
        total = sum((p["t"][1] - p["t"][0]) * (p["z"][1] - p["z"][0]) for p in pieces)
        self.assertAlmostEqual(total, 4.0 * 3.0)
        self.assertEqual(sum(1 for p in pieces if p["tag"] == "pair"), 1)

    def test_overlapping_claims_keep_the_larger(self):
        pieces = addon._split_wall(self.WALL, [(0.0, 3.0, 0, 3, "big"), (2.0, 4.0, 0, 3, "small")])
        self.assertEqual([p["tag"] for p in pieces if p["tag"]], ["big"])

    def test_near_coincident_breakpoints_leave_no_slivers(self):
        # claim ends 4 mm before the wall end and 3 mm below its top
        pieces = addon._split_wall(self.WALL, [(1.0, 3.996, 0.0, 2.997, "pair")])
        for p in pieces:
            self.assertGreaterEqual(p["t"][1] - p["t"][0], addon._MIN_PIECE)
            self.assertGreaterEqual(p["z"][1] - p["z"][0], addon._MIN_PIECE)
        pair = next(p for p in pieces if p["tag"] == "pair")
        self.assertEqual(pair["t"], (1.0, 4.0))          # snapped to the wall end
        self.assertEqual(pair["z"], (0.0, 3.0))
        total = sum((p["t"][1] - p["t"][0]) * (p["z"][1] - p["z"][0]) for p in pieces)
        self.assertAlmostEqual(total, 12.0)

    def test_sliver_claims_are_dropped(self):
        pieces = addon._split_wall(self.WALL, [(2.0, 2.005, 0.0, 3.0, "thin")])
        self.assertFalse(any(p["tag"] == "thin" for p in pieces))
        self.assertEqual(len(pieces), 1)

    def test_claim_between_facing_walls(self):
        a = addon._footprint_walls(addon._ccw_ring([(0, 0), (4.1, 0), (4.1, 5), (0, 5)]), 0, 3)
        b = addon._footprint_walls(addon._ccw_ring([(4.1, 0), (8, 0), (8, 3), (4.1, 3)]), 0, 3)
        east = next(w for w in a if w["normal"] == (1.0, 0.0))
        west = next(w for w in b if w["normal"] == (-1.0, 0.0))
        c = addon._wall_claim(east, west)
        self.assertAlmostEqual(c["t"][1] - c["t"][0], 3.0)       # B is only 3 m deep
        self.assertAlmostEqual(c["s"][1] - c["s"][0], 3.0)
        self.assertIsNone(addon._wall_claim(east, east))           # same direction


class TwoZones(unittest.TestCase):
    def setUp(self):
        self.m = addon._building_surface_model([unit("A", "Zone A", 0.0, 4.1),
                                                unit("B", "Zone B", 4.1, 8.0)])

    def pair(self):
        a = next(s for s in self.m["zones"]["Zone A"]["surfaces"] if s["boundary"] == "Surface")
        b = next(s for s in self.m["zones"]["Zone B"]["surfaces"] if s["name"] == a["partner"])
        return a, b

    def test_shared_wall_becomes_a_surface_pair(self):
        a, b = self.pair()
        self.assertEqual(b["partner"], a["name"])
        self.assertAlmostEqual(area(a["verts"]), 5.0 * 3.0)
        self.assertAlmostEqual(area(a["verts"]), area(b["verts"]))
        na, nb = unit_normal(a["verts"]), unit_normal(b["verts"])
        self.assertEqual(na, tuple(-c for c in nb))

    def test_exterior_walls_stay_outdoors(self):
        south = [s for s in self.m["zones"]["Zone A"]["surfaces"]
                 if s["element"] == "A-south"]
        self.assertEqual([s["boundary"] for s in south], ["Outdoors"])

    def test_no_warnings(self):
        self.assertEqual(self.m["warnings"], [])


class SameZone(unittest.TestCase):
    def test_shared_wall_inside_one_zone_becomes_internal_mass(self):
        m = addon._building_surface_model([unit("A", "Building", 0.0, 4.1),
                                           unit("B", "Building", 4.1, 8.0)])
        z = m["zones"]["Building"]
        self.assertFalse(any(s["boundary"] == "Surface" for s in z["surfaces"]))
        self.assertEqual(len(z["internal_mass"]), 1)
        self.assertAlmostEqual(z["internal_mass"][0]["area"], 15.0)


class PartialNeighbour(unittest.TestCase):
    def test_wall_is_split_into_pair_and_free_piece(self):
        m = addon._building_surface_model([unit("A", "Zone A", 0.0, 4.1),
                                           unit("B", "Zone B", 4.1, 8.0, y1=3.0)])
        east = [s for s in m["zones"]["Zone A"]["surfaces"]
                if s["type"] == "Wall" and unit_normal(s["verts"]) == (1.0, 0.0, 0.0)]
        kinds = sorted((s["boundary"], round(area(s["verts"]), 3)) for s in east)
        self.assertEqual(kinds, [("Adiabatic", 6.0), ("Surface", 9.0)])


class HorizontalPairs(unittest.TestCase):
    def test_floor_ceiling_pair_between_storeys(self):
        lower = unit("EG", "Zone EG", 0.0, 4.1)
        upper = unit("OG", "Zone OG", 0.0, 4.1, z=(3.2, 6.0))
        ring = [(0, 0), (4.1, 0), (4.1, 5), (0, 5)]
        lower["ceiling_pieces"] = [{"ring": ring, "pair": (0, "A", "Zone OG")}]
        upper["floor_pieces"] = [{"ring": ring, "pair": (0, "B", "Zone EG")}]
        m = addon._building_surface_model([lower, upper])
        ceil = next(s for s in m["zones"]["Zone EG"]["surfaces"] if s["type"] == "Ceiling")
        floor = next(s for s in m["zones"]["Zone OG"]["surfaces"] if s["type"] == "Floor")
        self.assertEqual((ceil["boundary"], ceil["partner"]), ("Surface", floor["name"]))
        self.assertEqual(floor["partner"], ceil["name"])
        self.assertEqual(unit_normal(ceil["verts"]), (0, 0, 1))
        self.assertEqual(unit_normal(floor["verts"]), (0, 0, -1))
        self.assertAlmostEqual(area(ceil["verts"]), area(floor["verts"]))


class Windows(unittest.TestCase):
    def test_window_lands_on_the_exterior_piece(self):
        win = {"pts": [(1, 0, 1), (2, 0, 1), (2, 0, 2), (1, 0, 2)], "normal": (0, -1),
               "thickness": 0.3, "element": "FE", "name": "FE", "glass_fraction": 1.0}
        m = addon._building_surface_model([unit("A", "Zone A", 0.0, 4.1, windows=[win]),
                                           unit("B", "Zone B", 4.1, 8.0)])
        z = m["zones"]["Zone A"]
        self.assertEqual(len(z["windows"]), 1)
        host = z["surfaces"][z["windows"][0]["wall"]]
        self.assertEqual(host["boundary"], "Outdoors")


if __name__ == "__main__":
    unittest.main()
