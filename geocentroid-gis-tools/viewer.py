"""A self-contained 3D web page: smooth terrain coloured by elevation, with buildings.

Plain WebGL with no libraries and no downloads, so the file opens offline.
Lighting is worked out here and stored in the vertex colours.
"""
from __future__ import annotations

import base64
import math

import numpy as np

_MAX_VERTICES = 700_000
_RAMP = np.array([[58, 125, 68], [134, 171, 85], [214, 198, 128], [166, 124, 82], [150, 128, 118],
                  [236, 234, 230]], dtype=float)
_SUN = np.array([-0.45, 0.45, 0.77])
_ROOF = (226, 92, 62)
_WALL = (232, 222, 205)


def _terrain_mesh(grid, centre):
    z = grid.z[::-1]  # south first
    step = max(1, math.ceil(math.sqrt(z.size / _MAX_VERTICES)))
    z = z[::step, ::step]
    spacing = step * grid.cell
    rows, cols = z.shape
    x, y = np.meshgrid(grid.xmin + grid.cell / 2 + spacing * np.arange(cols) - centre[0],
                       grid.ymin + grid.cell / 2 + spacing * np.arange(rows) - centre[1])
    known = ~np.isnan(z)
    low, high = float(z[known].min()), float(z[known].max())
    filled = np.where(known, z, low)

    fraction = (filled - low) / max(high - low, 1e-9) * (len(_RAMP) - 1)
    lower = np.minimum(fraction.astype(int), len(_RAMP) - 2)
    part = (fraction - lower)[..., None]
    colour = _RAMP[lower] * (1 - part) + _RAMP[lower + 1] * part
    dz_dy, dz_dx = np.gradient(filled, spacing) if min(rows, cols) > 1 else (filled * 0, filled * 0)
    normal = np.dstack([-dz_dx, -dz_dy, np.ones_like(filled)])
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)
    colour *= np.clip(0.35 + 0.8 * (normal @ _SUN), 0.3, 1.1)[..., None]

    points = np.dstack([x, y, filled - low]).reshape(-1, 3)
    index = np.arange(rows * cols).reshape(rows, cols)
    a, b, c, d = index[:-1, :-1], index[:-1, 1:], index[1:, 1:], index[1:, :-1]
    triangles = np.concatenate([np.stack([a, b, c], -1).reshape(-1, 3),
                                np.stack([a, c, d], -1).reshape(-1, 3)])
    triangles = triangles[known.ravel()[triangles].all(axis=1)]
    return points, np.clip(colour.reshape(-1, 3), 0, 255), triangles, low, high


