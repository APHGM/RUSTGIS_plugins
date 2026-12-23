import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "geocentroid-gis-tools"))
sys.path.insert(0, os.path.dirname(__file__))
import bim  # noqa: E402
from ifc_geobim import load_model  # noqa: E402
from test_ifc_geobim import write_ifc  # noqa: E402

# A wall on Level 1 and a duct 10 m higher on Level 2, well clear of it in plan.
EXTRA = """#50=IFCBUILDINGSTOREY('0000000000000000000003',$,'Level 1',$,$,#22,$,$,.ELEMENT.,0.);
#51=IFCCARTESIANPOINT((40.,0.,10.));
#52=IFCAXIS2PLACEMENT3D(#51,$,$);
#53=IFCLOCALPLACEMENT($,#52);
#54=IFCDUCTSEGMENT('0000000000000000000004',$,'Duct',$,$,#53,#29,$,$);
#55=IFCBUILDINGSTOREY('0000000000000000000005',$,'Level 2',$,$,#53,$,$,.ELEMENT.,10.);
#56=IFCRELCONTAINEDINSPATIALSTRUCTURE('0000000000000000000006',$,$,$,(#30),#50);
#57=IFCRELCONTAINEDINSPATIALSTRUCTURE('0000000000000000000007',$,$,$,(#54),#55);
ENDSEC;
END-ISO-10303-21;
"""


class Bim(unittest.TestCase):
    def setUp(self):
        path = os.path.join(tempfile.mkdtemp(), "model.ifc")
        write_ifc(path)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("ENDSEC;\nEND-ISO-10303-21;\n", EXTRA))
        self.data = load_model(path)

    def test_disciplines_keep_their_levels(self):
        layers, storeys = bim.place_bim(self.data, "EPSG:27700")
        self.assertEqual(storeys, ["Level 1", "Level 2"])
        self.assertEqual(sorted(layers), ["Architecture", "MEP"])
        duct = layers["MEP"][0]["properties"]
        self.assertEqual((duct["storey"], duct["level"]), ("Level 2", 2))
        self.assertAlmostEqual(duct["base_height"], 10.0, places=2)

    def test_local_model_is_placed_by_lat_long(self):
        from pyproj import Transformer
        self.assertTrue(bim.is_local(self.data))
        back = Transformer.from_crs(32643, 4326, always_xy=True)
        # Model (0,0) and (10,0) turned to point north on the map.
        points = []
        for model, world in (((0, 0), (700000, 3423000)), ((10, 0), (700000, 3423010))):
            lon, lat = back.transform(*world)
            points.append(bim.parse_point(f"{model[0]}, {model[1]}, {lat:.9f}, {lon:.9f}"))
        self.assertEqual(bim.utm_for(points[0][2], points[0][3]), "EPSG:32643")
        control, warnings = bim.fit_points(points, "EPSG:32643")
        x, y = control(0.0, 4.0)
        self.assertAlmostEqual(x, 699996.0, delta=0.05)
        self.assertAlmostEqual(y, 3423000.0, delta=0.05)
        self.assertEqual(warnings, [])

    def test_mismatched_points_are_reported(self):
        points = [[0, 0, 30.93, 77.09], [10, 0, 30.94, 77.09]]
        self.assertIn("check them", bim.fit_points(points, "EPSG:32643")[1][0])

    def test_tool_converts_and_button_finds_it(self):
        import bim_files
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "m.ifc")
        write_ifc(path)
        self.assertIsNone(bim_files.converted(path))
        steps = []
        gpkg, counts, warnings = bim_files.convert(path, "27700", progress=steps.append)
        self.assertEqual((counts, bim_files.converted(path)), ({"Architecture": 1}, gpkg))
        self.assertIn("lat/long", warnings[0])
        self.assertEqual(bim_files.contents(gpkg), (["m Architecture"], [], "EPSG:27700"))
        self.assertTrue(steps)

    def test_storey_filter(self):
        self.assertEqual(bim.storey_filter(""), "")
        self.assertEqual(bim.storey_filter("Owner's floor"), "storey = 'Owner''s floor'")


if __name__ == "__main__":
    unittest.main()
