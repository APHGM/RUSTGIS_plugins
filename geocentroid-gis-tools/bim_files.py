"""Converting an IFC to the GeoPackage that Load BIM shows, and finding it again.

Converting a large model takes minutes, which only a RustGIS tool is allowed.
"""
import glob
import os
import statistics

import bim
from ifc_geobim import load_model, save_geopackage

# Above this size the conversion may not fit in a button's 120 seconds.
LARGE_IFC = 25_000_000


def converted(ifc_path):
    """The newest GeoPackage made from this IFC since it was last exported, or None."""
    stem = glob.escape(os.path.splitext(ifc_path)[0])
    found = [p for p in glob.glob(stem + "_bim*.gpkg") if os.path.getmtime(p) >= os.path.getmtime(ifc_path)]
    return max(found, key=os.path.getmtime) if found else None


def convert(ifc_path, epsg="", points=(), progress=None):
    """Write <model>_bim.gpkg. `points` are 'E, N, lat, long' texts.

    Returns (GeoPackage path, {discipline: count}, warnings).
    """
    say = progress or (lambda text: None)
    points = [bim.parse_point(t) for t in points if str(t or "").strip()]
    say("Reading the IFC …")
    data = load_model(ifc_path, progress=say)
    warnings = data["warnings"]
    crs = str(epsg or "").strip()
    if crs.isdigit():
        crs = "EPSG:" + crs

    control = None
    if points:
        crs = crs or bim.utm_for(points[0][2], points[0][3])
        control, notes = bim.fit_points(points, crs)
        warnings = notes + warnings
    else:
        crs = crs or str((data["placement"] or {}).get("crs") or "")
        if not crs:
            raise ValueError("The model names no coordinate system: give an EPSG code or lat/long points")
        if bim.is_local(data):
            warnings.insert(0, "The model uses local coordinates, so it is not in its real place: "
                               "convert again with lat/long points")

    say("Building the layers …")
    layers, _ = bim.place_bim(data, crs, control)
    stem = os.path.splitext(os.path.basename(ifc_path))[0]
    named = {f"{stem} {name}": features for name, features in layers.items()}
    say("Saving …")
    gpkg = save_geopackage(None, os.path.splitext(ifc_path)[0] + "_bim.gpkg", named, crs)
    return gpkg, {name: len(features) for name, features in layers.items()}, warnings


def contents(gpkg):
    """Layer names, storeys from the lowest up, and the CRS of a converted model."""
    import fiona

    names = fiona.listlayers(gpkg)
    heights, crs = {}, ""
    for name in names:
        with fiona.open(gpkg, layer=name) as layer:
            crs = layer.crs.to_string()
            for feature in layer:
                p = feature["properties"]
                if "storey" not in p:
                    raise ValueError("That GeoPackage was not made by Load BIM")
                heights.setdefault(p["storey"], []).append(p["base_elev_m"])
    heights.pop("(none)", None)
    return names, sorted(heights, key=lambda s: statistics.median(heights[s])), crs
