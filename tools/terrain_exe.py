"""RustGIS-Terrain: the Load Terrain job as its own program, with no time limit.

Double-click it and pick the files, or run:
    RustGIS-Terrain <laz files or folder> [--buildings X.gpkg] [--epsg 32643]
"""
import argparse
import sys
import time

import terrain


def pick():
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    print("Select the LAS/LAZ tiles (Ctrl+A selects all) ...")
    tiles = list(filedialog.askopenfilenames(title="Select the LAS/LAZ tiles",
                                             filetypes=[("Point cloud", "*.laz *.las")]))
    buildings = ""
    if tiles:
        print("Select the buildings GeoPackage from Load IFC (Cancel for terrain only) ...")
        buildings = filedialog.askopenfilename(title="Buildings GeoPackage (Cancel: terrain only)",
                                               filetypes=[("GeoPackage", "*.gpkg")])
    root.destroy()
    return tiles, buildings


def main():
    parser = argparse.ArgumentParser(prog="RustGIS-Terrain")
    parser.add_argument("sources", nargs="*", help="LAS/LAZ files or one folder")
    parser.add_argument("--buildings", default="")
    parser.add_argument("--epsg", default="")
    parser.add_argument("--cell", type=float, default=1.0, help="DEM cell, metres")
    parser.add_argument("--block", type=float, default=10.0, help="3D block, metres")
    parser.add_argument("--out", default=None, help="output .gpkg")
    args = parser.parse_args()

    interactive = not args.sources
    status = 0
    try:
        if interactive:
            args.sources, args.buildings = pick()
        if not args.sources:
            print("Nothing selected.")
        else:
            sources = args.sources[0] if len(args.sources) == 1 else args.sources
            crs = f"EPSG:{args.epsg}" if args.epsg.isdigit() else args.epsg
            started = time.time()
            result = terrain.make_terrain(sources, args.buildings, crs, args.cell, args.block,
                                          args.out, progress=lambda text: print(text, flush=True))
            print(f"\nDone in {(time.time() - started) / 60:.1f} minutes.")
            print(f"Terrain: {result['gpkg']}\nDEM:     {result['dem']}")
            print(terrain.notes(result))
            print("\nIn RustGIS, click Open Terrain and select the terrain .gpkg above.")
    except Exception as exc:
        print(f"\nFailed: {exc}")
        status = 1
    if interactive:
        input("\nPress Enter to close.")
    return status


if __name__ == "__main__":
    sys.exit(main())
