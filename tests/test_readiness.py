"""Tests for the BEM readiness check (section 4), using small fake IFC objects.

Run from the repository root:   python -m unittest discover tests
"""
import itertools
import unittest

from _addon import addon

_ids = itertools.count(1)


class Ent:
    """Minimal stand-in for an ifcopenshell entity."""

    def __init__(self, types, psets=None, type_obj=None, **attrs):
        self._types = set(types)
        self._psets = psets or {}
        self._type_obj = type_obj
        self._id = next(_ids)
        self.GlobalId = attrs.pop("GlobalId", f"G{self._id}")
        self.__dict__.update(attrs)

    def is_a(self, name):
        return name in self._types

    def id(self):
        return self._id


class FakeUE:
    """Stand-in for ifcopenshell.util.element (only what the checks use)."""

    @staticmethod
    def get_type(el):
        return getattr(el, "_type_obj", None)

    @staticmethod
    def get_psets(el, psets_only=False, qtos_only=False):
        return {} if qtos_only else dict(getattr(el, "_psets", {}))

    @staticmethod
    def get_pset(el, pset, prop=None, should_inherit=True):
        data = getattr(el, "_psets", {}).get(pset)
        if data is None:
            return None
        if prop is None:
            return dict(data, id=getattr(el, "_pset_ids", {}).get(pset, 0))
        return data.get(prop)


def material(name, **props):
    psets = {}
    if "lam" in props:
        psets.setdefault("Pset_MaterialThermal", {})["ThermalConductivity"] = props["lam"]
    if "c" in props:
        psets.setdefault("Pset_MaterialThermal", {})["SpecificHeatCapacity"] = props["c"]
    if "rho" in props:
        psets["Pset_MaterialCommon"] = {"MassDensity": props["rho"]}
    return Ent({"IfcMaterial"}, psets, Name=name)


def wall_with_layers(*layers, name="Wall"):
    mls = [Ent({"IfcMaterialLayer"}, LayerThickness=d, Material=m) for d, m in layers]
    layer_set = Ent({"IfcMaterialLayerSet"}, MaterialLayers=mls)
    assoc = Ent({"IfcRelAssociatesMaterial"}, RelatingMaterial=layer_set)
    return Ent({"IfcWall"}, {"Pset_WallCommon": {"IsExternal": True}},
               Name=name, HasAssociations=[assoc])


def boundary(element, side="EXTERNAL", name="1stLevel"):
    return Ent({"IfcRelSpaceBoundary"}, RelatedBuildingElement=element,
               InternalOrExternalBoundary=side, Name=name)


def space(*boundaries, name="R1", zoned=False):
    assignments = []
    if zoned:
        zone = Ent({"IfcZone"}, Description=addon._BEM_ZONE_TAG)
        assignments.append(Ent({"IfcRelAssignsToGroup"}, RelatingGroup=zone))
    return Ent({"IfcSpace"}, Name=name, BoundedBy=list(boundaries),
               HasAssignments=assignments)


def fake_model(schema="IFC4", **by_type):
    """Fake ifcopenshell.file: model.by_type("IfcZone") returns by_type["IfcZone"]."""
    return Ent({"IfcFile"}, schema=schema, by_type=lambda cls: list(by_type.get(cls, [])))


def run(spaces, schema="IFC4", climate=None, **by_type):
    ctx = {"model": fake_model(schema, **by_type), "ue": FakeUE(), "spaces": spaces,
           "unit_scale": 1.0, "np": None, "placement": None, "climate": climate}
    return addon._run_readiness_check("energyplus", ctx)


def ids(findings):
    return {f["id"] for f in findings}


class Registry(unittest.TestCase):
    def test_every_requirement_has_a_check(self):
        for req in addon._requirements_for("energyplus"):
            self.assertIn(req["id"], addon._CHECKS, req["id"])

    def test_every_requirement_has_a_short_name_for_the_panel(self):
        for req in addon._requirements_for("energyplus"):
            self.assertIn(req["id"], addon._REQ_SHORT, req["id"])

    def test_requirement_ids_are_unique(self):
        rids = [r["id"] for r in addon._requirements_for("energyplus")]
        self.assertEqual(len(rids), len(set(rids)))


