# Export IFC for RustGIS (pyRevit button)

1. In Revit, open the pyRevit tab and choose **Settings**.
2. Under **Custom Extension Directories**, add this `pyrevit` folder.
3. Choose **Save Settings and Reload**. A **RustGIS** tab appears.
4. Open the model and click **Export IFC for RustGIS**.

It writes `<name>.ifc` and `<name>.georef.json`. Keep the two together, then use
**Load IFC (GeoBIM 3D)** in RustGIS. The model's shared coordinates must be set
to the coordinate system you name when exporting.
