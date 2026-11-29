"""Tests for the EnergyPlus model writer and result evaluation (milestone 4a).

The field names of every generated object are checked against
tests/data/epjson_fields.json, extracted from the EnergyPlus 26.2 IDD.

Run from the repository root:   python -m unittest discover tests
"""
import json
import os
import sqlite3
import tempfile
import unittest

from _addon import addon
from test_bem_geometry import RING_CW, evidence

FIELDS = json.load(open(os.path.join(os.path.dirname(__file__), "data", "epjson_fields.json")))
EXTENSIBLE_ARRAYS = {"BuildingSurface:Detailed": "vertices", "Schedule:Compact": "data",
                     "ZoneHVAC:EquipmentList": "equipment", "Output:Table:SummaryReports": "reports",
                     "WindowShadingControl": "fenestration_surfaces"}

CLIMATE = {"city": "Karlsruhe", "latitude": 49.04, "longitude": 8.37, "time_zone": 1.0,
           "elevation": 112.0, "ground_temperatures": [5, 4, 5, 7, 11, 14, 16, 17, 16, 13, 9, 6]}
BRICK = [{"name": "Brick", "thickness": 0.24, "conductivity": 0.8, "density": 1800,
          "specific_heat": 1000}]


def room_model(profile=None, night_ach=2.0, fc=0.25, day_ventilation=True):
    geo = addon._room_surface_model(RING_CW, 0.0, 3.0, evidence())
    for s in geo["surfaces"]:
        s["construction"] = "Wall" if s["type"] == "Wall" else "Slab"
    for w in geo["windows"]:
        w["construction"] = "Glazing"
    constructions = {"Wall": {"layers": BRICK},
                     "Slab": {"layers": [{"name": "Concrete", "thickness": 0.2, "conductivity": 2.3,
                                          "density": 2400, "specific_heat": 1000},
                                         {"name": "Screed", "thickness": 0.05, "conductivity": 1.4}]},
                     "Glazing": {"glazing": {"u": 1.1, "g": 0.5}}}
    profile = dict(profile or addon._DEFAULT_LIBRARIES["usage_profiles"]["Büro"],
                   heating_setpoint=(profile or {}).get("heating_setpoint", 21.0))
    room = {"surfaces": geo["surfaces"], "windows": geo["windows"], "net_floor_area": 20.0}
    settings = {"version": "26.2", "true_north": 0.0, "night_ach": night_ach,
                "fc": fc, "day_ventilation": day_ventilation}
    return addon._epjson_room_model(room, constructions, profile, settings, CLIMATE)


class SchemaFields(unittest.TestCase):
    def test_every_object_and_field_exists_in_energyplus(self):
        model = room_model()
        for obj_type, objects in model.items():
            self.assertIn(obj_type, FIELDS, f"unknown object type {obj_type}")
            spec = FIELDS[obj_type]
            allowed = set(spec["fixed"]) - {"name"}
            array = EXTENSIBLE_ARRAYS.get(obj_type)
            for name, fields in objects.items():
                for key, value in fields.items():
                    if key == array:
                        for group in value:
                            self.assertTrue(set(group) <= set(spec["extensible_group"]),
                                            f"{obj_type}.{key}: {set(group) - set(spec['extensible_group'])}")
                    else:
                        self.assertIn(key, allowed, f"{obj_type} '{name}': unknown field {key}")

    def test_model_is_json_serialisable(self):
        json.dumps(room_model())


