"""
Read an IFC model and place it on the map.

Placement comes from, in order of trust: the "<model>.georef.json" file written
by the pyRevit export button, the IFC's own IfcMapConversion (or the IFC2x3
ePSet_MapConversion), or coordinates that are already map coordinates.

Each element becomes a footprint polygon with its storey and heights, so that
RustGIS can raise it in 3D.
"""
import json
import math
import multiprocessing
import os
import re
import tempfile

# Not part of the building itself, or (site terrain) large enough to hide it.
_SKIP_CLASSES = ("IfcOpeningElement", "IfcSpace", "IfcSite", "IfcAnnotation",
                 "IfcGrid", "IfcVirtualElement")
_PROJECTED_THRESHOLD = 10000.0  # metres from zero: already map coordinates
_MISMATCH_WARNING = 100.0
_SAME_BUILDING_OVERLAP = 0.3  # share of the smaller footprint
_SAME_LEVEL = 0.5  # metres


def sidecar_path(ifc_path):
    return os.path.splitext(ifc_path)[0] + ".georef.json"


def _epsg_from(text):
    match = re.search(r"EPSG\D{0,3}(\d{4,6})", str(text or ""), re.IGNORECASE)
    return "EPSG:" + match.group(1) if match else None


def _affine(origin, x_axis, y_axis):
    def apply(x, y):
        return (origin[0] + x_axis[0] * x + y_axis[0] * y,
                origin[1] + x_axis[1] * x + y_axis[1] * y)
    return apply


def _identity(x, y):
    return x, y


def read_map_conversion(model):
    """Return {"crs", "transform", "height"} from the IFC, or None.

    The transform takes model coordinates in metres to map metres.
    """
    import ifcopenshell.util.element
    import ifcopenshell.util.unit

    project_unit = ifcopenshell.util.unit.calculate_unit_scale(model)
    conversion, crs_name, map_unit = None, None, None

    if model.schema != "IFC2X3":
        found = model.by_type("IfcMapConversion")
        if found:
            mc = found[0]
            conversion = {name: getattr(mc, name) for name in
                          ("Eastings", "Northings", "OrthogonalHeight",
                           "XAxisAbscissa", "XAxisOrdinate", "Scale")}
            target = mc.TargetCRS
            crs_name = getattr(target, "Name", None)
            unit = getattr(target, "MapUnit", None)
            if unit is not None:
                map_unit = {"MILLI": 0.001, "CENTI": 0.01}.get(getattr(unit, "Prefix", None), 1.0)
                factor = getattr(unit, "ConversionFactor", None)
                if factor is not None:
                    map_unit = float(factor.ValueComponent.wrappedValue)
    else:
        for owner in list(model.by_type("IfcSite")) + list(model.by_type("IfcProject")):
            psets = ifcopenshell.util.element.get_psets(owner)
            if "ePSet_MapConversion" in psets:
                conversion = psets["ePSet_MapConversion"]
                crs_name = psets.get("ePSet_ProjectedCRS", {}).get("Name")
                break

    if not conversion or conversion.get("Eastings") is None:
        return None

    map_unit = map_unit or project_unit
    scale = conversion.get("Scale") or 1.0
    a = conversion.get("XAxisAbscissa")
    o = conversion.get("XAxisOrdinate")
    a = 1.0 if a is None else float(a)
    o = 0.0 if o is None else float(o)
    length = math.hypot(a, o) or 1.0
    a, o = a / length, o / length
    k = float(scale) * map_unit / project_unit
    origin = (float(conversion["Eastings"]) * map_unit,
              float(conversion["Northings"]) * map_unit)
    return {
        "crs": _epsg_from(crs_name),
        "transform": _affine(origin, (k * a, k * o), (-k * o, k * a)),
        "height": float(conversion.get("OrthogonalHeight") or 0.0) * map_unit,
    }


def read_sidecar(ifc_path):
    path = sidecar_path(ifc_path)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    box = data["internal_bbox"]
    return {
        "crs": _epsg_from(data.get("crs")),
        "transform": _affine(data["origin"], data["x_axis"], data["y_axis"]),
        "height": float(data["origin"][2]),
        "centre": ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0),
    }


