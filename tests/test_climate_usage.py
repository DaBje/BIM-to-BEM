"""Tests for milestone 3: climate (EPW) and usage profiles.

Run from the repository root:   python -m unittest discover tests
"""
import unittest

from _addon import addon
from test_readiness import Ent, ids, run, space

EPW_LINE = "LOCATION,Karlsruhe,BW,DEU,IWEC Data,107270,49.04,8.37,1.0,112.0"
KARLSRUHE = addon._parse_epw_location(EPW_LINE)


class Epw(unittest.TestCase):
    def test_parse_location(self):
        self.assertEqual(KARLSRUHE["city"], "Karlsruhe")
        self.assertEqual(KARLSRUHE["wmo"], "107270")
        self.assertAlmostEqual(KARLSRUHE["latitude"], 49.04)
        self.assertAlmostEqual(KARLSRUHE["longitude"], 8.37)
        self.assertEqual(KARLSRUHE["time_zone"], 1.0)
        self.assertEqual(KARLSRUHE["elevation"], 112.0)

    def test_not_an_epw(self):
        self.assertIsNone(addon._parse_epw_location("hello,world"))
        self.assertIsNone(addon._parse_epw_location(""))
        self.assertIsNone(addon._parse_epw_location("LOCATION,a,b,c,d,e,north,east,1,2"))


class Geography(unittest.TestCase):
    def test_dms_to_deg(self):
        self.assertAlmostEqual(addon._dms_to_deg((49, 0, 36)), 49.01)
        self.assertAlmostEqual(addon._dms_to_deg((8, 22, 12, 500000)), 8.3701389, places=6)
        self.assertAlmostEqual(addon._dms_to_deg((-33, -52, -12)), -33.87)
        self.assertIsNone(addon._dms_to_deg(None))

    def test_distance(self):
        # Karlsruhe -> Stuttgart is roughly 62 km
        self.assertAlmostEqual(addon._distance_km(49.0069, 8.4037, 48.7758, 9.1829), 62, delta=2)
        self.assertAlmostEqual(addon._distance_km(49.0, 8.0, 49.0, 8.0), 0.0)


class Setpoints(unittest.TestCase):
    OFFICE = addon._DEFAULT_LIBRARIES["usage_profiles"]["Büro"]

    def test_condition_wins_over_profile(self):
        self.assertEqual(addon._zone_heating_setpoint(self.OFFICE, "heated"), 21.0)
        self.assertEqual(addon._zone_heating_setpoint(self.OFFICE, "low_heated"), 15.0)
        self.assertIsNone(addon._zone_heating_setpoint(self.OFFICE, "unheated"))

    def test_profile_psets(self):
        values = addon._profile_pset_values("Büro", self.OFFICE, "heated", "typical: Büro")
        own = values[addon._PROFILE_PSET]
        self.assertEqual(own["ProfileName"], "Büro")
        self.assertEqual(own["HeatingSetpoint"], 21.0)
        self.assertEqual(own["CoolingSetpoint"], 26.0)
        self.assertEqual(own["Assignment"], "chosen")
        self.assertEqual(values["Pset_SpaceThermalRequirements"],
                         {"SpaceTemperatureWinterMin": 21.0, "SpaceTemperatureSummerMax": 26.0})

    def test_unheated_zone_has_no_heating_setpoint(self):
        values = addon._profile_pset_values("Büro", self.OFFICE, "unheated", "x")
        self.assertIsNone(values["Pset_SpaceThermalRequirements"]["SpaceTemperatureWinterMin"])


class Profiles(unittest.TestCase):
    LIB = addon._DEFAULT_LIBRARIES["usage_profiles"]

    def match(self, name):
        found = addon._library_match(self.LIB, name)
        return found[0] if found else None

    def test_suggestions_from_usage_names(self):
        self.assertEqual(self.match("Büro"), "Büro")
        self.assertEqual(self.match("Einzelbüro"), "Büro")
        self.assertEqual(self.match("Wohnzimmer"), "Wohnen")
        self.assertEqual(self.match("Schlafzimmer"), "Wohnen")
        self.assertEqual(self.match("Flur"), "Verkehrsfläche")
        self.assertEqual(self.match("Bad"), "Sanitär")
        self.assertEqual(self.match("Abstellraum"), "Lager/Nebenraum")
        self.assertIsNone(self.match("Sporthalle"))

    def test_daily_gains_order_of_magnitude(self):
        def daily(p):
            hours = p["occupancy_end"] - p["occupancy_start"]
            return hours * (p["people_gain"] + p["equipment_gain"] + p["lighting_gain"])
        self.assertAlmostEqual(daily(self.LIB["Wohnen"]), 100.8, places=1)   # ≈ 100 Wh/(m²·d)
        self.assertAlmostEqual(daily(self.LIB["Büro"]), 143.0, places=1)     # ≈ 144 Wh/(m²·d)

    def test_dominant(self):
        self.assertEqual(addon._dominant([("a", 10.0), ("b", 15.0), ("a", 6.0)]), "a")
        self.assertIsNone(addon._dominant([]))


class ClimateAndUsageChecks(unittest.TestCase):
    def site(self, lat, lon):
        return Ent({"IfcSite"}, RefLatitude=lat, RefLongitude=lon)

    def test_missing_climate_is_an_error(self):
        findings = run([space()])
        missing = [f for f in findings if f["id"] == "climate_file"]
        self.assertEqual(missing[0]["severity"], "error")

    def test_station_near_site(self):
        found = ids(run([space()], climate=KARLSRUHE,
                        IfcSite=[self.site((49, 0, 36), (8, 24, 0))]))
        self.assertNotIn("climate_file", found)
        self.assertNotIn("climate_location", found)

    def test_station_far_from_site(self):
        findings = run([space()], climate=KARLSRUHE,
                       IfcSite=[self.site((53, 33, 0), (9, 59, 0))])    # Hamburg
        far = [f for f in findings if f["id"] == "climate_location"]
        self.assertEqual(len(far), 1)
        self.assertIn("km from the site", far[0]["message"])

    def test_site_without_coordinates(self):
        self.assertIn("climate_location", ids(run([space()], climate=KARLSRUHE,
                                                  IfcSite=[self.site(None, None)])))

    def test_zone_without_profile(self):
        member = space(name="R1")
        zone = Ent({"IfcZone"}, Name="beheizt Büro", Description=addon._BEM_ZONE_TAG,
                   IsGroupedBy=[Ent({"IfcRelAssignsToGroup"}, RelatedObjects=[member])])
        findings = run([member], IfcZone=[zone])
        missing = [f for f in findings if f["id"] == "zone_profile"]
        self.assertEqual(missing[0]["guids"], [member.GlobalId])

    def test_zone_with_profile(self):
        zone = Ent({"IfcZone"}, {addon._PROFILE_PSET: {"ProfileName": "Büro"}},
                   Name="Z", Description=addon._BEM_ZONE_TAG, IsGroupedBy=[])
        self.assertNotIn("zone_profile", ids(run([space()], IfcZone=[zone])))

    def test_other_zones_are_ignored(self):
        zone = Ent({"IfcZone"}, Name="Brandabschnitt", Description="fire", IsGroupedBy=[])
        self.assertNotIn("zone_profile", ids(run([space()], IfcZone=[zone])))


if __name__ == "__main__":
    unittest.main()
