import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "geocentroid-gis-tools"))

from folder_load import build_features, find_shapefiles, needs_crs, read_shapefiles  # noqa: E402


def write_square(path, x, y, size=50.0):
    import fiona

    ring = [(x, y, 1.0), (x + size, y, 1.0), (x + size, y + size, 1.0), (x, y + size, 1.0), (x, y, 1.0)]
    with fiona.open(path, "w", driver="ESRI Shapefile", schema={"geometry": "3D Polygon", "properties": {}}) as f:
        f.write({"geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": {}})


class LocalTiles(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def load(self):
        records, warnings = read_shapefiles(find_shapefiles(self.folder))
        return records, warnings, build_features(records)

    def test_neighbouring_tiles_share_an_edge_at_true_size(self):
        from pyproj import Geod

        write_square(os.path.join(self.folder, "-50_0.shp"), -50, 0)
        write_square(os.path.join(self.folder, "0_0.shp"), 0, 0)
        records, warnings, features = self.load()
        self.assertEqual(warnings, [])
        self.assertFalse(needs_crs(records))
        left, right = (f["geometry"]["coordinates"][0] for f in features)
        east = max(p[0] for p in left)
        self.assertAlmostEqual(east, min(p[0] for p in right), places=9)
        width = Geod(ellps="WGS84").inv(min(p[0] for p in left), 0, east, 0)[2]
        self.assertAlmostEqual(width, 50.0, places=3)

    def test_identical_files_are_reported(self):
        for name in ("a.shp", "b.shp", "c.shp"):
            write_square(os.path.join(self.folder, name), 0, 0)
        self.assertIn("3 files hold exactly the same geometry", self.load()[1][0])

    def test_large_coordinates_without_crs_need_one(self):
        write_square(os.path.join(self.folder, "a.shp"), 430000, 581000)
        self.assertTrue(needs_crs(self.load()[0]))


if __name__ == "__main__":
    unittest.main()
