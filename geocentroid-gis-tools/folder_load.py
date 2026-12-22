"""
Load every shapefile in a folder as one layer, so neighbouring tiles can be
compared.

Files without a coordinate system whose numbers are near zero are local
(truncated) coordinates. They are drawn as true metres around latitude 0,
longitude 0, so sizes and gaps between files stay correct.
"""
import os

LOCAL_CRS = "+proj=tmerc +lat_0=0 +lon_0=0 +k=1 +x_0=0 +y_0=0 +ellps=WGS84 +units=m +no_defs"
_LOCAL_LIMIT = 100000.0  # metres from zero


def find_shapefiles(folder):
    return sorted(os.path.join(root, name)
                  for root, _dirs, files in os.walk(folder)
                  for name in files if name.lower().endswith(".shp"))


def read_shapefiles(paths):
    """Return ([record], [warnings]); a record is one feature with its source."""
    import fiona
    from shapely.geometry import shape

    records, warnings = [], []
    for path in paths:
        name = os.path.basename(path)
        try:
            with fiona.open(path) as source:
                crs = source.crs_wkt or None
                for feature in source:
                    if feature["geometry"] is None:
                        continue
                    records.append({"file": name, "crs": crs, "geometry": shape(feature["geometry"]),
                                    "properties": dict(feature["properties"])})
        except Exception as exc:
            warnings.append(f"{name}: {exc}")

    seen = {}
    for record in records:
        seen.setdefault(record["geometry"].wkb, set()).add(record["file"])
    copies = max((len(files) for files in seen.values()), default=0)
    if copies > 1:
        warnings.append(f"{copies} files hold exactly the same geometry, so they draw on top of each other")
    return records, warnings


def needs_crs(records):
    """True when some file has no CRS and is too far from zero to be local."""
    return any(r["crs"] is None and max(map(abs, r["geometry"].bounds)) > _LOCAL_LIMIT for r in records)


def build_features(records, assumed_crs=None):
    """GeoJSON features in longitude/latitude, one per input feature."""
    import numpy as np
    import shapely
    from pyproj import CRS, Transformer
    from shapely.geometry import mapping

    transformers = {}

    def transformer_for(crs):
        if crs not in transformers:
            transformers[crs] = Transformer.from_crs(CRS.from_user_input(crs), "EPSG:4326", always_xy=True)
        return transformers[crs]

    features = []
    for record in records:
        geometry = record["geometry"]
        local = record["crs"] is None and max(map(abs, geometry.bounds)) <= _LOCAL_LIMIT
        crs = record["crs"] or (LOCAL_CRS if local else assumed_crs)
        if crs is None:
            continue
        transformer = transformer_for(crs)

        def convert(coords):
            lon, lat = transformer.transform(coords[:, 0], coords[:, 1])
            return np.column_stack([lon, lat])

        minx, miny, maxx, maxy = geometry.bounds
        properties = {key: value if isinstance(value, (int, float)) else None if value is None else str(value)
                      for key, value in record["properties"].items()}
        properties.update({"source_file": record["file"], "min_x": round(minx, 3), "min_y": round(miny, 3),
                           "max_x": round(maxx, 3), "max_y": round(maxy, 3)})
        features.append({"type": "Feature", "properties": properties,
                         "geometry": mapping(shapely.transform(shapely.force_2d(geometry), convert))})
    return features
