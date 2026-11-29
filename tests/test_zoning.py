"""Tests for the zone grouping (Transform into Zones).

Run from the repository root:   python -m unittest discover tests
"""
import types
import unittest

from _addon import addon
from test_readiness import Ent


def item(gid, usage="Wohnen"):
    return types.SimpleNamespace(global_id=gid, name=gid, long_name="", usage_type=usage,
                                 has_result=True, net_floor_area=20.0)


def scene(items, cross_storey=True):
    return types.SimpleNamespace(
        bim_query_spaces=items, bim_query_group_by="usage",
        bim_query_usage_filters=[types.SimpleNamespace(name="Wohnen", enabled=True,
                                                       condition="heated")],
        bim_query_longname_filters=[], bim_transform_cross_storey=cross_storey,
        bim_transform_group_by_usage=True)


def boundary(element):
    return Ent({"IfcRelSpaceBoundary"}, RelatedBuildingElement=element)


class FakeModel:
    def __init__(self, spaces):
        self.spaces = {s.GlobalId: s for s in spaces}

    def by_guid(self, gid):
        return self.spaces[gid]


# Two storeys of one house: EG rooms share a wall, the OG room sits on the slab.
WALL = Ent({"IfcWall"}, GlobalId="W-EG")
SLAB = Ent({"IfcSlab"}, GlobalId="S-EG-OG")
EG1 = Ent({"IfcSpace"}, GlobalId="EG1", BoundedBy=[boundary(WALL), boundary(SLAB)])
EG2 = Ent({"IfcSpace"}, GlobalId="EG2", BoundedBy=[boundary(WALL)])
OG1 = Ent({"IfcSpace"}, GlobalId="OG1", BoundedBy=[boundary(SLAB)])
MODEL = FakeModel([EG1, EG2, OG1])


class CrossStorey(unittest.TestCase):
    def test_slab_connects_storeys_when_merging(self):
        groups = addon._build_zone_groups(scene([item("EG1"), item("EG2"), item("OG1")]), MODEL)
        self.assertEqual(len(groups), 1)
        self.assertEqual(sorted(i.global_id for i in next(iter(groups.values()))),
                         ["EG1", "EG2", "OG1"])

    def test_unconnected_spaces_stay_separate(self):
        lone = Ent({"IfcSpace"}, GlobalId="X", BoundedBy=[])
        model = FakeModel([EG1, EG2, OG1, lone])
        groups = addon._build_zone_groups(
            scene([item("EG1"), item("EG2"), item("OG1"), item("X")]), model)
        self.assertEqual(sorted(len(v) for v in groups.values()), [1, 3])

    def test_slab_ignored_without_merging(self):
        sc = scene([item("EG1"), item("EG2"), item("OG1")], cross_storey=False)
        # without merging, groups are split by storey first; here no storeys are
        # modelled, so the slab must simply not connect anything
        groups = addon._build_zone_groups(sc, MODEL)
        self.assertEqual(sorted(len(v) for v in groups.values()), [1, 2])


if __name__ == "__main__":
    unittest.main()
