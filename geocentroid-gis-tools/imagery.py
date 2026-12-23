"""Turn an ECW, which RustGIS cannot read, into a GeoTIFF of the terrain's area.

QGIS does the reading: its GDAL has the ECW driver.
"""
import glob
import os
import subprocess


def find_qgis():
    """The newest installed QGIS folder that can read ECW, or None."""
    found = [root for root in glob.glob(r"C:\Program Files\QGIS*")
             if os.path.exists(os.path.join(root, "bin", "gdal_translate.exe"))
             and glob.glob(os.path.join(root, "apps", "gdal", "lib", "gdalplugins", "gdal_ECW*.dll"))]
    return max(found, key=os.path.getmtime) if found else None


def command(qgis, source, output, bounds, crs, pixel):
    x0, y0, x1, y1 = bounds
    return [os.path.join(qgis, "bin", "gdal_translate.exe"), "-q",
            "-projwin", str(x0), str(y1), str(x1), str(y0), "-projwin_srs", crs,
            "-tr", str(pixel), str(pixel), "-r", "average", "-b", "1", "-b", "2", "-b", "3",
            "-of", "COG", "-co", "COMPRESS=JPEG", "-co", "QUALITY=85", source, output]


def ecw_to_tiff(source, output, bounds, crs, pixel=0.5):
    qgis = find_qgis()
    if not qgis:
        raise ValueError("RustGIS cannot read ECW, and no QGIS with ECW support was found to convert it")
    env = dict(os.environ,
               PATH=os.path.join(qgis, "bin") + os.pathsep + os.environ.get("PATH", ""),
               GDAL_DRIVER_PATH=os.path.join(qgis, "apps", "gdal", "lib", "gdalplugins"),
               GDAL_DATA=os.path.join(qgis, "apps", "gdal", "share", "gdal"),
               PROJ_LIB=os.path.join(qgis, "share", "proj"),
               PROJ_DATA=os.path.join(qgis, "share", "proj"))
    run = subprocess.run(command(qgis, source, output, bounds, crs, pixel), env=env,
                         capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if run.returncode or not os.path.exists(output):
        raise ValueError(f"QGIS could not convert the ECW: {run.stderr.strip()[-300:]}")
    return output
