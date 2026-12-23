"""Load BIM: a Revit model kept as modelled, split by discipline and storey.

Unlike the GIS loader, nothing is regrouped or dropped to the ground: every
element keeps its level relative to the rest of the model.
"""
import math

import numpy as np
import shapely
from pyproj import CRS, Transformer
from shapely.geometry import mapping

from ifc_geobim import _identity, _polygonal

DISCIPLINES = ("Architecture", "Structure", "MEP", "Site and other")
_STRUCTURE = ("IfcBeam", "IfcColumn", "IfcMember", "IfcFooting", "IfcPile", "IfcPlate",
              "IfcReinforcingElement", "IfcElementAssembly")
_ARCHITECTURE = ("IfcWall", "IfcSlab", "IfcRoof", "IfcDoor", "IfcWindow", "IfcStair", "IfcStairFlight",
                 "IfcRamp", "IfcRampFlight", "IfcRailing", "IfcCovering", "IfcCurtainWall",
                 "IfcFurnishingElement", "IfcChimney", "IfcShadingDevice")


def discipline(entity):
    if entity.is_a("IfcDistributionElement"):  # ducts, pipes, cables, fittings, fixtures
        return "MEP"
    if any(entity.is_a(name) for name in _STRUCTURE):
        return "Structure"
    if any(entity.is_a(name) for name in _ARCHITECTURE):
        return "Architecture"
    return "Site and other"


def parse_point(text):
    """'E, N, latitude, longitude' as typed, E and N in metres in the model."""
    values = [float(v) for v in text.replace(";", " ").replace(",", " ").split()]
    if len(values) != 4 or not (-90 <= values[2] <= 90 and -180 <= values[3] <= 180):
        raise ValueError("Type four numbers: model E, model N, latitude, longitude")
    return values


def utm_for(latitude, longitude):
    zone = int((longitude + 180) // 6) % 60 + 1
    return f"EPSG:{(32600 if latitude >= 0 else 32700) + zone}"


def fit_points(points, crs):
    """Turn model E/N into `crs` from one or two points with known lat/long.

    Only moves and rotates: the model's size is never changed. With one point
    model north is taken as map north. Returns (transform, warnings).
    """
    to_map = Transformer.from_crs(CRS.from_epsg(4326), CRS.from_user_input(crs), always_xy=True)
    model = [(p[0], p[1]) for p in points]
    world = [to_map.transform(p[3], p[2]) for p in points]
    angle, warnings = 0.0, []
    if len(points) > 1:
        model_line = (model[1][0] - model[0][0], model[1][1] - model[0][1])
        world_line = (world[1][0] - world[0][0], world[1][1] - world[0][1])
        length = math.hypot(*model_line)
        if length < 1:
            raise ValueError("The two points are the same place in the model")
        angle = math.atan2(world_line[1], world_line[0]) - math.atan2(model_line[1], model_line[0])
        difference = math.hypot(*world_line) - length
        if abs(difference) > max(2.0, 0.02 * length):
            warnings.append(f"The two points are {length:.1f} m apart in the model but "
                            f"{length + difference:.1f} m on the map: check them")
    else:
        warnings.append("One point only: model north was taken as true north")
    cos, sin = math.cos(angle), math.sin(angle)
    mean_model, mean_world = np.mean(model, axis=0), np.mean(world, axis=0)
    east = mean_world[0] - (cos * mean_model[0] - sin * mean_model[1])
    north = mean_world[1] - (sin * mean_model[0] + cos * mean_model[1])

    def transform(x, y):
        return east + cos * x - sin * y, north + sin * x + cos * y

    return transform, warnings


def is_local(data):
    """True when the model's placed position is not a real map coordinate."""
    placement = data["placement"] or {"transform": _identity}
    x, y = placement["transform"](*data["elements"][0]["footprint"].centroid.coords[0])
    return max(abs(x), abs(y)) < 10000


def place_bim(data, crs, control=None):
    """{discipline: GeoJSON features} in `crs`. `control` comes from fit_points."""
    placement = data["placement"] or {"transform": _identity, "height": 0.0}
    transform, lift = placement["transform"], placement["height"]

    def move(coords):
        x, y = transform(coords[:, 0], coords[:, 1])
        if control:
            x, y = control(x, y)
        return np.column_stack([x, y])

    ground = min(e["zmin"] for e in data["elements"])
    heights = {}
    for element in data["elements"]:
        heights.setdefault(element["storey"], []).append(element["zmin"])
    order = sorted((s for s in heights if s), key=lambda s: float(np.median(heights[s])))
    level = {name: number for number, name in enumerate(order, 1)}

    layers = {name: [] for name in DISCIPLINES}
    for element in sorted(data["elements"], key=lambda e: (e["zmin"], e["zmax"])):
        geometry = _polygonal(shapely.transform(element["footprint"], move))
        if geometry is None:
            continue
        layers[element["discipline"]].append({"type": "Feature", "geometry": mapping(geometry), "properties": {
            "storey": element["storey"] or "(none)", "level": level.get(element["storey"], 0),
            "ifc_class": element["ifc_class"], "name": element["name"], "ifc_guid": element["guid"],
            "base_elev_m": round(element["zmin"] + lift, 3), "top_elev_m": round(element["zmax"] + lift, 3),
            "base_height": round(element["zmin"] - ground, 3),
            "height": round(element["zmax"] - element["zmin"], 3),
            "area_m2": round(geometry.area, 2),
        }})
    return {name: features for name, features in layers.items() if features}, order


def storey_filter(storey):
    """The layer filter showing one storey; empty shows everything."""
    return "" if not storey else "storey = '%s'" % storey.replace("'", "''")
