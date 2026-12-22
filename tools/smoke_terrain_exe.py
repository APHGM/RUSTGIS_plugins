"""Run the built exe on a small tile with one building and check what it writes."""
import os
import subprocess
import sys
import tempfile

import fiona
import laspy
import numpy as np

exe = os.path.abspath(sys.argv[1])
folder = tempfile.mkdtemp()
x, y = np.meshgrid(np.arange(0.5, 100), np.arange(0.5, 100))
header = laspy.LasHeader(point_format=3, version="1.2")
header.offsets, header.scales = [400000, 500000, 0], [0.001] * 3
las = laspy.LasData(header)
las.x, las.y = x.ravel() + 400000, y.ravel() + 500000
las.z = 1000 + 0.2 * y.ravel()
las.classification = np.full(x.size, 2)
las.write(os.path.join(folder, "tile.laz"))

buildings = os.path.join(folder, "model.gpkg")
ring = [(400041, 500041), (400049, 500041), (400049, 500049), (400041, 500041)]
schema = {"geometry": "Polygon", "properties": {"building_id": "int", "base_height": "float",
                                                "height": "float", "base_elev_m": "float"}}
with fiona.open(buildings, "w", driver="GPKG", layer="model elements", schema=schema,
                crs="EPSG:32643") as out:
    out.write({"properties": {"building_id": 1, "base_height": 0.0, "height": 3.0, "base_elev_m": 1009.0},
               "geometry": {"type": "Polygon", "coordinates": [ring]}})

subprocess.run([exe, folder, "--buildings", buildings], check=True)
output = os.path.join(folder, "model_terrain.gpkg")
assert sorted(fiona.listlayers(output)) == ["model elements on terrain", "terrain blocks"]
assert os.path.exists(os.path.join(folder, "model_terrain_dem.asc"))
page = os.path.join(folder, "model_terrain_3d.html")
assert os.path.getsize(page) > 5000
os.remove(page)
subprocess.run([exe, os.path.join(folder, "model_terrain_dem.asc"), "--buildings", buildings], check=True)
assert os.path.exists(page)
print("exe OK")