class Content(unittest.TestCase):
    def setUp(self):
        self.m = room_model()

    def test_surfaces_and_windows(self):
        surfaces = self.m["BuildingSurface:Detailed"]
        self.assertEqual(len(surfaces), 6)
        windows = self.m["FenestrationSurface:Detailed"]
        self.assertEqual(len(windows), 1)
        win = next(iter(windows.values()))
        self.assertIn(win["building_surface_name"], surfaces)
        self.assertEqual(surfaces[win["building_surface_name"]]["outside_boundary_condition"],
                         "Outdoors")
        self.assertEqual(win["number_of_vertices"], 4)

    def test_constructions_reference_existing_materials(self):
        materials = set(self.m["Material"]) | set(self.m.get("Material:NoMass", {})) \
            | set(self.m["WindowMaterial:SimpleGlazingSystem"])
        for con in self.m["Construction"].values():
            for layer in con.values():
                self.assertIn(layer, materials)

    def test_layer_without_mass_becomes_no_mass(self):
        self.assertIn("Screed R0.036", self.m["Material:NoMass"])

    def test_gains_use_net_floor_area(self):
        gains = self.m["ElectricEquipment"]["Internal Gains"]
        self.assertAlmostEqual(gains["design_level"], (4 + 6 + 3) * 20.0)

    def test_office_occupancy_schedule(self):
        data = [d["field"] for d in self.m["Schedule:Compact"]["Occupancy"]["data"]]
        self.assertEqual(data, ["Through: 12/31", "For: Weekdays", "Until: 07:00", 0,
                                "Until: 18:00", 1, "Until: 24:00", 0,
                                "For: AllOtherDays", "Until: 24:00", 0])

    def test_night_ventilation(self):
        data = [d["field"] for d in self.m["Schedule:Compact"]["Night Ventilation"]["data"]]
        self.assertEqual(data[2:], ["Until: 06:00", 1, "Until: 23:00", 0, "Until: 24:00", 1])
        night = self.m["ZoneVentilation:DesignFlowRate"]["Night Ventilation"]
        self.assertEqual(night["minimum_indoor_temperature"], addon._NIGHT_VENT_MIN_TEMP)
        self.assertEqual(self.m["ZoneVentilation:DesignFlowRate"]["Night Ventilation"]
                         ["air_changes_per_hour"], 2.0)
        self.assertNotIn("Night Ventilation",
                         room_model(night_ach=0.0).get("ZoneVentilation:DesignFlowRate", {}))

    def test_sun_shading_switches_to_g_times_fc(self):
        shaded = self.m["WindowMaterial:SimpleGlazingSystem"]["Glazing shaded"]
        self.assertAlmostEqual(shaded["solar_heat_gain_coefficient"], 0.5 * 0.25)
        ctrl = self.m["WindowShadingControl"]["Sun Shading 1"]
        self.assertEqual(ctrl["shading_type"], "SwitchableGlazing")
        self.assertEqual(ctrl["construction_with_shading_name"], "Glazing shaded")
        self.assertEqual(ctrl["setpoint"], addon._SHADING_SETPOINT)
        windows = set(self.m["FenestrationSurface:Detailed"])
        self.assertTrue({f["fenestration_surface_name"] for f in ctrl["fenestration_surfaces"]}
                        <= windows)

    def test_no_shading_without_fc(self):
        for fc in (None, 1.0):
            m = room_model(fc=fc)
            self.assertNotIn("WindowShadingControl", m)
            self.assertNotIn("Glazing shaded", m["WindowMaterial:SimpleGlazingSystem"])

    def test_day_ventilation(self):
        day = self.m["ZoneVentilation:DesignFlowRate"]["Day Ventilation"]
        self.assertEqual(day["air_changes_per_hour"], addon._DAY_VENT_ACH)
        self.assertEqual(day["minimum_indoor_temperature"], addon._DAY_VENT_MIN_TEMP)
        self.assertEqual(day["delta_temperature"], 0)
        data = [d["field"] for d in self.m["Schedule:Compact"]["Day Ventilation"]["data"]]
        self.assertEqual(data[2:], ["Until: 06:00", 0, "Until: 23:00", 1, "Until: 24:00", 0])
        m = room_model(day_ventilation=False, night_ach=0.0)
        self.assertNotIn("ZoneVentilation:DesignFlowRate", m)

    def test_heating_only_ideal_loads(self):
        self.assertEqual(self.m["Schedule:Constant"]["Heating Setpoint"]["hourly_value"], 21.0)
        self.assertIn("ZoneHVAC:IdealLoadsAirSystem", self.m)

    def test_unheated_room_is_free_floating(self):
        m = room_model(profile=dict(addon._DEFAULT_LIBRARIES["usage_profiles"]["Unbeheizt"],
                                    heating_setpoint=None))
        for obj in ("ZoneControl:Thermostat", "ZoneHVAC:IdealLoadsAirSystem", "ElectricEquipment"):
            self.assertNotIn(obj, m)

    def test_ground_temperatures(self):
        g = self.m["Site:GroundTemperature:BuildingSurface"]["Site:GroundTemperature:BuildingSurface 1"]
        self.assertEqual(g["july_ground_temperature"], 16)


