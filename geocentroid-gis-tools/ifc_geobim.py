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

# Not part of the building itself, or (site terrain) large enough to hide it.
_SKIP_CLASSES = ("IfcOpeningElement", "IfcSpace", "IfcSite", "IfcAnnotation",
                 "IfcGrid", "IfcVirtualElement")
_PROJECTED_THRESHOLD = 10000.0  # metres from zero: already map coordinates
_MISMATCH_WARNING = 100.0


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


def read_elements(model):
    """Footprint, height range and identity of every building element."""
    import numpy as np
    import shapely
    import ifcopenshell.geom
    import ifcopenshell.util.element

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
            })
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


def load_model(path):
    """Read an IFC file. Returns the data needed by place_layers."""
    import ifcopenshell
    import shapely

    model = ifcopenshell.open(path)
    elements, failed = read_elements(model)
    if not elements:
        raise ValueError("No building geometry found in the IFC file")
    boxes = shapely.bounds([e["footprint"] for e in elements])
    centre = ((boxes[:, 0].min() + boxes[:, 2].max()) / 2.0,
              (boxes[:, 1].min() + boxes[:, 3].max()) / 2.0)
    placement, warnings = choose_placement(centre, read_sidecar(path), read_map_conversion(model))
    if failed:
        warnings.append(f"{failed} element(s) had no usable footprint")
    return {"elements": elements, "placement": placement, "warnings": warnings}


def place_layers(data, crs):
    """Move the elements into `crs` and build the output layers.

    Returns {"elements": [...], "outline": [...]} as GeoJSON features in map
    coordinates of `crs`. Heights are metres above the lowest point of the model.
    """
    import numpy as np
    import shapely
    from shapely.geometry import mapping

    placement = data["placement"] or {"transform": _identity, "height": 0.0}
    transform, lift = placement["transform"], placement["height"]

    def move(coords):
        x, y = transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    ground = min(e["zmin"] for e in data["elements"])
    features, footprints = [], []
    for element in sorted(data["elements"], key=lambda e: (e["zmin"], e["zmax"])):
        geometry = _polygonal(shapely.transform(element["footprint"], move))
        if geometry is None:
            continue
        footprints.append(geometry)
        features.append({"type": "Feature", "geometry": mapping(geometry), "properties": {
            "ifc_class": element["ifc_class"], "name": element["name"],
            "storey": element["storey"], "ifc_guid": element["guid"],
            "base_elev_m": round(element["zmin"] + lift, 3),
            "top_elev_m": round(element["zmax"] + lift, 3),
            "base_height": round(element["zmin"] - ground, 3),
            "height": round(element["zmax"] - element["zmin"], 3),  # thickness above base_height
            "area_m2": round(geometry.area, 2),
        }})

    # Close hairline gaps between neighbouring elements before dissolving.
    merged = shapely.union_all(footprints, grid_size=0.001).buffer(0.05).buffer(-0.05)
    top = max(e["zmax"] for e in data["elements"])
    outline = [{"type": "Feature", "geometry": mapping(part), "properties": {
        "base_elev_m": round(ground + lift, 3), "top_elev_m": round(top + lift, 3),
        "height": round(top - ground, 3), "area_m2": round(part.area, 2),
    }} for part in getattr(merged, "geoms", [merged]) if not part.is_empty]
    return {"elements": features, "outline": outline}


def to_wgs84(features, crs):
    """Copy of the features in longitude/latitude."""
    import numpy as np
    import shapely
    from pyproj import Transformer
    from shapely.geometry import mapping, shape

    transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)

    def convert(coords):
        lon, lat = transformer.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([lon, lat])

    return [dict(f, geometry=mapping(shapely.transform(shape(f["geometry"]), convert)))
            for f in features]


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
