import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "geocentroid-gis-tools"))
import ifc_geobim  # noqa: E402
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

    def building(self):
        ring = [[E + 41, N + 41], [E + 49, N + 41], [E + 49, N + 49], [E + 41, N + 49], [E + 41, N + 41]]
        return [{"type": "Feature",
                 "properties": {"building_id": 1, "base_height": base, "height": 3.0,
                                "base_elev_m": 1009.0 + base},
                 "geometry": {"type": "Polygon", "coordinates": [ring]}} for base in (0.0, 3.0)]

    def test_building_stands_on_the_ground(self):
        lifted, offset = terrain.lift(self.building(), self.grid, 1000.0)
        bases = [f["properties"]["base_height"] for f in lifted]
        self.assertAlmostEqual(bases[0], 9.0, delta=1.0)
        self.assertAlmostEqual(bases[1] - bases[0], 3.0)
        self.assertAlmostEqual(offset, 0.0, delta=1.0)
        again = terrain.lift(lifted, self.grid, 1000.0)[0]
        self.assertEqual([f["properties"]["base_height"] for f in again], bases)

    def test_relief_is_measured_from_the_lowest_ground(self):
        import fiona
        gpkg = os.path.join(self.folder, "site_terrain.gpkg")
        ifc_geobim.write_geopackage(gpkg, {"model elements on terrain": self.building()}, "EPSG:32643")
        terrain.write_ascii(os.path.join(self.folder, "site_terrain_dem.asc"), self.grid, "EPSG:32643")
        relief, dem, _ = terrain.relief_files(gpkg)
        z = terrain.read_ascii(dem).z
        self.assertFalse(np.isnan(z).any())
        self.assertAlmostEqual(float(z.min()), 0.0, places=2)
        self.assertEqual(sorted(fiona.listlayers(relief)), ["model elements on relief", "terrain extent"])
        self.assertEqual(terrain.relief_files(gpkg)[:2], (relief, dem))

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