def choose_placement(centre, sidecar, conversion):
    """Pick how to turn the IFC's coordinates into map coordinates.

    `centre` is the middle of the geometry as read. Returns (placement or None,
    warnings); placement is {"crs", "transform", "height", "source"}.
    """
    in_map = max(abs(centre[0]), abs(centre[1])) > _PROJECTED_THRESHOLD
    candidates = [("IFC coordinates", _identity, 0.0)]
    if conversion:
        candidates.append(("IFC map conversion", conversion["transform"], conversion["height"]))

    if sidecar:
        # The export button records where the model should end up, so test each
        # way of reading the coordinates against that.
        candidates.append(("pyRevit georeference", sidecar["transform"], sidecar["height"]))
        expected = sidecar["transform"](*sidecar["centre"])

        def miss(candidate):
            x, y = candidate[1](*centre)
            return math.hypot(x - expected[0], y - expected[1])

        source, transform, height = min(reversed(candidates), key=miss)
        warnings = []
        distance = miss((source, transform, height))
        if distance > _MISMATCH_WARNING:
            warnings.append(f"Model centre is {distance:.0f} m from the position Revit reported")
        crs = sidecar["crs"] or (conversion or {}).get("crs")
        return {"crs": crs, "transform": transform, "height": height, "source": source}, warnings

    if conversion:
        x, _y = conversion["transform"](0.0, 0.0)
        if in_map and abs(x) > _PROJECTED_THRESHOLD:
            return ({"crs": conversion["crs"], "transform": _identity, "height": 0.0,
                     "source": "IFC coordinates"},
                    ["The IFC holds map coordinates twice; the map conversion was not added again"])
        return dict(conversion, source="IFC map conversion"), []

    if in_map:
        return {"crs": None, "transform": _identity, "height": 0.0,
                "source": "IFC coordinates"}, []
    return None, ["The IFC is not georeferenced"]


def read_elements(model, progress=None):
    """Footprint, height range and identity of every building element."""
    import numpy as np
    import shapely
    import ifcopenshell.geom
    import ifcopenshell.util.element
    from bim import discipline

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    skip = [e for name in _SKIP_CLASSES for e in model.by_type(name)]
    iterator = ifcopenshell.geom.iterator(settings, model, multiprocessing.cpu_count(), exclude=skip)

    elements, failed = [], 0
    if not iterator.initialize():
        return elements, failed
    while True:
        shape = iterator.get()
        verts = np.array(shape.geometry.verts).reshape(-1, 3)
        faces = np.array(shape.geometry.faces).reshape(-1, 3)
        footprint = None
        if len(faces):
            # Work near zero: map-sized numbers lose precision in polygon unions.
            anchor = verts[0, :2].copy()
            triangles = shapely.polygons((verts[:, :2] - anchor)[faces])
            triangles = triangles[shapely.area(triangles) > 1e-6]
            if len(triangles):
                merged = shapely.union_all(shapely.make_valid(triangles), grid_size=0.001)
                if not merged.is_empty and merged.area > 0:
                    footprint = shapely.transform(merged, lambda c: c + anchor)
        if footprint is None:
            failed += 1
        else:
            entity = model.by_id(shape.id)
            container = ifcopenshell.util.element.get_container(entity)
            elements.append({
                "footprint": footprint,
                "zmin": float(verts[:, 2].min()),
                "zmax": float(verts[:, 2].max()),
                "ifc_class": entity.is_a(),
                "name": entity.Name or "",
                "guid": entity.GlobalId,
                "storey": (container.Name or "") if container else "",
                "discipline": discipline(entity),
            })
        if progress and (len(elements) + failed) % 500 == 0:
            progress(f"{len(elements) + failed} elements read …")
        if not iterator.next():
            break
    return elements, failed


def _polygonal(geometry):
    """Polygons only: unions can leave stray lines behind."""
    from shapely.geometry import MultiPolygon

    parts = [g for g in getattr(geometry, "geoms", [geometry]) if g.geom_type in ("Polygon", "MultiPolygon")]
    polygons = [p for g in parts for p in getattr(g, "geoms", [g])]
    if not polygons:
        return None
    return polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)


def load_model(path, progress=None):
    """Read an IFC file. Returns the data needed by place_layers."""
    import ifcopenshell
    import shapely

    model = ifcopenshell.open(path)
    elements, failed = read_elements(model, progress)
    if not elements:
        raise ValueError("No building geometry found in the IFC file")
    boxes = shapely.bounds([e["footprint"] for e in elements])
    centre = ((boxes[:, 0].min() + boxes[:, 2].max()) / 2.0,
              (boxes[:, 1].min() + boxes[:, 3].max()) / 2.0)
    placement, warnings = choose_placement(centre, read_sidecar(path), read_map_conversion(model))
    if failed:
        warnings.append(f"{failed} element(s) had no usable footprint")
    return {"elements": elements, "placement": placement, "warnings": warnings}


