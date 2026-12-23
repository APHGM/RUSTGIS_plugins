"""Terrain from LAS/LAZ ground points: a DEM, and buildings standing on it.

RustGIS draws a DEM as smooth relief on a Web Mercator map but does not lift
extruded layers onto it, so heights are measured from the lowest ground and each
building gets a base height that stands it on the surface.
"""
from __future__ import annotations

import math
import os

import numpy as np

from viewer import _cropped, write_viewer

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


def lift(features, grid, low):
    """Stand each building on the ground, with heights measured from `low`.

    Returns the lifted features and the median of (terrain - model ground), which
    shows whether the two use the same height datum.
    """
    buildings = {}
    for index, feature in enumerate(features):
        buildings.setdefault(feature["properties"].get("building_id", -index - 1), []).append(feature)

    lifted, differences = [], []
    for parts in buildings.values():
        lowest = min(parts, key=lambda f: f["properties"]["base_height"])
        geometry = lowest["geometry"]
        rings = ([p[0] for p in geometry["coordinates"]] if geometry["type"] == "MultiPolygon"
                 else [geometry["coordinates"][0]])
        heights = [grid.at(point[0], point[1]) for ring in rings for point in ring]
        heights = [h for h in heights if not math.isnan(h)]
        if not heights:
            continue
        ground = float(np.median(heights))
        if "base_elev_m" in lowest["properties"]:
            differences.append(ground - lowest["properties"]["base_elev_m"])
        floor = lowest["properties"]["base_height"]
        for part in parts:
            properties = dict(part["properties"])
            properties["base_height"] = round(ground - low + properties["base_height"] - floor, 2)
            lifted.append({"type": "Feature", "properties": properties, "geometry": part["geometry"]})
    offset = float(np.median(differences)) if differences else None
    return lifted, offset


def _extend_edges(z):
    """Carry the outermost ground into empty cells, so no walls drop to zero."""
    z = z.copy()
    for lines in (z, z.T):
        for line in lines:
            empty = np.isnan(line)
            if empty.any() and not empty.all():
                where = np.arange(line.size)
                line[empty] = np.interp(where[empty], where[~empty], line[~empty])
    return z


def relief_files(gpkg):
    """Make what RustGIS needs to draw a terrain output as smooth relief.

    `gpkg` is a *_terrain.gpkg with its *_dem.asc beside it. Returns the relief
    GeoPackage, the relief DEM and the CRS. Both are reused when up to date.
    """
    import fiona
    from ifc_geobim import save_geopackage

    stem = os.path.splitext(gpkg)[0]
    dem = stem + "_dem.asc"
    if not os.path.exists(dem):
        raise ValueError(f"{os.path.basename(dem)} is missing beside the GeoPackage")
    names = fiona.listlayers(gpkg)
    with fiona.open(gpkg, layer=names[0]) as layer:
        crs = layer.crs.to_string()

    out_gpkg, out_dem = stem + "_relief.gpkg", stem + "_relief_dem.asc"
    if all(os.path.exists(p) and os.path.getmtime(p) >= os.path.getmtime(gpkg) for p in (out_gpkg, out_dem)):
        return out_gpkg, out_dem, crs

    grid = _cropped(read_ascii(dem))
    low = float(np.nanmin(grid.z))
    rows, cols = grid.z.shape
    x0, y0 = grid.xmin, grid.ymin
    x1, y1 = x0 + cols * grid.cell, y0 + rows * grid.cell
    layers = {"terrain extent": [_extent(x0, y0, x1, y1, low)]}
    for name in names:
        if name.endswith(" on terrain"):
            with fiona.open(gpkg, layer=name) as layer:
                parts = [{"type": "Feature", "properties": dict(f["properties"]),
                          "geometry": dict(f["geometry"])} for f in layer]
            lifted = lift(parts, grid, low)[0]
            if lifted:
                layers[name[:-len(" on terrain")] + " on relief"] = lifted
    for path in (out_gpkg, out_dem):
        if os.path.exists(path):
            os.remove(path)
    save_geopackage(out_gpkg, out_gpkg, layers, crs)
    write_ascii(out_dem, Grid(_extend_edges(grid.z) - low, x0, y0, grid.cell), crs)
    return out_gpkg, out_dem, crs


def _extent(x0, y0, x1, y1, low):
    ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
    return {"type": "Feature", "properties": {"lowest_ground_m": round(low, 2)},
            "geometry": {"type": "Polygon", "coordinates": [ring]}}


def make_terrain(sources, buildings="", crs="", cell=1.0, save=None, progress=print):
    """Build the DEM, lifted buildings and 3D web page, and write them.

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
    ground = _cropped(grid)
    low = float(np.nanmin(ground.z))
    rows, cols = ground.z.shape

    progress("Writing the output ...")
    layers = {"terrain extent": [_extent(ground.xmin, ground.ymin, ground.xmin + cols * cell,
                                         ground.ymin + rows * cell, low)]}
    offset, missing = None, 0
    if parts:
        lifted, offset = lift(parts, grid, low)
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
