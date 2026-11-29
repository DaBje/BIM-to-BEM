"""Tests for the EnergyPlus surface geometry built from a zone footprint (milestone 4).

Room used throughout: inner faces 0..4 m (x) by 0..5 m (y), 0..3 m high.
South wall exterior (T = 0.30 m), the other walls interior (T = 0.20 m).
Footprint as DIN V 18599-1 places it: exterior wall at its outer face (y = -0.30),
interior walls at their midplane (offset 0.10 m).

Run from the repository root:   python -m unittest discover tests
"""
import math
import unittest

from _addon import addon

RING_CW = [(-0.1, -0.3), (-0.1, 5.1), (4.1, 5.1), (4.1, -0.3)]   # clockwise on purpose


def face(a, b, normal, thickness, external, element):
    return {"seg": (a, b), "normal": normal, "thickness": thickness,
            "external": external, "element": element}


def evidence(**overrides):
    ev = {
        "walls": [
            face((0, 0), (4, 0), (0, -1), 0.30, True, "AW-south"),
            face((4, 0), (4, 5), (1, 0), 0.20, False, "IW-east"),
            face((0, 5), (4, 5), (0, 1), 0.20, False, "IW-north"),
            face((0, 0), (0, 5), (-1, 0), 0.20, False, "IW-west"),
        ],
        "windows": [{"pts": [(1.0, 0.0, 0.9), (2.5, 0.0, 0.9), (2.5, 0.0, 2.2), (1.0, 0.0, 2.2)],
                     "normal": (0, -1), "thickness": 0.30, "element": "FE-1",
                     "kind": "Window", "glass_fraction": 0.7, "name": "FE-1"}],
        "floors": [{"external": True, "earth": True, "area": 20.0, "element": "BP"}],
        "ceilings": [{"external": False, "area": 20.0, "element": "DE"}],
    }
    ev.update(overrides)
    return ev


def unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(round(c / n, 6) for c in v)


def area(verts):
    return 0.5 * math.sqrt(sum(c * c for c in addon._newell_normal(verts)))


class Orientation(unittest.TestCase):
    def setUp(self):
        self.model = addon._room_surface_model(RING_CW, 0.0, 3.0, evidence())
        self.walls = [s for s in self.model["surfaces"] if s["type"] == "Wall"]

    def test_ring_becomes_counterclockwise(self):
        self.assertGreater(addon._signed_area_2d(addon._ccw_ring(RING_CW)), 0)

    def test_wall_normals_point_outward(self):
        centre = (2.0, 2.4)
        for w in self.walls:
            n = addon._newell_normal(w["verts"])
            mid = [sum(v[i] for v in w["verts"]) / 4 for i in range(2)]
            to_out = (mid[0] - centre[0], mid[1] - centre[1])
            self.assertGreater(n[0] * to_out[0] + n[1] * to_out[1], 0)
            self.assertAlmostEqual(n[2], 0.0)

    def test_floor_faces_down_and_ceiling_up(self):
        floor = next(s for s in self.model["surfaces"] if s["type"] == "Floor")
        ceil = next(s for s in self.model["surfaces"] if s["type"] in ("Ceiling", "Roof"))
        self.assertEqual(unit(addon._newell_normal(floor["verts"])), (0, 0, -1))
        self.assertEqual(unit(addon._newell_normal(ceil["verts"])), (0, 0, 1))

    def test_first_vertex_is_upper_left(self):
        for w in self.walls:
            ul, ll = w["verts"][0], w["verts"][1]
            self.assertEqual(ul[2], 3.0)
            self.assertEqual(ll[2], 0.0)