def _ear_clip(ring):
    """Triangles covering a simple polygon given without its closing point."""
    order = list(range(len(ring)))
    area = sum(ring[i - 1][0] * ring[i][1] - ring[i][0] * ring[i - 1][1] for i in order)
    if area < 0:
        order.reverse()

    def turn(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    triangles, tries = [], 0
    while len(order) > 3 and tries < len(order):
        a, b, c = (order[i % len(order)] for i in (tries - 1, tries, tries + 1))
        pa, pb, pc = ring[a], ring[b], ring[c]
        if turn(pa, pb, pc) > 0 and not any(
                turn(pa, pb, ring[p]) >= 0 and turn(pb, pc, ring[p]) >= 0 and turn(pc, pa, ring[p]) >= 0
                for p in order if p not in (a, b, c)):
            triangles.append((a, b, c))
            order.pop(tries % len(order))
            tries = 0
        else:
            tries += 1
    if len(order) >= 3:
        triangles.extend((order[0], order[i], order[i + 1]) for i in range(1, len(order) - 1))
    return triangles


def _outer_rings(geometry):
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    return [[(p[0], p[1]) for p in polygon[0][:-1]] for polygon in polygons if len(polygon[0]) > 3]


def _building_mesh(features, grid, centre, low):
    groups = {}
    for number, feature in enumerate(features):
        groups.setdefault(feature["properties"].get("building_id", -number - 1), []).append(feature)

    points, colours = [], []

    def triangle(a, b, c, colour):
        points.extend((a, b, c))
        colours.extend((colour,) * 3)

    for parts in groups.values():
        lowest = min(parts, key=lambda f: f["properties"]["base_height"])
        heights = [grid.at(x, y) for ring in _outer_rings(lowest["geometry"]) for x, y in ring]
        heights = [h for h in heights if not math.isnan(h)]
        if not heights:
            continue
        ground = float(np.median(heights)) - low
        for part in parts:
            bottom = ground + part["properties"]["base_height"]
            top = bottom + part["properties"]["height"]
            for ring in _outer_rings(part["geometry"]):
                ring = [(x - centre[0], y - centre[1]) for x, y in ring]
                for a, b, c in _ear_clip(ring):
                    triangle((*ring[a], top), (*ring[b], top), (*ring[c], top), _ROOF)
                clockwise = sum(ring[i - 1][0] * ring[i][1] - ring[i][0] * ring[i - 1][1]
                                for i in range(len(ring))) < 0
                for i, (x1, y1) in enumerate(ring):
                    x0, y0 = ring[i - 1]
                    length = math.hypot(x1 - x0, y1 - y0) or 1.0
                    side = -1 if clockwise else 1
                    facing = side * ((y1 - y0) * _SUN[0] - (x1 - x0) * _SUN[1]) / length
                    shade = tuple(v * (0.68 + 0.32 * facing) for v in _WALL)
                    triangle((x0, y0, bottom), (x1, y1, bottom), (x1, y1, top), shade)
                    triangle((x0, y0, bottom), (x1, y1, top), (x0, y0, top), shade)
    return points, colours


def _pack(values, dtype):
    return base64.b64encode(np.ascontiguousarray(values, dtype=dtype).tobytes()).decode("ascii")


def _cropped(grid):
    """The grid without the empty rows and columns round the ground."""
    known = ~np.isnan(grid.z)
    rows, cols = np.nonzero(known.any(axis=1))[0], np.nonzero(known.any(axis=0))[0]
    z = grid.z[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    return type(grid)(z, grid.xmin + cols[0] * grid.cell,
                      grid.ymin + (grid.z.shape[0] - 1 - rows[-1]) * grid.cell, grid.cell)


def write_viewer(path, grid, buildings=(), title="Terrain"):
    """Write the page. `buildings` are the element features in the DEM's CRS."""
    grid = _cropped(grid)
    rows, cols = grid.z.shape
    centre = (grid.xmin + cols * grid.cell / 2, grid.ymin + rows * grid.cell / 2)
    points, colours, triangles, low, high = _terrain_mesh(grid, centre)
    built, built_colours = _building_mesh(buildings, grid, centre, low)
    title = title.replace("&", "&amp;").replace("<", "&lt;")
    page = (_PAGE.replace("@TITLE@", title)
            .replace("@SUMMARY@", f"Ground {low:.0f} to {high:.0f} m")
            .replace("@SPAN@", f"{max(cols, rows) * grid.cell:.0f}")
            .replace("@MID@", f"{(high - low) / 3:.0f}")
            .replace("@TP@", _pack(points, "<f4")).replace("@TC@", _pack(colours, "u1"))
            .replace("@TI@", _pack(triangles, "<u4"))
            .replace("@BP@", _pack(np.reshape(built, (-1, 3)), "<f4"))
            .replace("@BC@", _pack(np.clip(np.reshape(built_colours, (-1, 3)), 0, 255), "u1")))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(page)


_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>@TITLE@</title><style>
html,body{margin:0;height:100%;overflow:hidden;background:#cfe0ee;font:13px system-ui,sans-serif}
canvas{width:100%;height:100%;display:block;touch-action:none}
#info{position:fixed;left:10px;top:10px;background:#fffd;padding:8px 12px;border-radius:6px;color:#222}
#ramp{height:8px;margin:5px 0;background:linear-gradient(90deg,#3a7d44,#86ab55,#d6c680,#a67c52,#968076,#eceae6)}
</style></head><body>
<canvas id="c"></canvas>
<div id="info"><b>@TITLE@</b><div id="ramp"></div>@SUMMARY@<br>Drag: rotate &middot; Right-drag: move &middot; Wheel: zoom</div>
<script>
const canvas=document.getElementById("c"),gl=canvas.getContext("webgl2",{antialias:true});
if(!gl)document.getElementById("info").textContent="This browser cannot show WebGL 2.";
function bytes(s){const t=atob(s),a=new Uint8Array(t.length);for(let i=0;i<t.length;i++)a[i]=t.charCodeAt(i);return a}
function shader(type,src){const s=gl.createShader(type);gl.shaderSource(s,src);gl.compileShader(s);return s}
const program=gl.createProgram();
gl.attachShader(program,shader(gl.VERTEX_SHADER,"#version 300 es\\nin vec3 p;in vec3 c;uniform mat4 m;out vec3 v;void main(){v=c;gl_Position=m*vec4(p,1.0);}"));
gl.attachShader(program,shader(gl.FRAGMENT_SHADER,"#version 300 es\\nprecision mediump float;in vec3 v;out vec4 o;void main(){o=vec4(v,1.0);}"));
gl.linkProgram(program);gl.useProgram(program);
function mesh(pos,col,index){
 const vao=gl.createVertexArray();gl.bindVertexArray(vao);
 [[pos,"p",gl.FLOAT,false],[col,"c",gl.UNSIGNED_BYTE,true]].forEach(([data,name,type,norm])=>{
  const b=gl.createBuffer(),at=gl.getAttribLocation(program,name);gl.bindBuffer(gl.ARRAY_BUFFER,b);
  gl.bufferData(gl.ARRAY_BUFFER,data,gl.STATIC_DRAW);gl.enableVertexAttribArray(at);gl.vertexAttribPointer(at,3,type,norm,0,0)});
 let count=pos.length/12;
 if(index){gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,index,gl.STATIC_DRAW);count=index.length/4}
 return{vao,count,indexed:!!index}}
const meshes=[mesh(bytes("@TP@"),bytes("@TC@"),bytes("@TI@")),mesh(bytes("@BP@"),bytes("@BC@"))];
const span=@SPAN@;let turn=0.3,tilt=0.85,far=span*1.7,target=[0,0,@MID@],queued=false;
function draw(){queued=false;
 const w=canvas.clientWidth*devicePixelRatio|0,h=canvas.clientHeight*devicePixelRatio|0;
 if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h}
 gl.viewport(0,0,w,h);gl.clearColor(0.81,0.88,0.93,1);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);gl.enable(gl.DEPTH_TEST);
 const cz=Math.cos(turn),sz=Math.sin(turn),ct=Math.cos(tilt),st=Math.sin(tilt);
 const r=[cz,sz,0],u=[-sz*st,cz*st,ct],b=[sz*ct,-cz*ct,st];
 const eye=[0,1,2].map(i=>target[i]+b[i]*far),dot=(a)=>a[0]*eye[0]+a[1]*eye[1]+a[2]*eye[2];
 const f=2.4,near=Math.max(1,far/500),end=far+span*3,A=(end+near)/(near-end),B=2*end*near/(near-end),sx=f*h/w;
 const m=[sx*r[0],f*u[0],A*b[0],-b[0], sx*r[1],f*u[1],A*b[1],-b[1], sx*r[2],f*u[2],A*b[2],-b[2],
          -sx*dot(r),-f*dot(u),-A*dot(b)+B,dot(b)];
 gl.uniformMatrix4fv(gl.getUniformLocation(program,"m"),false,m);
 for(const s of meshes){gl.bindVertexArray(s.vao);s.indexed?gl.drawElements(gl.TRIANGLES,s.count,gl.UNSIGNED_INT,0):gl.drawArrays(gl.TRIANGLES,0,s.count)}}
function redraw(){if(!queued){queued=true;requestAnimationFrame(draw)}}
let last=null;
canvas.addEventListener("contextmenu",e=>e.preventDefault());
canvas.addEventListener("pointerdown",e=>{last=[e.clientX,e.clientY];canvas.setPointerCapture(e.pointerId)});
canvas.addEventListener("pointerup",()=>last=null);
canvas.addEventListener("pointermove",e=>{if(!last)return;const dx=e.clientX-last[0],dy=e.clientY-last[1];last=[e.clientX,e.clientY];
 if(e.buttons&2||e.shiftKey){const k=far/canvas.clientHeight*0.85;
  target[0]+=(-dx*Math.cos(turn)-dy*Math.sin(turn))*k;target[1]+=(-dx*Math.sin(turn)+dy*Math.cos(turn))*k}
 else{turn-=dx*0.006;tilt=Math.min(1.55,Math.max(0.08,tilt+dy*0.006))}redraw()});
canvas.addEventListener("wheel",e=>{e.preventDefault();far=Math.min(span*4,Math.max(20,far*Math.exp(e.deltaY*0.001)));redraw()},{passive:false});
addEventListener("resize",redraw);redraw();
</script></body></html>
"""
