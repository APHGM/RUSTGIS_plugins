"""
Build map layers from a folder of raw DJI data.

Reads the XMP metadata inside each JPG (position, gimbal angles, focal length,
laser range), the KML survey areas and any ground control text files in the
same folder. All output is WGS 84 longitude/latitude GeoJSON.

Footprints assume flat ground at the laser-measured distance below the drone
and ignore lens distortion.
"""
import math
import os
import re
import struct
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# Across-track tilt in degrees of cameras that are fixed at an angle inside the
# payload, keyed by (product name, file name suffix). Positive is towards image
# right. The XMP gimbal angles do not include it. The L3 value was measured from
# the overlap between simultaneous left and right photos.
CAMERA_TILT = {("L3", "LV"): -23.0, ("L3", "RV"): 23.0}

_FLIGHT_GAP_SECONDS = 90  # a longer pause between photos starts a new flight
_CONTROL_NAME_RE = re.compile(r"gcp|control", re.IGNORECASE)
_CREATED_RE = re.compile(rb'xmp:CreateDate="([^"]*)"')
_XMP_RE = re.compile(rb'drone-dji:(\w+)="([^"]*)"')
_HEADER_BYTES = 256 * 1024
_MAX_RAY_FROM_NADIR = 80.0  # beyond this a corner is at or above the horizon
_MAX_OFF_NADIR_PITCH = 15.0  # steeper shots would smear across the coverage


def _number(tags, key):
    try:
        return float(tags[key])
    except (KeyError, ValueError):
        return None


def _jpeg_size(data):
    """Return (width, height) from the JPEG frame header, or None."""
    i = 2
    while i + 9 < len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    return None


def _capture_time(tags, data):
    """UTC capture time as ISO text. Some cameras leave UTCAtExposure zeroed."""
    exposure = tags.get("UTCAtExposure", "")
    if exposure and not exposure.startswith("0000"):
        return exposure
    match = _CREATED_RE.search(data)
    if not match:
        return ""
    try:
        created = datetime.fromisoformat(match.group(1).decode())
    except ValueError:
        return ""
    if created.tzinfo:
        created = created.astimezone(timezone.utc).replace(tzinfo=None)
    return created.isoformat()


def read_photo(path):
    """Return the metadata of one DJI photo, or None if it has no position."""
    with open(path, "rb") as f:
        data = f.read(_HEADER_BYTES)
    tags = {k.decode(): v.decode("utf-8", "replace") for k, v in _XMP_RE.findall(data)}
    lat = _number(tags, "GpsLatitude")
    lon = _number(tags, "GpsLongitude")
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None

    name = os.path.basename(path)
    suffix = os.path.splitext(name)[0].rsplit("_", 1)[-1].upper()
    pitch = _number(tags, "GimbalPitchDegree")
    pitch = -90.0 if pitch is None else pitch
    yaw = _number(tags, "GimbalYawDegree") or 0.0
    roll = _number(tags, "GimbalRollDegree") or 0.0

    # A gimbal reporting roll 180 is flipped over: the top of the image faces
    # the opposite way to the reported yaw.
    heading = (yaw + 180.0) % 360.0 if abs(roll) > 90 else yaw % 360.0

    height, source = None, None
    distance = _number(tags, "LRFTargetDistance")
    if tags.get("LRFStatus") == "Normal" and distance and distance > 1:
        height = distance * math.cos(math.radians(90.0 + pitch))
        source = "laser"
    if not height or height <= 1:
        height = _number(tags, "RelativeAltitude")
        source = "takeoff"

    return {
        "file": name,
        "path": path,
        "flight": os.path.basename(os.path.dirname(path)),
        "camera": suffix,
        "product": tags.get("ProductName", ""),
        "lat": lat,
        "lon": lon,
        "altitude": _number(tags, "AbsoluteAltitude"),
        "height": height,
        "height_source": source,
        "pitch": pitch,
        "heading": heading,
        "focal_px": _number(tags, "CalibratedFocalLength"),
        "size": _jpeg_size(data),
        "time": _capture_time(tags, data),
        "rtk": tags.get("RtkFlag", ""),
    }