class Helpers(unittest.TestCase):
    def test_epw_ground_temperatures_take_the_deepest_set(self):
        shallow = ",".join(str(v) for v in range(1, 13))
        deep = ",".join(str(v) for v in [9.0] * 12)
        header = ["LOCATION,X,,DEU,,1,49,8,1,100",
                  f"GROUND TEMPERATURES,2,.5,,,,{shallow},4,,,,{deep}"]
        self.assertEqual(addon._parse_epw_ground_temperatures(header), [9.0] * 12)
        one = [f"GROUND TEMPERATURES,1,.5,,,,{shallow}"]
        self.assertEqual(addon._parse_epw_ground_temperatures(one), list(range(1, 13)))
        self.assertIsNone(addon._parse_epw_ground_temperatures(["GROUND TEMPERATURES,0"]))

    def test_rotation_to_true_north(self):
        # true north points along model +X (90° clockwise from +Y) -> +X becomes +Y
        (x, y, z), = addon._rotate_to_true_north([(1.0, 0.0, 2.0)], 90.0)
        self.assertAlmostEqual(x, 0.0)
        self.assertAlmostEqual(y, 1.0)
        self.assertEqual(z, 2.0)

    def test_u_matched_layers_hit_the_target(self):
        for u in (0.15, 0.28, 0.5):
            self.assertAlmostEqual(addon._layers_u(addon._u_matched_layers(u, "Wall")), u, places=6)
        thin = addon._u_matched_layers(3.0, "Wall")             # massive layer alone is too good
        self.assertEqual(len(thin), 1)                          # -> single no-mass layer
        self.assertAlmostEqual(addon._layers_u(thin), 3.0, places=6)

    def test_model_ua(self):
        geo = addon._room_surface_model(RING_CW, 0.0, 3.0, evidence())
        for s in geo["surfaces"]:
            s["construction"] = "W"
        for w in geo["windows"]:
            w["construction"] = "G"
        cons = {"W": {"layers": [{"name": "x", "r_value": 1 / 0.5 - 0.17}]},
                "G": {"glazing": {"u": 1.0, "g": 0.5}}}
        room = {"surfaces": geo["surfaces"], "windows": geo["windows"]}
        win = addon._surface_area(geo["windows"][0]["verts"])
        south = 4.2 * 3.0                         # exterior wall incl. window
        floor = 4.2 * 5.4                         # ground floor
        expected = 0.5 * (south - win) + 1.0 * win + 0.5 * floor
        self.assertAlmostEqual(addon._model_ua(room, cons), expected, places=6)

    def test_halve_layers(self):
        half = addon._halve_layers(BRICK + [{"name": "Door", "r_value": 0.4}])
        self.assertAlmostEqual(half[0]["thickness"], 0.12)
        self.assertAlmostEqual(half[1]["r_value"], 0.2)
        self.assertEqual(BRICK[0]["thickness"], 0.24)          # input untouched

    def test_parse_err(self):
        text = ("   ** Warning ** something\n   ** Severe  ** bad surface\n"
                "   **  Fatal  ** stopped\n   EnergyPlus Terminated--Fatal Error Detected.")
        ok, n_severe, n_warn, msgs = addon._parse_eplus_err(text)
        self.assertFalse(ok)
        self.assertEqual((n_severe, n_warn), (2, 1))
        self.assertEqual(msgs[0], "bad surface")
        self.assertTrue(addon._parse_eplus_err("EnergyPlus Completed Successfully-- 0 Warning")[0])


