import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "geocentroid-gis-tools"))
import terrain  # noqa: E402

E, N = 400000.0, 500000.0


def write_las(path):
    """A 20% slope with a hole under a building, plus roof points that must be ignored."""
    import laspy
    x, y = np.meshgrid(np.arange(0.5, 100, 1.0), np.arange(0.5, 100, 1.0))
    x, y = x.ravel(), y.ravel()
    keep = ~((x > 40) & (x < 50) & (y > 40) & (y < 50))
    header = laspy.LasHeader(point_format=3, version="1.2")
    header.offsets, header.scales = [E, N, 0], [0.001] * 3
    las = laspy.LasData(header)
    las.x = np.concatenate([x[keep], x[~keep]]) + E
    las.y = np.concatenate([y[keep], y[~keep]]) + N
    las.z = np.concatenate([1000 + 0.2 * y[keep], np.full((~keep).sum(), 1100.0)])
    las.classification = np.concatenate([np.full(keep.sum(), 2), np.full((~keep).sum(), 6)])
    las.write(path)


class Terrain(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        write_las(os.path.join(self.folder, "tile.laz"))
        tiles, bounds = terrain.find_tiles(self.folder)
        self.grid = terrain.fill_gaps(terrain.grid_ground(tiles, bounds, 1.0))

    def test_ground_only_and_gap_filled(self):
        self.assertAlmostEqual(self.grid.at(E + 45.5, N + 45.5), 1000 + 0.2 * 45.5, delta=1.0)
        self.assertLess(np.nanmax(self.grid.z), 1021)

    def test_building_stands_on_its_block(self):
        heights, side = terrain.blocks(self.grid, 10)
        ring = [[E + 41, N + 41], [E + 49, N + 41], [E + 49, N + 49], [E + 41, N + 49], [E + 41, N + 41]]
        part = lambda base: {"properties": {"building_id": 1, "base_height": base, "base_elev_m": 1009.0 + base},
                             "geometry": {"type": "Polygon", "coordinates": [ring]}}
        lifted, offset = terrain.stand_on_blocks([part(0.0), part(3.0)], self.grid, heights, side, 998)
        block = heights[(4, 4)] - 998
        self.assertEqual([f["properties"]["base_height"] for f in lifted],
                         [round(block, 2), round(block + 3, 2)])
        self.assertAlmostEqual(offset, 0.0, delta=1.0)

    def test_tiles_are_combined(self):
        import laspy
        other = laspy.read(os.path.join(self.folder, "tile.laz"))
        other.x = np.asarray(other.x) + 100
        other.write(os.path.join(self.folder, "tile2.laz"))
        tiles, bounds = terrain.find_tiles(self.folder)
        grid = terrain.grid_ground(tiles, bounds, 1.0)
        for x in (10.5, 110.5):
            self.assertAlmostEqual(grid.at(E + x, N + 20.5), 1000 + 0.2 * 20.5, delta=0.01)

    def test_viewer_from_saved_dem(self):
        dem = os.path.join(self.folder, "site_dem.asc")
        terrain.write_ascii(dem, self.grid, "EPSG:32643")
        with open(terrain.viewer_from_dem(dem), encoding="utf-8") as handle:
            page = handle.read()
        self.assertNotIn("@T", page)
        self.assertNotIn("http", page)

    def test_single_file(self):
        path = os.path.join(self.folder, "tile.laz")
        self.assertEqual(terrain.find_tiles(path)[0], [path])

    def test_tiles_outside_the_area_are_skipped(self):
        self.assertEqual(terrain.find_tiles(self.folder, (0, 0, 10, 10))[0], [])


if __name__ == "__main__":
    unittest.main()
