# -*- coding: utf-8 -*-
"""Export the model to IFC with the georeference RustGIS needs.

Writes <name>.ifc and <name>.georef.json side by side. Keep them together.
The model itself is not changed: the export transaction is rolled back.
"""
import codecs
import json
import os

from Autodesk.Revit.DB import (BuiltInCategory, FilteredElementCollector, IFCExportOptions,
                               IFCVersion, Transaction, XYZ)
from pyrevit import forms, revit, script

FOOT = 0.3048
CATEGORIES = [BuiltInCategory.OST_Walls, BuiltInCategory.OST_Floors, BuiltInCategory.OST_Roofs,
              BuiltInCategory.OST_Columns, BuiltInCategory.OST_StructuralColumns,
              BuiltInCategory.OST_StructuralFraming, BuiltInCategory.OST_StructuralFoundation]


def shared_transform(doc):
    """Internal coordinates to shared coordinates, measured from Revit itself."""
    location = doc.ActiveProjectLocation
    step = 1000.0  # feet
    origin = location.GetProjectPosition(XYZ(0, 0, 0))
    along_x = location.GetProjectPosition(XYZ(step, 0, 0))
    along_y = location.GetProjectPosition(XYZ(0, step, 0))
    return {
        "origin": [origin.EastWest * FOOT, origin.NorthSouth * FOOT, origin.Elevation * FOOT],
        "x_axis": [(along_x.EastWest - origin.EastWest) / step,
                   (along_x.NorthSouth - origin.NorthSouth) / step],
        "y_axis": [(along_y.EastWest - origin.EastWest) / step,
                   (along_y.NorthSouth - origin.NorthSouth) / step],
    }


def internal_bbox(doc):
    """Plan extent of the main building elements, in metres, internal coordinates."""
    xs, ys = [], []
    for category in CATEGORIES:
        for element in FilteredElementCollector(doc).OfCategory(category).WhereElementIsNotElementType():
            box = element.get_BoundingBox(None)
            if box:
                xs.extend([box.Min.X, box.Max.X])
                ys.extend([box.Min.Y, box.Max.Y])
    if not xs:
        return None
    return [min(xs) * FOOT, min(ys) * FOOT, max(xs) * FOOT, max(ys) * FOOT]


def main():
    doc = revit.doc
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open a Revit project model first.", exitscript=True)

    bbox = internal_bbox(doc)
    if bbox is None:
        forms.alert("No walls, floors, roofs or structure found to export.", exitscript=True)

    epsg = forms.ask_for_string(default="27700", title="Export IFC for RustGIS",
                                prompt="EPSG code of the shared coordinates (27700 = British National Grid)")
    if not epsg:
        script.exit()
    epsg = epsg.upper().replace("EPSG:", "").strip()
    if not epsg.isdigit():
        forms.alert("The EPSG code must be a number.", exitscript=True)

    georef = shared_transform(doc)
    east, north = georef["origin"][0], georef["origin"][1]
    if abs(east) < 10000 and abs(north) < 10000:
        if not forms.alert("The shared coordinates look local (origin E %.0f, N %.0f), so the model "
                           "will not land in the right place. Export anyway?" % (east, north),
                           yes=True, no=True):
            script.exit()

    name = os.path.splitext(doc.Title)[0]
    path = forms.save_file(file_ext="ifc", default_name=name)
    if not path:
        script.exit()
    folder, filename = os.path.split(path)

    options = IFCExportOptions()
    options.FileVersion = IFCVersion.IFC4
    options.ExportBaseQuantities = True
    options.AddOption("SitePlacement", "0")  # shared coordinates

    transaction = Transaction(doc, "Export IFC for RustGIS")
    transaction.Start()
    try:
        exported = doc.Export(folder, filename, options)
    finally:
        transaction.RollBack()
    if not exported or not os.path.isfile(path):
        forms.alert("Revit did not write the IFC file.", exitscript=True)

    georef.update({"crs": "EPSG:" + epsg, "internal_bbox": bbox, "model": doc.Title,
                   "revit_version": doc.Application.VersionNumber})
    sidecar = os.path.splitext(path)[0] + ".georef.json"
    with codecs.open(sidecar, "w", "utf-8") as handle:
        handle.write(json.dumps(georef, indent=2))

    forms.alert("Exported:\n%s\n%s\n\nIn RustGIS choose Load IFC and pick the .ifc file."
                % (path, sidecar))


main()