class Checks(unittest.TestCase):
    def test_empty_room_list_is_the_only_error(self):
        findings = run([])
        self.assertEqual(ids(findings), {"spaces_listed"})
        self.assertFalse(addon._readiness_summary(findings)[1])

    def test_space_without_boundaries(self):
        self.assertIn("space_boundaries", ids(run([space()])))

    def test_complete_wall_raises_no_construction_findings(self):
        brick = material("Brick", lam=0.8, rho=1800, c=1000)
        wall = wall_with_layers((0.24, brick))
        found = ids(run([space(boundary(wall, name="2ndLevel"), zoned=True)]))
        for rid in ("envelope_construction", "layer_thickness", "material_lambda",
                    "material_density", "material_heat_capacity",
                    "second_level", "zone_assignment", "boundary_side"):
            self.assertNotIn(rid, found, rid)

    def test_missing_material_properties_are_reported_once_per_material(self):
        insulation = material("Mineral wool", lam=0.035)          # no ρ, no c
        w1 = wall_with_layers((0.16, insulation), name="W1")
        w2 = wall_with_layers((0.16, insulation), name="W2")
        findings = run([space(boundary(w1), boundary(w2))])
        density = [f for f in findings if f["id"] == "material_density"]
        self.assertEqual(len(density), 1)
        self.assertEqual(density[0]["subject"], "Mineral wool")
        self.assertEqual(sorted(density[0]["guids"]), sorted([w1.GlobalId, w2.GlobalId]))
        self.assertNotIn("material_lambda", ids(findings))

    def test_wall_without_u_or_layers(self):
        bare = Ent({"IfcWall"}, {"Pset_WallCommon": {"IsExternal": True}}, Name="Bare")
        self.assertIn("envelope_construction", ids(run([space(boundary(bare))])))

    def test_layer_without_thickness(self):
        wall = wall_with_layers((None, material("X", lam=1.0, rho=1, c=1)))
        self.assertIn("layer_thickness", ids(run([space(boundary(wall))])))

    def test_internal_wall_is_not_envelope(self):
        inner = Ent({"IfcWall"}, {"Pset_WallCommon": {"IsExternal": False}}, Name="Inner")
        found = ids(run([space(boundary(inner, side="INTERNAL"))]))
        self.assertNotIn("envelope_construction", found)

    def test_window_without_u_and_g(self):
        win = Ent({"IfcWindow"}, {"Pset_WindowCommon": {"IsExternal": True}}, Name="Win")
        found = ids(run([space(boundary(win))]))
        self.assertIn("window_u", found)
        self.assertIn("window_g", found)

    def test_window_with_u_and_g_on_type(self):
        wtype = Ent({"IfcWindowType"},
                    {"Pset_DoorWindowGlazingType": {"SolarHeatGainTransmittance": 0.5},
                     "Pset_WindowCommon": {"ThermalTransmittance": 0.9}})
        win = Ent({"IfcWindow"}, {"Pset_WindowCommon": {"IsExternal": True}},
                  Name="Win", type_obj=wtype)
        found = ids(run([space(boundary(win))]))
        self.assertNotIn("window_u", found)
        self.assertNotIn("window_g", found)

    def test_unmarked_boundary_side(self):
        wall = wall_with_layers((0.2, material("C", lam=2.0, rho=2400, c=1000)))
        self.assertIn("boundary_side", ids(run([space(boundary(wall, side=None))])))

    def test_ifc2x3_warns(self):
        self.assertIn("ifc_schema", ids(run([space()], schema="IFC2X3")))

    def test_crashing_check_becomes_error_finding(self):
        original = addon._CHECKS["window_g"]
        addon._CHECKS["window_g"] = lambda ctx: 1 / 0
        try:
            findings = run([space()])
        finally:
            addon._CHECKS["window_g"] = original
        failed = [f for f in findings if f["id"] == "window_g"]
        self.assertEqual(failed[0]["severity"], "error")
        self.assertIn("ZeroDivisionError", failed[0]["message"])

    def test_findings_sorted_by_severity(self):
        order = [addon._SEVERITIES.index(f["severity"]) for f in run([space()])]
        self.assertEqual(order, sorted(order))


class Colouring(unittest.TestCase):
    def test_findings_per_element_counts_and_worst(self):
        per = addon._findings_per_element([
            ("warning", ["A", "B"]),
            ("info", ["A"]),
            ("error", ["B"]),
            ("warning", [""]),            # empty GUID from "".split(",")
        ])
        self.assertEqual(per["A"], {"worst": "warning", "count": 2})
        self.assertEqual(per["B"], {"worst": "error", "count": 2})
        self.assertNotIn("", per)

    def test_count_color_ramp(self):
        self.assertEqual(addon._count_color(0, 5), addon._READINESS_COLORS["ok"])
        self.assertEqual(addon._count_color(1, 5), addon._COUNT_RAMP[0])
        for got in (addon._count_color(5, 5), addon._count_color(1, 1)):   # worst case = red
            for a, b in zip(got, addon._COUNT_RAMP[1]):
                self.assertAlmostEqual(a, b)


if __name__ == "__main__":
    unittest.main()