class BoundaryConditions(unittest.TestCase):
    def setUp(self):
        self.model = addon._room_surface_model(RING_CW, 0.0, 3.0, evidence())
        self.by_element = {s["element"]: s for s in self.model["surfaces"]}

    def test_exterior_wall_outdoors_with_its_construction(self):
        self.assertEqual(self.by_element["AW-south"]["boundary"], "Outdoors")

    def test_interior_walls_adiabatic(self):
        for name in ("IW-east", "IW-north", "IW-west"):
            self.assertEqual(self.by_element[name]["boundary"], "Adiabatic", name)

    def test_floor_on_ground_ceiling_adiabatic(self):
        self.assertEqual(self.by_element["BP"]["boundary"], "Ground")
        self.assertEqual(self.by_element["DE"]["boundary"], "Adiabatic")
        self.assertEqual(self.by_element["DE"]["type"], "Ceiling")

    def test_external_roof(self):
        m = addon._room_surface_model(RING_CW, 0.0, 3.0, evidence(
            ceilings=[{"external": True, "area": 20.0, "element": "DA"}]))
        roof = next(s for s in m["surfaces"] if s["element"] == "DA")
        self.assertEqual((roof["type"], roof["boundary"]), ("Roof", "Outdoors"))

    def test_inner_face_placement_also_matches(self):
        """ASHRAE 140 / VDI 2078 put the boundary on the inner face (depth 0)."""
        inner_ring = [(0, 0), (4, 0), (4, 5), (0, 5)]
        m = addon._room_surface_model(inner_ring, 0.0, 3.0, evidence())
        south = next(s for s in m["surfaces"] if s["element"] == "AW-south")
        self.assertEqual(south["boundary"], "Outdoors")

    def test_far_away_face_does_not_match(self):
        wall = addon._footprint_walls(addon._ccw_ring(RING_CW), 0, 3)[0]
        far = face((0, -2), (4, -2), (0, -1), 0.30, True, "other room")
        self.assertEqual(addon._edge_face_overlap(wall, far), 0.0)


class Windows(unittest.TestCase):
    def test_window_on_the_exterior_wall_with_glass_fraction(self):
        m = addon._room_surface_model(RING_CW, 0.0, 3.0, evidence())
        self.assertEqual(m["warnings"], [])
        win = m["windows"][0]
        self.assertEqual(m["surfaces"][win["wall"]]["element"], "AW-south")
        self.assertAlmostEqual(area(win["verts"]), 1.5 * 1.3 * 0.7, places=6)
        self.assertEqual(unit(addon._newell_normal(win["verts"])), (0, -1, 0))
        self.assertTrue(all(abs(v[1] + 0.3) < 1e-9 for v in win["verts"]))   # in the wall plane

    def test_window_in_interior_wall_is_reported(self):
        ev = evidence(windows=[{"pts": [(4, 1, 1), (4, 2, 1), (4, 2, 2), (4, 1, 2)],
                                "normal": (1, 0), "thickness": 0.2, "element": "X",
                                "name": "Innenfenster"}])
        m = addon._room_surface_model(RING_CW, 0.0, 3.0, ev)
        self.assertEqual(m["windows"], [])
        self.assertIn("interior", m["warnings"][0])

    def test_window_without_glass_is_not_created(self):
        walls = addon._footprint_walls(addon._ccw_ring(RING_CW), 0, 3)
        wall = next(w for w in walls if w["normal"] == (0.0, -1.0))
        pts = [(1, -0.3, 1), (2, -0.3, 1), (2, -0.3, 2), (1, -0.3, 2)]
        self.assertIsNone(addon._window_rect(wall, pts, glass_fraction=0.0))
        self.assertIsNone(addon._window_rect(wall, pts, glass_fraction=0.0001))
        self.assertIsNotNone(addon._window_rect(wall, pts, glass_fraction=0.5))

    def test_window_is_clipped_to_its_wall(self):
        walls = addon._footprint_walls(addon._ccw_ring(RING_CW), 0, 3)
        wall = next(w for w in walls if w["normal"] == (0.0, -1.0))          # south
        rect = addon._window_rect(wall, [(-5, -0.3, -1), (50, -0.3, 9)])
        us = [v[0] for v in rect]
        self.assertGreaterEqual(min(us), -0.1)
        self.assertLessEqual(max(us), 4.1)
        zs = [v[2] for v in rect]
        self.assertGreaterEqual(min(zs), 0.0)
        self.assertLessEqual(max(zs), 3.0)