def group_buildings(footprints):
    """Label elements that are stacked on each other as one building.

    Floors of a building cover much of each other in plan, while neighbouring
    buildings only touch, so a plain "do they intersect" test is not enough.
    """
    import shapely

    parent = list(range(len(footprints)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    areas = shapely.area(footprints)
    first, second = shapely.STRtree(footprints).query(footprints, predicate="intersects")
    pairs = first < second
    first, second = first[pairs], second[pairs]
    if len(first):
        shapes = shapely.set_precision(footprints, 0.001)
        shared = shapely.area(shapely.intersection(shapes[first], shapes[second]))
        for i, j, overlap in zip(first, second, shared):
            if overlap > _SAME_BUILDING_OVERLAP * min(areas[i], areas[j]):
                parent[find(i)] = find(j)

    numbers = {}
    return [numbers.setdefault(find(i), len(numbers) + 1) for i in range(len(footprints))]


def _floor_numbers(bases):
    """1 for the lowest level; bases within half a metre share a level."""
    floors, number, level = {}, 0, None
    for index in sorted(range(len(bases)), key=bases.__getitem__):
        if level is None or bases[index] - level > _SAME_LEVEL:
            number, level = number + 1, bases[index]
        floors[index] = number
    return [floors[i] for i in range(len(bases))]


def place_layers(data, crs):
    """Move the elements into `crs` and build the output layers.

    Returns {"elements": [...], "outline": [...]} as GeoJSON features in map
    coordinates of `crs`. Each building stands on the map's ground: heights are
    metres above that building's own lowest point, so buildings on a slope do
    not float. True levels are kept in base_elev_m and top_elev_m.
    """
    import numpy as np
    import shapely
    from shapely.geometry import mapping

    placement = data["placement"] or {"transform": _identity, "height": 0.0}
    transform, lift = placement["transform"], placement["height"]

    def move(coords):
        x, y = transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    elements, geometries = [], []
    for element in sorted(data["elements"], key=lambda e: (e["zmin"], e["zmax"])):
        geometry = _polygonal(shapely.transform(element["footprint"], move))
        if geometry is not None:
            elements.append(element)
            geometries.append(geometry)

    labels = group_buildings(np.array(geometries, dtype=object))
    members = {}
    for index, label in enumerate(labels):
        members.setdefault(label, []).append(index)

    features = [None] * len(elements)
    outline = []
    for building, indices in members.items():
        ground = min(elements[i]["zmin"] for i in indices)
        top = max(elements[i]["zmax"] for i in indices)
        floors = _floor_numbers([elements[i]["zmin"] for i in indices])
        for i, floor in zip(indices, floors):
            element = elements[i]
            features[i] = {"type": "Feature", "geometry": mapping(geometries[i]), "properties": {
                "building_id": building, "floor": floor,
                "ifc_class": element["ifc_class"], "name": element["name"],
                "storey": element["storey"], "ifc_guid": element["guid"],
                "base_elev_m": round(element["zmin"] + lift, 3),
                "top_elev_m": round(element["zmax"] + lift, 3),
                "base_height": round(element["zmin"] - ground, 3),
                "height": round(element["zmax"] - element["zmin"], 3),  # thickness above base_height
                "area_m2": round(geometries[i].area, 2),
            }}
        # Close hairline gaps between parts before dissolving.
        merged = shapely.union_all([geometries[i] for i in indices], grid_size=0.001).buffer(0.05).buffer(-0.05)
        merged = _polygonal(merged)
        if merged is not None:
            outline.append({"type": "Feature", "geometry": mapping(merged), "properties": {
                "building_id": building, "floors": max(floors),
                "base_elev_m": round(ground + lift, 3), "top_elev_m": round(top + lift, 3),
                "height": round(top - ground, 3), "area_m2": round(merged.area, 2),
            }})
    return {"elements": features, "outline": outline}


def save_geopackage(chosen, default, layers, crs):
    """Write to `chosen`, or to an unused name based on `default`. Returns the path."""
    if chosen:
        write_geopackage(chosen, layers, crs)
        return chosen
    stem, ext = os.path.splitext(default)
    for folder_stem in (stem, os.path.join(tempfile.gettempdir(), os.path.basename(stem))):
        path, number = folder_stem + ext, 1
        while os.path.exists(path):
            number += 1
            path = f"{folder_stem}_{number}{ext}"
        try:
            write_geopackage(path, layers, crs)
            return path
        except Exception as exc:
            error = exc
    raise error


def write_geopackage(path, layers, crs):
    """Write {layer name: features} into one GeoPackage, in `crs`."""
    import fiona
    from pyproj import CRS

    wkt = CRS.from_user_input(crs).to_wkt()
    types = {str: "str", float: "float", int: "int"}
    for name, features in layers.items():
        schema = {"geometry": "Unknown",
                  "properties": {k: types[type(v)] for k, v in features[0]["properties"].items()}}
        with fiona.open(path, "w", driver="GPKG", layer=name, schema=schema, crs_wkt=wkt) as dst:
            dst.writerecords(features)