def footprint_offsets(photo):
    """Ground corners as (east, north) metres from the drone, or None."""
    height, focal, size = photo["height"], photo["focal_px"], photo["size"]
    if not height or height <= 1 or not focal or not size:
        return None
    half_w = size[0] / 2.0 / focal
    half_h = size[1] / 2.0 / focal
    tilt = math.radians(CAMERA_TILT.get((photo["product"], photo["camera"]), 0.0))
    lean = math.radians(90.0 + photo["pitch"])  # forward of straight down
    heading = math.radians(photo["heading"])

    corners = []
    for x, y in ((-half_w, half_h), (half_w, half_h), (half_w, -half_h), (-half_w, -half_h)):
        # Camera ray as (right, forward, down), tilted sideways then forward.
        right = x * math.cos(tilt) + math.sin(tilt)
        down = math.cos(tilt) - x * math.sin(tilt)
        forward = y * math.cos(lean) + down * math.sin(lean)
        down = down * math.cos(lean) - y * math.sin(lean)
        if down <= 0 or math.degrees(math.atan2(math.hypot(right, forward), down)) > _MAX_RAY_FROM_NADIR:
            return None
        r, f = right / down * height, forward / down * height
        corners.append((r * math.cos(heading) + f * math.sin(heading),
                        f * math.cos(heading) - r * math.sin(heading)))
    return corners


def _metres_per_degree(lat):
    phi = math.radians(lat)
    return (111412.84 * math.cos(phi) - 93.5 * math.cos(3 * phi),
            111132.92 - 559.82 * math.cos(2 * phi))


def _feature(geom_type, coordinates, properties):
    return {"type": "Feature",
            "geometry": {"type": geom_type, "coordinates": coordinates},
            "properties": properties}


def _footprint_feature(photo):
    if abs(90.0 + photo["pitch"]) > _MAX_OFF_NADIR_PITCH:
        return None
    offsets = footprint_offsets(photo)
    if offsets is None:
        return None
    per_lon, per_lat = _metres_per_degree(photo["lat"])
    ring = [[photo["lon"] + e / per_lon, photo["lat"] + n / per_lat] for e, n in offsets]
    ring.append(ring[0])
    return _feature("Polygon", [ring], {
        "flight": photo["flight"],
        "file": photo["file"],
        "camera": photo["camera"],
        "time_utc": photo["time"],
        "height_m": round(photo["height"], 1),
        "height_from": photo["height_source"],
        "gsd_cm": round(photo["height"] / photo["focal_px"] * 100, 2),
        "heading": round(photo["heading"], 1),
        "path": photo["path"],
    })


def _track_length(coords):
    total = 0.0
    for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
        per_lon, per_lat = _metres_per_degree(y1)
        total += math.hypot((x2 - x1) * per_lon, (y2 - y1) * per_lat)
    return total


def _coverage_features(footprints):
    """Dissolve the photo footprints into one outline per flight."""
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    by_flight = {}
    for feat in footprints:
        by_flight.setdefault(feat["properties"]["flight"], []).append(shape(feat["geometry"]))

    features = []
    for flight, polygons in sorted(by_flight.items()):
        union = unary_union(polygons)
        per_lon, per_lat = _metres_per_degree(union.centroid.y)
        features.append({
            "type": "Feature",
            "geometry": mapping(union),
            "properties": {"flight": flight, "photos": len(polygons),
                           "area_ha": round(union.area * per_lon * per_lat / 10000.0, 2)},
        })
    return features


def read_kml_areas(path):
    """Lines and polygons of one KML file; closed lines become polygons."""
    features = []
    stem = os.path.splitext(os.path.basename(path))[0]
    for element in ET.parse(path).getroot().iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag not in ("LineString", "LinearRing"):
            continue
        coords = []
        for node in element.iter():
            if node.tag.rsplit("}", 1)[-1] == "coordinates" and node.text:
                for token in node.text.split():
                    parts = token.split(",")
                    coords.append([float(parts[0]), float(parts[1])])
        if len(coords) < 2:
            continue
        properties = {"name": stem, "file": os.path.basename(path)}
        if len(coords) >= 4 and coords[0] == coords[-1]:
            features.append(_feature("Polygon", [coords], properties))
        else:
            features.append(_feature("LineString", coords, properties))
    return features


def _split_flights(photos):
    """Number the flights inside a folder that holds more than one."""
    by_folder = {}
    for photo in photos:
        by_folder.setdefault(photo["flight"], []).append(photo)
    for folder, group in by_folder.items():
        group.sort(key=lambda p: (p["time"], p["file"]))
        number, previous, numbers = 1, None, []
        for photo in group:
            try:
                now = datetime.fromisoformat(photo["time"])
            except ValueError:
                now = previous
            if previous and now and (now - previous).total_seconds() > _FLIGHT_GAP_SECONDS:
                number += 1
            previous = now
            numbers.append(number)
        if number > 1:
            for photo, flight_number in zip(group, numbers):
                photo["flight"] = f"{folder} ({flight_number})"