class PartyWalls(unittest.TestCase):
    """Row houses: this house's east wall (inner face x = 4, T = 0.20) stands
    back to back with the neighbour's west wall (inner face x = 4.42, T = 0.20,
    2 cm joint)."""
    OWN = face((4, 0), (4, 5), (1, 0), 0.20, True, "EG-A-02-3")

    def neighbour(self, x=4.42, normal=(-1, 0), y=(0, 5)):
        return dict(face((x, y[0]), (x, y[1]), normal, 0.20, True, "EG-A-03-1"), space="03.1")

    def test_back_to_back_walls_are_party_walls(self):
        partner = addon._party_wall_partner(self.OWN, [self.neighbour()])
        self.assertEqual(partner["element"], "EG-A-03-1")

    def test_wall_with_nothing_behind_stays_exterior(self):
        self.assertIsNone(addon._party_wall_partner(self.OWN, []))

    def test_same_direction_is_not_a_partner(self):
        self.assertIsNone(addon._party_wall_partner(self.OWN, [self.neighbour(normal=(1, 0))]))

    def test_too_far_away_is_not_a_partner(self):
        self.assertIsNone(addon._party_wall_partner(self.OWN, [self.neighbour(x=6.0)]))

    def test_wall_on_another_storey_is_not_a_partner(self):
        own = dict(self.OWN, z=(0.0, 2.8))
        basement = dict(self.neighbour(), z=(-3.0, -0.2), element="Keller-A-01-3")
        upstairs = dict(self.neighbour(), z=(0.0, 2.8))
        self.assertIsNone(addon._party_wall_partner(own, [basement]))
        self.assertEqual(addon._party_wall_partner(own, [basement, upstairs])["element"],
                         "EG-A-03-1")

    def test_nearest_opposite_wall_is_reported_even_when_too_far(self):
        far = self.neighbour(x=5.0)
        self.assertIsNone(addon._party_wall_partner(self.OWN, [far]))
        dist, other = addon._opposite_walls(self.OWN, [far])[0]
        self.assertAlmostEqual(dist, 1.0)

    def test_wall_lying_against_the_outer_face(self):
        own = dict(self.OWN, z=(0.0, 2.8))
        # neighbour wall block from x = 4.22 (2 cm joint) to 4.42, full length and height
        block = [(x, y, z) for x in (4.22, 4.42) for y in (0, 5) for z in (0, 2.8)]
        ov_u, ov_z = addon._face_contact(own, block)
        self.assertAlmostEqual(ov_u, 5.0)
        self.assertAlmostEqual(ov_z, 2.8)

    def test_perpendicular_wall_at_the_corner_is_no_contact(self):
        own = dict(self.OWN, z=(0.0, 2.8))
        # wall running outward from the corner: only its thin end touches the face line
        corner = [(x, y, z) for x in (4.2, 6.0) for y in (4.8, 5.0) for z in (0, 2.8)]
        ov_u, _ = addon._face_contact(own, corner)
        self.assertLess(ov_u, 0.5)

    def test_corner_contact_is_not_a_partner(self):
        self.assertIsNone(addon._party_wall_partner(self.OWN, [self.neighbour(y=(4.8, 9))]))

    def test_party_wall_becomes_adiabatic_surface(self):
        party = dict(self.OWN, external=False, party=True)
        walls = [face((0, 0), (4, 0), (0, -1), 0.30, True, "AW-south"), party,
                 face((0, 5), (4, 5), (0, 1), 0.20, False, "IW-north"),
                 face((0, 0), (0, 5), (-1, 0), 0.20, False, "IW-west")]
        ring = [(-0.1, -0.3), (4.2, -0.3), (4.2, 5.1), (-0.1, 5.1)]      # east edge at outer face
        m = addon._room_surface_model(ring, 0.0, 3.0, evidence(walls=walls))
        east = next(s for s in m["surfaces"] if s["element"] == "EG-A-02-3")
        self.assertEqual(east["boundary"], "Adiabatic")
        self.assertTrue(east["party"])


if __name__ == "__main__":
    unittest.main()
