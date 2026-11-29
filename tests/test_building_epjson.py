"""Tests for the multi-zone EnergyPlus model and building results (milestone 4b).

Run from the repository root:   python -m unittest discover tests
"""
import os
import sqlite3
import tempfile
import unittest

from _addon import addon
from test_building_geometry import unit
from test_epjson import CLIMATE, EXTENSIBLE_ARRAYS, FIELDS

OFFICE = addon._DEFAULT_LIBRARIES["usage_profiles"]["Büro"]


def building_model(cooling=True, same_zone=False):
    units = [unit("A", "Zone A", 0.0, 4.1),
             unit("B", "Zone A" if same_zone else "Zone B", 4.1, 8.0)]
    geo = addon._building_surface_model(units)
    zones = []
    for name, z in geo["zones"].items():
        for s in z["surfaces"]:
            s["construction"] = "Wall"
        for im in z["internal_mass"]:
            im["construction"] = "Wall"
        zones.append({"name": name, "surfaces": z["surfaces"], "windows": z["windows"],
                      "internal_mass": z["internal_mass"], "net_floor_area": 20.0,
                      "profile": dict(OFFICE, heating_setpoint=21.0)})
    constructions = {"Wall": {"layers": [{"name": "Brick", "thickness": 0.2,
                                          "conductivity": 0.8, "density": 1800,
                                          "specific_heat": 1000}]}}
    settings = {"version": "26.2", "true_north": 0.0, "night_ach": 2.0,
                "day_ventilation": True, "fc": 0.25, "cooling": cooling}
    return addon._epjson_model(zones, constructions, settings, CLIMATE)


class Schema(unittest.TestCase):
    def check(self, model):
        for obj_type, objects in model.items():
            self.assertIn(obj_type, FIELDS, obj_type)
            spec = FIELDS[obj_type]
            array = EXTENSIBLE_ARRAYS.get(obj_type)
            for name, fields in objects.items():
                for key, value in fields.items():
                    if key == array:
                        for group in value:
                            self.assertTrue(set(group) <= set(spec["extensible_group"]))
                    else:
                        self.assertIn(key, set(spec["fixed"]) - {"name"}, f"{obj_type}.{key}")

    def test_two_zones_with_cooling(self):
        self.check(building_model(cooling=True))

    def test_one_zone_with_internal_mass(self):
        m = building_model(same_zone=True)
        self.check(m)
        self.assertIn("InternalMass", m)


class TwoZoneModel(unittest.TestCase):
    def setUp(self):
        self.m = building_model()

    def test_zones_and_paired_surfaces(self):
        self.assertEqual(set(self.m["Zone"]), {"Zone A", "Zone B"})
        surfaces = self.m["BuildingSurface:Detailed"]
        pairs = {n: s for n, s in surfaces.items() if s["outside_boundary_condition"] == "Surface"}
        self.assertEqual(len(pairs), 2)
        for name, s in pairs.items():
            partner = s["outside_boundary_condition_object"]
            self.assertIn(partner, surfaces)
            self.assertEqual(surfaces[partner]["outside_boundary_condition_object"], name)
            self.assertNotEqual(surfaces[partner]["zone_name"], s["zone_name"])

    def test_objects_per_zone(self):
        self.assertEqual(set(self.m["ZoneHVAC:IdealLoadsAirSystem"]),
                         {"Zone A Ideal Loads", "Zone B Ideal Loads"})
        self.assertIn("Zone A Occupancy", self.m["Schedule:Compact"])
        self.assertIn("Zone B Internal Gains", self.m["ElectricEquipment"])

    def test_cooling_uses_a_dual_setpoint(self):
        tstat = self.m["ZoneControl:Thermostat"]["Zone A Thermostat"]
        self.assertEqual(tstat["control_1_object_type"], "ThermostatSetpoint:DualSetpoint")
        self.assertEqual(self.m["Schedule:Constant"]["Zone A Cooling Setpoint"]["hourly_value"], 26.0)

    def test_heating_only_without_cooling(self):
        m = building_model(cooling=False)
        tstat = m["ZoneControl:Thermostat"]["Zone A Thermostat"]
        self.assertEqual(tstat["control_1_object_type"], "ThermostatSetpoint:SingleHeating")
        self.assertNotIn("ThermostatSetpoint:DualSetpoint", m)