def read_control(folder):
    """Ground control from text files named like GCP or control.

    Accepts "name,E,N,height[,description]" rows and OpenDroneMap rows
    "E N height pixel_x pixel_y image name", optionally under a CRS line.
    Returns (points, crs); crs is None unless the files declare exactly one.
    """
    points, seen, declared = [], set(), set()
    for root, _dirs, files in os.walk(folder):
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() not in (".txt", ".csv") or not _CONTROL_NAME_RE.search(name):
                continue
            with open(os.path.join(root, name), encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("+proj") or line.upper().startswith("EPSG:"):
                        declared.add(line)
                        continue
                    row = [v.strip() for v in re.split("[,\t;]", line)]
                    try:
                        if len(row) >= 7 and row[5].lower().endswith((".jpg", ".jpeg")):
                            label, values = row[6], row[0:3]
                        else:
                            label, values = row[0], row[1:4]
                            if len(row) > 4 and row[4].upper().startswith("GCP"):
                                label = row[4]
                        east, north, height = (float(v) for v in values)
                    except (ValueError, IndexError):
                        continue
                    key = (label, round(east, 2), round(north, 2))
                    if key not in seen:
                        seen.add(key)
                        points.append({"name": label, "east": east, "north": north,
                                       "height": height, "file": name})
    return points, declared.pop() if len(declared) == 1 else None


def control_features(points, crs):
    from pyproj import Transformer

    transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    features = []
    for p in points:
        lon, lat = transformer.transform(p["east"], p["north"])
        if math.isfinite(lon) and math.isfinite(lat):
            features.append(_feature("Point", [lon, lat], {
                "name": p["name"], "easting": p["east"], "northing": p["north"],
                "height": p["height"], "file": p["file"],
            }))
    return features


def build_layers(folder, progress=None):
    """Return ([(layer name, features)], [warnings]) for a raw data folder."""
    jpgs, kmls, warnings = [], [], []
    for root, _dirs, files in os.walk(folder):
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext in (".jpg", ".jpeg"):
                jpgs.append(os.path.join(root, name))
            elif ext == ".kml":
                kmls.append(os.path.join(root, name))

    photos, skipped, duplicates, seen = [], 0, 0, set()
    for i, path in enumerate(sorted(jpgs), 1):
        try:
            photo = read_photo(path)
        except OSError as exc:
            photo = None
            warnings.append(f"{os.path.basename(path)}: {exc}")
        if photo and (photo["file"], photo["time"]) in seen:
            duplicates += 1
        elif photo:
            seen.add((photo["file"], photo["time"]))
            photos.append(photo)
        else:
            skipped += 1
        if progress and i % 50 == 0:
            progress(f"Read {i} of {len(jpgs)} photos")
    if skipped:
        warnings.append(f"{skipped} image(s) had no DJI position and were skipped")

    if duplicates:
        warnings.append(f"{duplicates} copies of the same photo were ignored")
    _split_flights(photos)
    photos.sort(key=lambda p: (p["flight"], p["time"], p["file"]))
    footprints = [f for f in map(_footprint_feature, photos) if f]
    if len(footprints) < len(photos):
        warnings.append(f"{len(photos) - len(footprints)} oblique or incomplete photo(s) "
                        "have a centre point but no footprint")

    centres, tracks = [], {}
    for p in photos:
        centres.append(_feature("Point", [p["lon"], p["lat"]], {
            "flight": p["flight"], "file": p["file"], "camera": p["camera"],
            "time_utc": p["time"], "altitude_m": p["altitude"],
            "gimbal_pitch": p["pitch"], "rtk_flag": p["rtk"], "path": p["path"],
        }))
        # Left and right cameras fire together: keep one vertex per exposure.
        exposure = os.path.splitext(p["file"])[0]
        if p["camera"] in ("LV", "RV"):
            exposure = exposure.rsplit("_", 1)[0]
        tracks.setdefault(p["flight"], {}).setdefault(exposure, [p["lon"], p["lat"]])

    flight_paths = []
    for flight, exposures in sorted(tracks.items()):
        coords = list(exposures.values())
        if len(coords) > 1:
            flight_paths.append(_feature("LineString", coords, {
                "flight": flight, "exposures": len(coords),
                "length_m": round(_track_length(coords)),
            }))

    areas = []
    for path in sorted(kmls):
        try:
            areas.extend(read_kml_areas(path))
        except (ET.ParseError, ValueError, IndexError, OSError) as exc:
            warnings.append(f"{os.path.basename(path)}: {exc}")

    layers = [
        ("Drone coverage", _coverage_features(footprints) if footprints else []),
        ("Drone photo footprints", footprints),
        ("Drone flight path", flight_paths),
        ("Drone photo centres", centres),
        ("Drone planned areas", areas),
    ]
    return [(name, feats) for name, feats in layers if feats], warnings
