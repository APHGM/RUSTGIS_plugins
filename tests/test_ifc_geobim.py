import json
import math
import os
import subprocess
import sys
import tempfile
import unittest

PLUGIN = os.path.join(os.path.dirname(__file__), "..", "geocentroid-gis-tools")
sys.path.insert(0, PLUGIN)

from ifc_geobim import load_model, place_layers, save_geopackage, sidecar_path  # noqa: E402

E, N, H = 400000.0, 500000.0, 6.0


def write_ifc(path, origin=(0.0, 0.0), conversion=None, millimetres=False):
    """One 10 m x 4 m x 3 m wall with its corner at `origin` (metres)."""
    k = 1000.0 if millimetres else 1.0
    prefix = ".MILLI." if millimetres else "$"
    georef = ""
    if conversion:
        east, north, height, angle = conversion
        georef = (
            "#40=IFCPROJECTEDCRS('EPSG:27700',$,$,$,$,$,#41);\n"
            "#41=IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.);\n"
            f"#42=IFCMAPCONVERSION(#11,#40,{east},{north},{height},"
            f"{math.cos(angle)},{math.sin(angle)},{1.0 / k});\n")
    text = f"""ISO-10303-21;
HEADER;
FILE_DESCRIPTION((''),'2;1');
FILE_NAME('t.ifc','',(''),(''),'','','');
FILE_SCHEMA(('IFC4'));
ENDSEC;
DATA;
#1=IFCPROJECT('0000000000000000000001',$,'P',$,$,$,$,(#11),#2);
#2=IFCUNITASSIGNMENT((#3));
#3=IFCSIUNIT(*,.LENGTHUNIT.,{prefix},.METRE.);
#10=IFCCARTESIANPOINT((0.,0.,0.));
#11=IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-5,#12,$);
#12=IFCAXIS2PLACEMENT3D(#10,$,$);
#20=IFCCARTESIANPOINT(({origin[0] * k},{origin[1] * k},0.));
#21=IFCAXIS2PLACEMENT3D(#20,$,$);
#22=IFCLOCALPLACEMENT($,#21);
#23=IFCCARTESIANPOINT(({5 * k},{2 * k}));
#24=IFCAXIS2PLACEMENT2D(#23,$);
#25=IFCRECTANGLEPROFILEDEF(.AREA.,$,#24,{10 * k},{4 * k});
#26=IFCDIRECTION((0.,0.,1.));
#27=IFCEXTRUDEDAREASOLID(#25,#12,#26,{3 * k});
#28=IFCSHAPEREPRESENTATION(#11,'Body','SweptSolid',(#27));
#29=IFCPRODUCTDEFINITIONSHAPE($,$,(#28));
#30=IFCWALL('0000000000000000000002',$,'Wall A',$,$,#22,#29,$,$);
{georef}ENDSEC;
END-ISO-10303-21;
"""
    with open(path, "w") as f:
        f.write(text)


