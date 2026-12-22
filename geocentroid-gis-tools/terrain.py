"""Terrain from LAS/LAZ ground points: a DEM, stepped 3D blocks and buildings on them.

RustGIS terrain relief needs a Web Mercator map and does not lift extruded
layers, so the 3D ground is drawn as extruded blocks and the buildings get a
base height that stands them on those blocks.
"""
from __future__ import annotations

import math
import os

import numpy as np

from viewer import write_viewer

_GROUND = 2
_MAX_CELLS = 60_000_000
_NODATA = -9999.0


class Grid:
    """Ground heights, first row northmost. NaN where there is no ground."""

    def __init__(self, z, xmin, ymin, cell):
        self.z, self.xmin, self.ymin, self.cell = z, xmin, ymin, cell

    def at(self, x, y):
        col = int((x - self.xmin) // self.cell)
        row = self.z.shape[0] - 1 - int((y - self.ymin) // self.cell)
        if 0 <= row < self.z.shape[0] and 0 <= col < self.z.shape[1]:
            return float(self.z[row, col])
        return float("nan")


def find_tiles(source, bounds=None):
    """The .las/.laz files that overlap `bounds`, with their union.

    `source` is a folder, one file or a list of files.
    """
    import laspy

    chosen, union = [], None
    if isinstance(source, str):
        source = ([os.path.join(source, n) for n in sorted(os.listdir(source))]
                  if os.path.isdir(source) else [source])
    for path in source:
        if not path.lower().endswith((".las", ".laz")):
            continue
        with laspy.open(path) as reader:
            x0, y0 = reader.header.mins[:2]
            x1, y1 = reader.header.maxs[:2]
        if bounds and (x1 < bounds[0] or x0 > bounds[2] or y1 < bounds[1] or y0 > bounds[3]):
            continue
        chosen.append(path)
        union = (x0, y0, x1, y1) if union is None else (
            min(union[0], x0), min(union[1], y0), max(union[2], x1), max(union[3], y1))
    return chosen, union


def grid_ground(paths, bounds, cell, progress=None):
    """Average the ground-classified points of `paths` into a grid over `bounds`."""
    import laspy

    xmin = math.floor(bounds[0] / cell) * cell
    ymin = math.floor(bounds[1] / cell) * cell
    cols = int(math.ceil((bounds[2] - xmin) / cell)) or 1
    rows = int(math.ceil((bounds[3] - ymin) / cell)) or 1
    if rows * cols > _MAX_CELLS:
        raise ValueError(f"{cols} x {rows} cells is too large; use a bigger cell size")

    total = np.zeros(rows * cols, dtype=np.float64)
    count = np.zeros(rows * cols, dtype=np.int64)
    for number, path in enumerate(paths, 1):
        if progress:
            progress(f"Reading tile {number} of {len(paths)}: {os.path.basename(path)}")
        with laspy.open(path) as reader:
            for points in reader.chunk_iterator(2_000_000):
                ground = np.asarray(points.classification) == _GROUND
                if not ground.any():
                    continue
                col = np.floor((np.asarray(points.x)[ground] - xmin) / cell).astype(np.int64)
                row = np.floor((np.asarray(points.y)[ground] - ymin) / cell).astype(np.int64)
                z = np.asarray(points.z)[ground]
                inside = (col >= 0) & (col < cols) & (row >= 0) & (row < rows)
                index, z = row[inside] * cols + col[inside], z[inside]
                if not index.size:
                    continue
                first = index.min()
                index -= first
                sums = np.bincount(index, weights=z)
                total[first:first + sums.size] += sums
                count[first:first + sums.size] += np.bincount(index)
    if not count.any():
        raise ValueError("No ground-classified points (class 2) in that area")
    z = np.full(rows * cols, np.nan)
    np.divide(total, count, out=z, where=count > 0)
    return Grid(z.reshape(rows, cols)[::-1].copy(), xmin, ymin, cell)


def fill_gaps(grid, passes=30):
    """Fill holes (under buildings and trees) from their neighbours, edge inwards."""
    z = grid.z
    for _ in range(passes):
        holes = np.isnan(z)
        if not holes.any():
            break
        padded = np.pad(z, 1, constant_values=np.nan)
        around = np.stack([padded[:-2, 1:-1], padded[2:, 1:-1], padded[1:-1, :-2], padded[1:-1, 2:]])
        known = ~np.isnan(around)
        number = known.sum(axis=0)
        fill = holes & (number > 0)
        z[fill] = np.where(known, around, 0.0).sum(axis=0)[fill] / number[fill]
    return grid


def write_ascii(path, grid, crs):
    """Write an ESRI ASCII grid and its .prj."""
    from pyproj import CRS

    rows, cols = grid.z.shape
    header = (f"ncols {cols}\nnrows {rows}\nxllcorner {grid.xmin:.3f}\nyllcorner {grid.ymin:.3f}\n"
              f"cellsize {grid.cell}\nNODATA_value {_NODATA:.0f}")
    np.savetxt(path, np.where(np.isnan(grid.z), _NODATA, grid.z),
               fmt="%.2f", header=header, comments="")
    with open(os.path.splitext(path)[0] + ".prj", "w", encoding="ascii") as handle:
        handle.write(CRS.from_user_input(crs).to_wkt("WKT1_ESRI"))


def blocks(grid, step):
    """Coarsen the grid into `step`-metre cells: {(col, row_from_south): height}."""
    size = max(1, int(round(step / grid.cell)))
    z = grid.z[::-1]  # south first
    rows, cols = z.shape
    z = np.pad(z, ((0, -rows % size), (0, -cols % size)), constant_values=np.nan)
    z = z.reshape(z.shape[0] // size, size, z.shape[1] // size, size)
    known = ~np.isnan(z)
    number = known.sum(axis=(1, 3))
    mean = np.where(known, z, 0.0).sum(axis=(1, 3))
    return ({(int(c), int(r)): float(mean[r, c] / number[r, c]) for r, c in zip(*np.nonzero(number))},
            size * grid.cell)


def block_features(grid, heights, side, datum):
    features = []
    for (col, row), z in heights.items():
        x, y = grid.xmin + col * side, grid.ymin + row * side
        ring = [[x, y], [x + side, y], [x + side, y + side], [x, y + side], [x, y]]
        features.append({"type": "Feature",
                         "properties": {"ground_elev_m": round(z, 2), "height": round(z - datum, 2)},
                         "geometry": {"type": "Polygon", "coordinates": [ring]}})
    return features


def _centre(geometry):
    rings = geometry["coordinates"]
    ring = rings[0][0] if geometry["type"] == "MultiPolygon" else rings[0]
    points = ring[:-1] or ring
    return (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))


def stand_on_blocks(features, grid, heights, side, datum):
    """Lift every part of a building by the height of the block under it.

    Returns the lifted features and the median of (terrain - model ground), which
    shows whether the two use the same height datum.
    """
    buildings = {}
    for index, feature in enumerate(features):
        buildings.setdefault(feature["properties"].get("building_id", -index - 1), []).append(feature)

    lifted, differences = [], []
    for parts in buildings.values():
        ground_part = min(parts, key=lambda f: f["properties"]["base_height"])
        x, y = _centre(ground_part["geometry"])
        key = (int((x - grid.xmin) // side), int((y - grid.ymin) // side))
        if key not in heights:
            continue
        base = heights[key] - datum
        under = grid.at(x, y)
        if not math.isnan(under) and "base_elev_m" in ground_part["properties"]:
            differences.append(under - ground_part["properties"]["base_elev_m"])
        for part in parts:
            properties = dict(part["properties"])
            properties["base_height"] = round(base + properties["base_height"], 2)
            lifted.append({"type": "Feature", "properties": properties, "geometry": part["geometry"]})
    offset = float(np.median(differences)) if differences else None
    return lifted, offset


def make_terrain(sources, buildings="", crs="", cell=1.0, block=10.0, save=None, progress=print):
    """Build the DEM, 3D blocks, lifted buildings and 3D web page, and write them.

    `sources` is a LAZ file, a list of files or a folder. `buildings` is the
    GeoPackage from Load IFC, or empty for terrain only. `crs` is needed when
    neither the buildings nor a .prj beside the tiles name one.
    """
    from ifc_geobim import save_geopackage

    first = sources if isinstance(sources, str) else sources[0]
    folder = first if os.path.isdir(first) else os.path.dirname(os.path.abspath(first))
    parts, source, bounds = [], "", None
    if buildings:
        source, parts, building_crs, (x0, y0, x1, y1) = read_buildings(buildings)
        crs = crs or building_crs
        bounds = (x0 - 100, y0 - 100, x1 + 100, y1 + 100)
    crs = crs or folder_crs(folder)
    if not crs:
        raise ValueError("No coordinate system: give an EPSG code")

    tiles, union = find_tiles(sources, bounds)
    if not tiles:
        raise ValueError("No LAS/LAZ tiles cover that area")
    size = sum(os.path.getsize(p) for p in tiles) / 1e9
    progress(f"Gridding {len(tiles)} tiles ({size:.1f} GB).")

    grid = fill_gaps(grid_ground(tiles, bounds or union, cell, progress=progress))
    heights, side = blocks(grid, block)
    datum = math.floor(min(heights.values())) - 2

    progress("Writing the output ...")
    layers = {"terrain blocks": block_features(grid, heights, side, datum)}
    offset, missing = None, 0
    if parts:
        lifted, offset = stand_on_blocks(parts, grid, heights, side, datum)
        missing = len(parts) - len(lifted)
        if lifted:
            layers[source + " on terrain"] = lifted
    base = os.path.splitext(buildings)[0] if buildings else os.path.join(folder, "terrain")
    gpkg = save_geopackage(save, base + "_terrain.gpkg", layers, crs)
    dem = os.path.splitext(gpkg)[0] + "_dem.asc"
    write_ascii(dem, grid, crs)
    page = os.path.splitext(gpkg)[0] + "_3d.html"
    write_viewer(page, grid, parts, os.path.basename(base))
    return {"gpkg": gpkg, "dem": dem, "viewer": page, "tiles": len(tiles),
            "offset": offset, "missing": missing}


def read_buildings(path):
    """The element layer of a Load IFC GeoPackage: name, features, CRS, bounds."""
    import fiona

    name = next((n for n in fiona.listlayers(path) if n.endswith(" elements")), "")
    if not name:
        raise ValueError("That GeoPackage has no building elements layer")
    with fiona.open(path, layer=name) as layer:
        features = [{"type": "Feature", "properties": dict(f["properties"]),
                     "geometry": dict(f["geometry"])} for f in layer]
        return name, features, layer.crs.to_string(), layer.bounds


def read_ascii(path):
    """Read a DEM written by write_ascii."""
    header = {}
    with open(path, encoding="ascii") as handle:
        for _ in range(6):
            key, value = handle.readline().split()
            header[key.lower()] = float(value)
        z = np.loadtxt(handle, ndmin=2)
    z[z == header["nodata_value"]] = np.nan
    return Grid(z, header["xllcorner"], header["yllcorner"], header["cellsize"])


def viewer_from_dem(dem, buildings=""):
    """Make only the 3D page, from an earlier run's DEM. Takes seconds."""
    parts = read_buildings(buildings)[1] if buildings else []
    stem = os.path.splitext(dem)[0]
    page = (stem[:-4] if stem.endswith("_dem") else stem) + "_3d.html"
    write_viewer(page, read_ascii(dem), parts, os.path.basename(page)[:-len("_3d.html")])
    return page


def folder_crs(folder):
    """The WKT of the first .prj in `folder`, or an empty string."""
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith(".prj"):
            with open(os.path.join(folder, name), encoding="utf-8", errors="ignore") as handle:
                return handle.read().strip()
    return ""


def notes(result):
    """What the person should know about a result."""
    text = []
    if result["missing"]:
        text.append(f"{result['missing']} building parts lie outside these tiles and are not shown.")
    if result["offset"] is not None and abs(result["offset"]) > 3:
        text.append(f"Terrain is {result['offset']:+.1f} m from the model's ground: check the height datum.")
    return " ".join(text)
