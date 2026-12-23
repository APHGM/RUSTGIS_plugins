# geocentroid-gis-tools

A RustGIS process plugin providing GIS utilities for survey and estimation workflows.

## Features

| Command | Description |
|---|---|
| **Set Projection** | Assign an EPSG CRS to all selected layers |
| **Import Drone Data** | From a raw DJI folder: photo footprints, coverage per flight, flight path, KML survey areas and ground control points |
| **Load IFC (GeoBIM)** | Place an IFC model from its georeference and raise it in 3D. Export from Revit with the [pyRevit button](pyrevit/README.md) |
| **Load Terrain** | Make a DEM from classified LAS/LAZ ground points, show it as smooth 3D terrain and stand the loaded buildings on it |
| **Open Terrain** | Smooth 3D terrain with your GeoTIFF or ECW (ECW needs QGIS) or satellite imagery draped. Loads the output of `RustGIS-Terrain.exe`, the standalone program for large point clouds (on the Releases page). It also writes a smooth 3D web page of the terrain and buildings |
| **Load BIM** / **Show Storey** | Load a Revit IFC by discipline at true levels and show one storey; for large models run **Tools pane › Plugins › Convert BIM Model** first, which can also place a local model with Google lat/long |
| **Load Folder** | Load all shapefiles in a folder as one layer, including local (truncated) coordinates |
| **Load Basemap** | Add web tile basemap (Google, Bing, OSM, ESRI) |
| **Merge All Layers** | Combine all vector layers; adds `source_layer` attribute |
| **Export DXF** | Export to DXF with coordinate reprojection |
| **Export Layer** | Save active layer to GPKG / SHP / GeoJSON / KML / KMZ |
| **Save to Original File** | Overwrite source file retaining original format |
| **Export Table to CSV** | Export attribute table (Excel-compatible UTF-8 BOM) |
| **Check Containment** | Find polygons inside other polygons; compute net area |
| **Fix Donuts** | Cut inner polygons as holes; correct area measurement |
| **◀ Prev / Next Feature ▶** | Navigate features one by one with auto-zoom and table selection |

## Installation

Drop the `.rgplugin` file onto the RustGIS window (uninstall previous version first).

## Requirements

- RustGIS 1.x
- Python 3.12 (managed by RustGIS)
- `ezdxf>=1.3`, `pyproj>=3.6`, `shapely>=2.0`, `fiona>=1.9`

## Author

Arun Prashad — [geocentroid.ai](https://geocentroid.ai)
