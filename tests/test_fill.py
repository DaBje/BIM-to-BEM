"""Tests for milestone 2: what can be filled in, and writing it into the IFC.

Run from the repository root:   python -m unittest discover tests
"""
import itertools
import unittest

from _addon import addon
from test_readiness import Ent, FakeUE, boundary, material, space, wall_with_layers

_pset_ids = itertools.count(1000)


class FakePset:
    def __init__(self, owner, name):
        self.owner, self.name, self._id = owner, name, next(_pset_ids)

    def id(self):
        return self._id


class FakeModel:
    """Holds the fake property sets so by_id can find them."""

    def __init__(self):
        self.psets = {}

    def by_id(self, i):
        return self.psets[i]


class FakePsetApi:
    """Stand-in for ifcopenshell.api.pset working on Ent._psets."""

    def __init__(self, model):
        self.model = model
        self.calls = []

    def add_pset(self, model, product, name):
        pset = FakePset(product, name)
        model.psets[pset.id()] = pset
        if not hasattr(product, "_pset_ids"):
            product._pset_ids = {}
        product._pset_ids[name] = pset.id()
        product._psets.setdefault(name, {})
        self.calls.append(("add", name))
        return pset

    def edit_pset(self, model, pset, properties):
        data = pset.owner._psets.setdefault(pset.name, {})
        for k, v in properties.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        self.calls.append(("edit", pset.name, dict(properties)))

    def remove_pset(self, model, product, pset):
        product._psets.pop(pset.name, None)
        product._pset_ids.pop(pset.name, None)


def register_existing(model, entity):
    """Give pre-existing psets of a fake entity ids the fake model knows."""
    entity._pset_ids = {}
    for name in entity._psets:
        p = FakePset(entity, name)
        model.psets[p.id()] = p
        entity._pset_ids[name] = p.id()


def ctx_for(spaces):
    return {"model": None, "ue": FakeUE(), "spaces": spaces,
            "unit_scale": 1.0, "np": None, "placement": None}


class Candidates(unittest.TestCase):
    def test_material_lists_only_missing_fields(self):
        wool = material("Mineral wool", lam=0.035)
        wall = wall_with_layers((0.16, wool))
        found = addon._fill_candidates(ctx_for([space(boundary(wall))]))
        mats = [c for c in found if c["category"] == "material"]
        self.assertEqual(len(mats), 1)
        self.assertEqual(mats[0]["missing"], ["density", "heat_capacity"])
        self.assertIs(mats[0]["target"], wool)

    def test_windows_of_one_type_are_grouped_on_the_type(self):
        wtype = Ent({"IfcWindowType"}, Name="Fenster-Typ A")
        w1 = Ent({"IfcWindow"}, {"Pset_WindowCommon": {"IsExternal": True}}, type_obj=wtype)
        w2 = Ent({"IfcWindow"}, {"Pset_WindowCommon": {"IsExternal": True}}, type_obj=wtype)
        found = addon._fill_candidates(ctx_for([space(boundary(w1), boundary(w2))]))
        openings = [c for c in found if c["category"] == "opening"]
        self.assertEqual(len(openings), 1)
        self.assertIs(openings[0]["target"], wtype)
        self.assertEqual(sorted(openings[0]["guids"]), sorted([w1.GlobalId, w2.GlobalId]))
        self.assertEqual(openings[0]["missing"], ["u", "g"])

    def test_opaque_element_without_u_or_layers(self):
        bare = Ent({"IfcWall"}, {"Pset_WallCommon": {"IsExternal": True}}, Name="Bare")
        found = addon._fill_candidates(ctx_for([space(boundary(bare))]))
        self.assertEqual([(c["category"], c["missing"]) for c in found], [("opaque", ["u"])])

    def test_complete_model_has_nothing_to_fill(self):
        brick = material("Brick", lam=0.8, rho=1800, c=1000)
        wall = wall_with_layers((0.24, brick))
        self.assertEqual(addon._fill_candidates(ctx_for([space(boundary(wall))])), [])


class PsetMapping(unittest.TestCase):
    def test_material_fields(self):
        mat = Ent({"IfcMaterial"})
        self.assertEqual(addon._fill_psets(mat, {"lambda": 0.04, "density": 30.0, "heat_capacity": 1030.0}),
                         {"Pset_MaterialThermal": {"ThermalConductivity": 0.04,
                                                   "SpecificHeatCapacity": 1030.0},
                          "Pset_MaterialCommon": {"MassDensity": 30.0}})

    def test_u_goes_to_the_class_specific_pset(self):
        self.assertEqual(addon._fill_psets(Ent({"IfcWindowType"}), {"u": 0.9, "g": 0.5}),
                         {"Pset_WindowCommon": {"ThermalTransmittance": 0.9},
                          "Pset_DoorWindowGlazingType": {"SolarHeatGainTransmittance": 0.5}})
        self.assertEqual(addon._fill_psets(Ent({"IfcSlab"}), {"u": 0.3}),
                         {"Pset_SlabCommon": {"ThermalTransmittance": 0.3}})
        self.assertEqual(addon._fill_psets(Ent({"IfcRoof"}), {"u": 0.2}),
                         {"Pset_RoofCommon": {"ThermalTransmittance": 0.2}})

    def test_plausibility_ranges(self):
        self.assertTrue(addon._fill_value_ok("lambda", 0.035))
        self.assertFalse(addon._fill_value_ok("lambda", 0.0))
        self.assertFalse(addon._fill_value_ok("g", 1.5))
        self.assertFalse(addon._fill_value_ok("u", 0.0))