class OverheatingDegreeHours(unittest.TestCase):
    ROWS = [("Monday", 12, 28.0), ("Monday", 3, 27.0), ("Sunday", 12, 29.0), ("Monday", 19, 30.0)]

    def test_residential_counts_all_hours(self):
        kh, hours, t_max = addon._overheating_degree_hours(self.ROWS, 26.0, ("all", 0, 24))
        self.assertEqual((kh, hours, t_max), (2 + 1 + 3 + 4, 4, 30.0))

    def test_non_residential_counts_weekdays_7_to_18(self):
        kh, hours, _ = addon._overheating_degree_hours(self.ROWS, 26.0, ("weekdays", 7, 18))
        self.assertEqual((kh, hours), (2.0, 1))           # only Monday 11-12 h

    def test_hour_ending_convention(self):
        usage = ("weekdays", 7, 18)
        self.assertFalse(addon._in_usage_time("Monday", 7, usage))    # 6-7 h
        self.assertTrue(addon._in_usage_time("Monday", 8, usage))     # 7-8 h
        self.assertTrue(addon._in_usage_time("Monday", 18, usage))    # 17-18 h
        self.assertFalse(addon._in_usage_time("Monday", 19, usage))


class SqlResults(unittest.TestCase):
    """A tiny stand-in for eplusout.sql with the tables the reader uses."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "eplusout.sql")
        con = sqlite3.connect(self.path)
        con.executescript("""
            CREATE TABLE EnvironmentPeriods (EnvironmentPeriodIndex INTEGER, EnvironmentType INTEGER);
            CREATE TABLE Time (TimeIndex INTEGER, Hour INTEGER, DayType TEXT,
                               EnvironmentPeriodIndex INTEGER, WarmupFlag INTEGER);
            CREATE TABLE ReportDataDictionary (ReportDataDictionaryIndex INTEGER, Name TEXT,
                                               KeyValue TEXT, ReportingFrequency TEXT);
            CREATE TABLE ReportData (TimeIndex INTEGER, ReportDataDictionaryIndex INTEGER, Value REAL);
            INSERT INTO EnvironmentPeriods VALUES (1, 3), (2, 1);
            INSERT INTO ReportDataDictionary VALUES
                (1, 'Zone Operative Temperature', 'ROOM', 'Hourly'),
                (2, 'Zone Ideal Loads Supply Air Total Heating Energy', 'ROOM IDEAL LOADS', 'Hourly');
        """)
        rows = [(1, 12, "Monday", 1, 0, 28.0, 0.0),     # counted
                (2, 13, "Monday", 1, 0, 25.0, 3.6e6),   # below θ_b, 1 kWh heating
                (3, 12, "Monday", 1, 1, 40.0, 0.0),     # warm-up: ignored
                (4, 12, "Monday", 2, 0, 40.0, 0.0)]     # design day: ignored
        for t, h, d, env, warm, op, heat in rows:
            con.execute("INSERT INTO Time VALUES (?,?,?,?,?)", (t, h, d, env, warm))
            con.execute("INSERT INTO ReportData VALUES (?,?,?)", (t, 1, op))
            con.execute("INSERT INTO ReportData VALUES (?,?,?)", (t, 2, heat))
        con.commit()
        con.close()

    def test_room_results(self):
        r = addon._room_results(self.path, 26.0, ("all", 0, 24), 20.0)
        self.assertEqual(r["n_hours"], 2)
        self.assertAlmostEqual(r["overheating_kh"], 2.0)
        self.assertEqual(r["hours_above"], 1)
        self.assertAlmostEqual(r["heating_kwh"], 1.0)
        self.assertAlmostEqual(r["heating_kwh_m2"], 0.05)


if __name__ == "__main__":
    unittest.main()
