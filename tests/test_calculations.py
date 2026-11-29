"""Tests for the pure calculations (section 2) and the scene wrappers that use them.

Run from the repository root:   python -m unittest discover tests
"""
import json
import os
import types
import unittest

from _addon import addon


class UValue(unittest.TestCase):
    def test_two_layer_wall(self):
        # 20 cm concrete (λ 2.0) + 16 cm insulation (λ 0.035)
        # R = 0.13 + 0.20/2.0 + 0.16/0.035 + 0.04 = 4.84143 m²K/W
        u = addon._u_value_from_layers([(0.20, 2.0), (0.16, 0.035)])
        self.assertAlmostEqual(u, 1 / (0.13 + 0.1 + 0.16 / 0.035 + 0.04), places=10)
        self.assertAlmostEqual(u, 0.2066, places=4)

    def test_layer_order_does_not_matter(self):
        a = addon._u_value_from_layers([(0.20, 2.0), (0.16, 0.035)])
        b = addon._u_value_from_layers([(0.16, 0.035), (0.20, 2.0)])
        self.assertAlmostEqual(a, b, places=12)

    def test_missing_or_invalid_data_gives_none(self):
        self.assertIsNone(addon._u_value_from_layers([]))
        self.assertIsNone(addon._u_value_from_layers([(0.2, 0.0)]))
        self.assertIsNone(addon._u_value_from_layers([(0.2, -1.0)]))


class TransmissionHeatLoss(unittest.TestCase):
    def test_theta_int(self):
        self.assertEqual(addon._theta_int("heated"), 20.0)
        self.assertEqual(addon._theta_int("low_heated"), 15.0)
        self.assertIsNone(addon._theta_int("unheated"))

    def test_phi_t_without_thermal_bridges(self):
        # H_T 100 W/K, ΔT = 20 − (−12) = 32 K  ->  3200 W
        self.assertAlmostEqual(addon._phi_t(100.0, 250.0, 20.0, -12.0), 3200.0)

    def test_phi_t_with_thermal_bridges(self):
        # H_T,corr = 100 + 0.05 · 250 = 112.5 W/K  ->  3600 W
        self.assertAlmostEqual(addon._phi_t(100.0, 250.0, 20.0, -12.0, 0.05), 3600.0)


class Din4108_2(unittest.TestCase):
    def test_fc_table_lookup(self):
        self.assertEqual(addon._din_fc("3_2_1", 0.35, "zweifach"), 0.30)   # g ≤ 0.40
        self.assertEqual(addon._din_fc("3_2_1", 0.60, "dreifach"), 0.25)
        self.assertEqual(addon._din_fc("3_2_1", 0.60, "zweifach"), 0.25)
        self.assertEqual(addon._din_fc("unknown", 0.60, "zweifach"), 1.0)

    def test_s_vorh(self):
        # 0.25 · (1 − 0.3) · 0.6 · 0.25 = 0.02625
        self.assertAlmostEqual(addon._din_s_vorh(0.25, 0.3, 0.6, 0.25), 0.02625)

    def test_szul_residential_example(self):
        # Wohnen, no night ventilation, medium construction, region B:
        # S1 = 0.067, S2 = 0.060 − 0.231 · 0.2 = 0.0138, S3..S6 = 0
        parts = addon._din_szul_parts("wohn", "B", "ohne", "mittel", 0.6, False, f_wg=0.2)
        s1, s2, s3, s4, s5, s6, szul = parts
        self.assertAlmostEqual(s1, 0.067)
        self.assertAlmostEqual(s2, 0.0138)
        self.assertEqual((s3, s4, s5, s6), (0.0, 0.0, 0.0, 0.0))
        self.assertAlmostEqual(szul, 0.0808)

    def test_szul_optional_terms(self):
        # g ≤ 0.40 -> S3 = 0.03; f_nord 0.5 -> S5 = 0.05; passive cooling, schwer -> S6 = 0.06
        parts = addon._din_szul_parts("nichtwohn", "A", "hoch", "schwer", 0.35, True,
                                      f_wg=0.3, f_nord=0.5)
        s1, s2, s3, s4, s5, s6, szul = parts
        self.assertAlmostEqual(s1, 0.170)
        self.assertAlmostEqual(s3, 0.03)
        self.assertAlmostEqual(s5, 0.05)
        self.assertAlmostEqual(s6, 0.06)
        self.assertAlmostEqual(szul, s1 + s2 + s3 + s4 + s5 + s6)

    def test_unknown_settings_give_zero_s1(self):
        self.assertEqual(addon._din_s1_value("wohn", "ohne", "mittel", "X"), 0.0)