class Writing(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.api = FakePsetApi(self.model)
        self.ue = FakeUE()

    def test_fills_missing_and_records_source(self):
        mat = material("Wool")                       # no psets at all
        written = addon._fill_missing_props(self.model, self.ue, self.api, mat,
                                            "Pset_MaterialThermal",
                                            {"ThermalConductivity": 0.035},
                                            {"ThermalConductivity": "library: Wool"})
        self.assertEqual(written, ["ThermalConductivity"])
        self.assertEqual(mat._psets["Pset_MaterialThermal"]["ThermalConductivity"], 0.035)
        self.assertEqual(mat._psets[addon._SOURCE_PSET],
                         {"Pset_MaterialThermal.ThermalConductivity": "library: Wool"})

    def test_never_overwrites_existing_values(self):
        mat = material("Concrete", lam=2.3)
        register_existing(self.model, mat)
        written = addon._fill_missing_props(self.model, self.ue, self.api, mat,
                                            "Pset_MaterialThermal",
                                            {"ThermalConductivity": 99.0,
                                             "SpecificHeatCapacity": 1000.0},
                                            {})
        self.assertEqual(written, ["SpecificHeatCapacity"])
        self.assertEqual(mat._psets["Pset_MaterialThermal"]["ThermalConductivity"], 2.3)
        self.assertEqual(mat._psets[addon._SOURCE_PSET],
                         {"Pset_MaterialThermal.SpecificHeatCapacity": "user"})

    def test_nothing_to_write_touches_nothing(self):
        mat = material("Concrete", lam=2.3)
        register_existing(self.model, mat)
        self.assertEqual(addon._fill_missing_props(self.model, self.ue, self.api, mat,
                                                   "Pset_MaterialThermal",
                                                   {"ThermalConductivity": 1.0}, {}), [])
        self.assertEqual(self.api.calls, [])

    def test_remove_undoes_exactly_what_was_filled(self):
        mat = material("Concrete", lam=2.3)          # original value
        register_existing(self.model, mat)
        addon._fill_missing_props(self.model, self.ue, self.api, mat, "Pset_MaterialThermal",
                                  {"SpecificHeatCapacity": 1000.0}, {})
        addon._fill_missing_props(self.model, self.ue, self.api, mat, "Pset_MaterialCommon",
                                  {"MassDensity": 2400.0}, {})
        removed = addon._remove_filled_props(self.model, self.ue, self.api, mat)
        self.assertEqual(removed, 2)
        self.assertEqual(mat._psets["Pset_MaterialThermal"], {"ThermalConductivity": 2.3})
        self.assertNotIn("Pset_MaterialCommon", mat._psets)    # created by the add-on -> gone
        self.assertNotIn(addon._SOURCE_PSET, mat._psets)

    def test_remove_without_record_does_nothing(self):
        mat = material("Concrete", lam=2.3)
        self.assertEqual(addon._remove_filled_props(self.model, self.ue, self.api, mat), 0)


class LibraryMatch(unittest.TestCase):
    LIB = addon._DEFAULT_LIBRARIES["materials"]

    def match(self, name):
        found = addon._library_match(self.LIB, name)
        return found[0] if found else None

    def test_exact_name_ignoring_trailing_id(self):
        lib = {"Mineralwolle 035": {"lambda": 0.035}, "Kalksandstein": {}}
        self.assertEqual(addon._library_match(lib, "mineralwolle 035 ")[0], "Mineralwolle 035")
        self.assertEqual(addon._library_match(lib, "Kalksandstein 268899148")[0], "Kalksandstein")

    def test_names_from_the_kit_sample(self):
        self.assertEqual(self.match("Aluminium 587913947"), "Aluminium")
        self.assertEqual(self.match("Beton, tragend 268571148"), "Beton")
        self.assertEqual(self.match("Isolierung, hart 275646950"), "Dämmstoff (allgemein)")
        self.assertEqual(self.match("Kalksandstein 268899148"), "Kalksandstein")
        self.assertEqual(self.match("Stahlbeton 2784800804"), "Stahlbeton")

    def test_longest_keyword_wins(self):
        self.assertEqual(self.match("Ortbeton C25/30"), "Beton")
        self.assertEqual(self.match("Porenbeton PP2"), "Porenbeton")
        self.assertEqual(self.match("Glaswolle"), "Mineralwolle")
        self.assertEqual(self.match("Holzwerkstoff"), "Holzwerkstoff (OSB)")

    def test_short_keywords_need_a_whole_word(self):
        self.assertEqual(self.match("EPS 035"), "EPS")
        self.assertIsNone(self.match("Treppenstufe"))      # contains "eps" inside a word
        self.assertIsNone(self.match("Purpur Fliese"))     # contains "pur" inside a word

    def test_unknown_material(self):
        self.assertIsNone(self.match("Kork"))
        self.assertIsNone(self.match("12345"))

    def test_builtin_values_are_plausible(self):
        for key, entry in self.LIB.items():
            for f in addon._MATERIAL_FIELDS:
                self.assertTrue(addon._fill_value_ok(f, entry[f]), (key, f))

    def test_source_label(self):
        self.assertEqual(addon._library_source("Beton", self.LIB["Beton"]), "typical: Beton")
        self.assertEqual(addon._library_source("Mine", {"lambda": 1}), "library: Mine")


if __name__ == "__main__":
    unittest.main()