class Placement(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = os.path.join(self.folder, "model.ifc")

    def corner_and_properties(self):
        data = load_model(self.path)
        feature = place_layers(data, "EPSG:27700")["elements"][0]
        ring = feature["geometry"]["coordinates"][0]
        return data["placement"], (min(x for x, _ in ring), min(y for _, y in ring),
                                   max(x for x, _ in ring), max(y for _, y in ring)), feature["properties"]

    def assertBox(self, box, expected):
        for got, want in zip(box, expected):
            self.assertAlmostEqual(got, want, delta=0.01)

    def write_sidecar(self):
        with open(sidecar_path(self.path), "w") as f:
            json.dump({"crs": "EPSG:27700", "origin": [E, N, H], "x_axis": [0, 1], "y_axis": [-1, 0],
                       "internal_bbox": [0, 0, 10, 4]}, f)

    def test_map_conversion_in_millimetres_with_rotation(self):
        write_ifc(self.path, conversion=(E, N, H, math.pi / 2), millimetres=False)
        placement, box, props = self.corner_and_properties()
        self.assertEqual(placement["crs"], "EPSG:27700")
        self.assertBox(box, (E - 4, N, E, N + 10))
        self.assertAlmostEqual(props["top_elev_m"], H + 3, delta=0.01)
        write_ifc(self.path, conversion=(E, N, H, math.pi / 2), millimetres=True)
        self.assertBox(self.corner_and_properties()[1], (E - 4, N, E, N + 10))

    def test_map_coordinates_are_not_shifted_twice(self):
        write_ifc(self.path, origin=(E, N), conversion=(E, N, H, 0.0))
        self.assertBox(self.corner_and_properties()[1], (E, N, E + 10, N + 4))

    def test_pyrevit_sidecar_with_internal_coordinates(self):
        write_ifc(self.path)
        self.write_sidecar()
        placement, box, _ = self.corner_and_properties()
        self.assertEqual(placement["source"], "pyRevit georeference")
        self.assertBox(box, (E - 4, N, E, N + 10))

    def test_pyrevit_sidecar_with_shared_coordinates(self):
        write_ifc(self.path, origin=(E - 4, N))
        self.write_sidecar()
        placement, box, _ = self.corner_and_properties()
        self.assertEqual(placement["source"], "IFC coordinates")
        self.assertBox(box, (E - 4, N, E + 6, N + 4))

    def test_height_is_thickness_above_the_base(self):
        # RustGIS draws each block from base_height to base_height + height.
        write_ifc(self.path, conversion=(E, N, H, 0.0))
        data = load_model(self.path)
        upper = dict(data["elements"][0], zmin=10.0, zmax=13.0)
        data["elements"].append(upper)
        props = place_layers(data, "EPSG:27700")["elements"][-1]["properties"]
        self.assertEqual((props["base_height"], props["height"]), (10.0, 3.0))

    def test_floors_stack_and_each_building_stands_on_the_ground(self):
        from shapely.affinity import translate

        write_ifc(self.path, conversion=(E, N, H, 0.0))
        data = load_model(self.path)
        ground = data["elements"][0]  # 0 to 3 m
        upper = dict(ground, zmin=3.0, zmax=6.0)
        # A neighbour that touches along one edge, 200 m higher up the hill.
        uphill = dict(ground, footprint=translate(ground["footprint"], xoff=10), zmin=200.0, zmax=204.0)
        data["elements"] += [upper, uphill]
        layers = place_layers(data, "EPSG:27700")
        rows = [(p["building_id"], p["floor"], p["base_height"], p["height"])
                for p in (f["properties"] for f in layers["elements"])]
        self.assertEqual(rows, [(1, 1, 0.0, 3.0), (1, 2, 3.0, 3.0), (2, 1, 0.0, 4.0)])
        self.assertEqual([f["properties"]["floors"] for f in layers["outline"]], [2, 1])

    def test_not_georeferenced(self):
        write_ifc(self.path)
        data = load_model(self.path)
        self.assertIsNone(data["placement"])
        self.assertIn("not georeferenced", data["warnings"][0])

    def test_cancelled_save_never_overwrites(self):
        write_ifc(self.path, conversion=(E, N, H, 0.0))
        layers = {"a": place_layers(load_model(self.path), "EPSG:27700")["elements"]}
        default = os.path.join(self.folder, "model_geobim.gpkg")
        first = save_geopackage(None, default, layers, "EPSG:27700")
        second = save_geopackage(None, default, layers, "EPSG:27700")
        self.assertEqual((first, second), (default, default.replace(".gpkg", "_2.gpkg")))

    def test_command_end_to_end(self):
        """Run main.py as RustGIS does, answering its requests."""
        write_ifc(self.path, conversion=(E, N, H, 0.0))
        output = os.path.join(self.folder, "out.gpkg")
        process = subprocess.Popen([sys.executable, "main.py"], cwd=PLUGIN, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, text=True)

        def send(value):
            process.stdin.write(json.dumps(value) + "\n")
            process.stdin.flush()

        send({"id": "load-ifc", "params": {"path": self.path, "save": output}})
        operations, result = [], None
        for line in process.stdout:
            message = json.loads(line)
            if "call" in message:
                operations.append(message["call"]["op"])
                send({"ok": None})
            elif "log" not in message:
                result = message
                break
        process.stdin.close()
        process.wait(timeout=30)
        process.stdout.close()
        self.assertIn("ok", result)
        self.assertIn("layer.addData", operations)
        self.assertIn("map.projection", operations)
        self.assertNotIn("host.addLayer", operations)
        self.assertIn("layer.extrusion", operations)
        self.assertIn("layer.extrusionBase", operations)
        import fiona
        with fiona.open(output, layer="model elements") as layer:
            self.assertEqual(layer.crs.to_epsg(), 27700)
            self.assertAlmostEqual(layer.bounds[0], E, delta=0.01)
        self.assertEqual(sorted(fiona.listlayers(output)), ["model elements", "model outline"])


if __name__ == "__main__":
    unittest.main()