class BuildingResults(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "eplusout.sql")
        con = sqlite3.connect(self.path)
        con.executescript("""
            CREATE TABLE EnvironmentPeriods (EnvironmentPeriodIndex INTEGER, EnvironmentType INTEGER);
            CREATE TABLE Time (TimeIndex INTEGER, Hour INTEGER, DayType TEXT,
                               EnvironmentPeriodIndex INTEGER, WarmupFlag INTEGER);
            CREATE TABLE ReportDataDictionary (ReportDataDictionaryIndex INTEGER, Name TEXT,
                                               KeyValue TEXT, ReportingFrequency TEXT);
            CREATE TABLE ReportData (TimeIndex INTEGER, ReportDataDictionaryIndex INTEGER, Value REAL);
            INSERT INTO EnvironmentPeriods VALUES (1, 3);
            INSERT INTO Time VALUES (1, 12, 'Monday', 1, 0), (2, 13, 'Monday', 1, 0);
            INSERT INTO ReportDataDictionary VALUES
              (1, 'Zone Operative Temperature', 'ZONE A', 'Hourly'),
              (2, 'Zone Operative Temperature', 'ZONE B', 'Hourly'),
              (3, 'Zone Ideal Loads Supply Air Total Heating Energy', 'ZONE A IDEAL LOADS', 'Hourly'),
              (4, 'Zone Ideal Loads Supply Air Total Cooling Energy', 'ZONE B IDEAL LOADS', 'Hourly');
            INSERT INTO ReportData VALUES (1, 1, 28.0), (2, 1, 25.0), (1, 2, 22.0), (2, 2, 23.0),
                                          (1, 3, 7.2e6), (2, 4, 3.6e6);
        """)
        con.commit()
        con.close()

    def test_rows_and_totals(self):
        meta = [{"name": "Zone A", "net_floor_area": 20.0}, {"name": "Zone B", "net_floor_area": 30.0}]
        rows, totals = addon._building_results(self.path, meta, 26.0, ("all", 0, 24))
        a, b = rows
        self.assertAlmostEqual(a["heating_kwh"], 2.0)
        self.assertAlmostEqual(a["heating_kwh_m2"], 0.1)
        self.assertAlmostEqual(a["overheating_kh"], 2.0)
        self.assertAlmostEqual(b["cooling_kwh"], 1.0)
        self.assertEqual(b["overheating_kh"], 0.0)
        self.assertAlmostEqual(totals["net_floor_area"], 50.0)
        self.assertAlmostEqual(totals["heating_kwh_m2"], 2.0 / 50.0)
        self.assertEqual(totals["max_operative"], 28.0)


if __name__ == "__main__":
    unittest.main()


class YearViewColours(unittest.TestCase):
    def assertColor(self, got, want):
        for a, b in zip(got, want):
            self.assertAlmostEqual(a, b, places=9)

    def test_scale_ends_and_midpoint(self):
        lo, mid, hi = addon._temp_scale(26.0)
        self.assertEqual((lo, mid, hi), (16.0, 22.0, 32.0))
        self.assertColor(addon._temp_color(lo, lo, mid, hi), addon._TEMP_COLD)
        self.assertColor(addon._temp_color(mid, lo, mid, hi), addon._TEMP_MID)
        self.assertColor(addon._temp_color(hi, lo, mid, hi), addon._TEMP_HOT)

    def test_values_outside_the_scale_are_clamped(self):
        lo, mid, hi = addon._temp_scale(25.0)
        self.assertColor(addon._temp_color(-10, lo, mid, hi), addon._TEMP_COLD)
        self.assertColor(addon._temp_color(45, lo, mid, hi), addon._TEMP_HOT)