def _scene(**overrides):
    values = dict(
        bim_project_nutzung="wohn", bim_project_klimaregion="B",
        bim_project_nachtlueftung="erhoht", bim_project_bauart="schwer",
        bim_project_g_value=0.6, bim_project_passive_kuehlung=True,
        bim_project_sonnenschutz="3_2_1", bim_project_verglasung="dreifach",
        bim_project_frame_override=False, bim_project_frame_fraction=30.0,
    )
    values.update(overrides)
    return types.SimpleNamespace(**values)


class SceneWrappers(unittest.TestCase):
    """The section-6 wrappers must give the same results as the pure functions."""

    def test_szul_components_wrapper(self):
        scene = _scene()
        self.assertEqual(
            addon._din_szul_components(scene, 0.25, f_nord=0.2),
            addon._din_szul_parts("wohn", "B", "erhoht", "schwer", 0.6, True, 0.25, 0.0, 0.2))

    def test_s_vorh_wrapper(self):
        item = types.SimpleNamespace(has_wfr=True, net_floor_area=20.0, wfr=0.3,
                                     frame_fraction=0.25)
        self.assertAlmostEqual(addon._s_vorh(item, _scene()), 0.3 * 0.75 * 0.6 * 0.25)
        self.assertAlmostEqual(addon._s_vorh(item, _scene(bim_project_frame_override=True)),
                               0.3 * 0.70 * 0.6 * 0.25)

    def test_s_vorh_wrapper_without_wfr(self):
        item = types.SimpleNamespace(has_wfr=False, net_floor_area=20.0, wfr=0.0,
                                     frame_fraction=0.0)
        self.assertIsNone(addon._s_vorh(item, _scene()))


class Colours(unittest.TestCase):
    def test_viridis_end_points(self):
        self.assertEqual(addon._viridis_color(0.0), addon._VIRIDIS[0])
        self.assertEqual(addon._viridis_color(1.0), addon._VIRIDIS[-1])

    def test_wfr_zero_is_grey(self):
        self.assertEqual(addon._wfr_to_color(0.0), (0.55, 0.55, 0.55))


class Requirements(unittest.TestCase):
    def test_requirement_rejects_unknown_severity(self):
        with self.assertRaises(ValueError):
            addon._requirement("x", "area", "fatal", "text")

    def test_requirements_for_returns_copies(self):
        self.assertEqual(addon._requirements_for("unknown exporter"), [])


class Libraries(unittest.TestCase):
    def test_first_use_creates_empty_user_file_and_returns_builtins(self):
        path = addon._library_path("materials")
        if os.path.exists(path):
            os.remove(path)
        self.assertEqual(addon._load_library("materials"), addon._DEFAULT_LIBRARIES["materials"])
        self.assertTrue(os.path.exists(path))
        self.assertEqual(addon._load_user_library("materials"), {})

    def test_user_entries_add_to_and_override_builtins(self):
        with open(addon._library_path("materials"), "w", encoding="utf-8") as f:
            json.dump({"Test": {"lambda": 0.04}, "Beton": {"lambda": 1.65}}, f)
        lib = addon._load_library("materials")
        self.assertEqual(lib["Test"], {"lambda": 0.04})
        self.assertEqual(lib["Beton"], {"lambda": 1.65})                 # user wins
        self.assertIn("Stahlbeton", lib)                                 # built-ins stay

    def test_unreadable_file_falls_back_to_default(self):
        with open(addon._library_path("usage_profiles"), "w", encoding="utf-8") as f:
            f.write("{ not json")
        self.assertEqual(addon._load_library("usage_profiles"),
                         addon._DEFAULT_LIBRARIES["usage_profiles"])


if __name__ == "__main__":
    unittest.main()
