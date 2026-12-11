#!/usr/bin/env python3
"""Generic FreeCAD TechDraw auto-drawing & vector PDF generator (ISO 128 / 129-1 / 2768 / GOST 2.307).

Reads named (or all driving) dimensional constraints directly from Sketcher
objects inside a PartDesign::Body, maps them onto projected TechDraw views
(main view + optional end view + optional hatched section cuts A-A / B-B),
enforces ISO 129-1 non-closed dimension chain checks, computes a collision-free
ISO 5457 layout (automatically selecting scale and keeping clear of borders and
the title block), saves the editable DrawingPage inside the .FCStd file, and
exports a vector PDF.

Works generically for:
- Flat / laser-cut sheet-metal plates (single Top view)
- Stepped turned shafts (auto-detects PartDesign::Revolution, mirrors half-profile
  radii to full Ø diameters, draws shaft centerline, supports --end-view and
  --section longitudinal / transverse cuts with steel hatching)
- Prismatic machined parts (multi-view + section cuts)

Constraint naming conventions (single source of truth in Sketcher):
- Leading `_`               -> solver-only constraint (omitted from drawing)
- Prefix `ref_` or Driven   -> reference dimension formatted as `(value)` (excluded from closed-loop check)
- Prefix `dia_`             -> force full Ø diameter mirroring across revolution axis
- Prefix `6x_` / `4x_`      -> quantity prefix (`6x Ø7`, `4x R4.5`)
- Suffix `__top/__bot/__left/__right/__in` -> optional side placement hint
- Suffix `@End` / `@SecA` / `@SecB` -> place this sketch dimension on the End View or Section A/B!

Usage:
    python3 tools/fc_techdraw.py models/part/Part.FCStd --pdf models/part/Part_drawing.pdf
    python3 tools/fc_techdraw.py models/shaft/Shaft.FCStd --pdf models/shaft/Shaft_drawing.pdf \
        --direction 0,-1,0 --end-view 1,0,0 --section "A:0,-1,0:60,0,0" --section "B:1,0,0:50,0,0"
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# ISO 5457 minimal landscape template geometry (in sheet mm, origin = bottom-left of paper)
TEMPLATES = {
    "A4": {
        "rel_path": "Mod/TechDraw/Templates/ISO/A4_Landscape_ISO5457_minimal.svg",
        "width": 297.0,
        "height": 210.0,
        "margin_l": 23.0,   # left inner frame at 20 mm + 3 mm pad
        "margin_r": 284.0,  # right inner frame at 287 mm - 3 mm pad
        "margin_b": 13.0,   # bottom inner frame at 10 mm + 3 mm pad
        "margin_t": 197.0,  # top inner frame at 200 mm - 3 mm pad
        "tb_x_min": 103.0,
        "tb_y_max": 62.0,   # strictly above "Part Material / General tolerances / Scale" header
        "tier_step": 6.2,
        "first_offset": 6.5,
        "font_size": 2.9,
    },
    "A3": {
        "rel_path": "Mod/TechDraw/Templates/ISO/A3_Landscape_ISO5457_minimal.svg",
        "width": 420.0,
        "height": 297.0,
        "margin_l": 24.0,
        "margin_r": 406.0,
        "margin_b": 14.0,
        "margin_t": 283.0,
        "tb_x_min": 220.0,
        "tb_y_max": 65.0,
        "tier_step": 7.5,
        "first_offset": 8.0,
        "font_size": 3.3,
    },
}

ISO_SCALES = [
    (2.0, "2 : 1"),
    (1.5, "1.5 : 1"),
    (1.0, "1 : 1"),
    (0.5, "1 : 2"),
    (0.4, "1 : 2.5"),
    (0.2, "1 : 5"),
    (0.1, "1 : 10"),
]


# ---------------------------------------------------------------------------
# Subprocess Launcher (when invoked via standard system python3)
# ---------------------------------------------------------------------------
def _running_inside_freecad() -> bool:
    try:
        import FreeCAD  # noqa: F401
        return True
    except ImportError:
        return False


def _parse_vec(spec: str) -> list[float]:
    parts = [float(v.strip()) for v in spec.split(",")]
    if len(parts) != 3:
        raise ValueError(f"Expected 3D vector 'x,y,z', got: {spec!r}")
    return parts


def _parse_section_spec(spec: str) -> dict:
    """Parse section string 'SYMBOL:nx,ny,nz:ox,oy,oz[:view_dir_x,y,z]'."""
    parts = spec.split(":")
    if len(parts) < 3:
        raise ValueError(f"Section spec must be 'SYMBOL:nx,ny,nz:ox,oy,oz', got: {spec!r}")
    symbol = parts[0].strip().upper()
    normal = _parse_vec(parts[1])
    origin = _parse_vec(parts[2])
    return {"symbol": symbol, "normal": normal, "origin": origin}


def run_techdraw(
    fcstd_path: str | Path,
    pdf_path: str | Path | None = None,
    *,
    body: str | None = None,
    sketches: list[str] | None = None,
    direction: tuple[float, float, float] = (0.0, 0.0, 1.0),
    end_view: tuple[float, float, float] | None = None,
    sections: list[dict] | None = None,
    paper: str = "A4",
    scale: float | None = None,
    all_constraints: bool = False,
    strict_iso: bool = False,
    notes: list[str] | None = None,
    title: str | None = None,
    material: str | None = None,
    drawing_number: str | None = None,
    doc_type: str | None = None,
    owner: str | None = None,
    save_fcstd: bool = True,
    timeout_sec: int = 35,
) -> dict:
    """Invoke this module inside FreeCAD GUI offscreen mode to generate TechDraw + PDF."""
    cfg = {
        "fcstd_path": str(Path(fcstd_path).resolve()),
        "pdf_path": str(Path(pdf_path).resolve()) if pdf_path else None,
        "body": body,
        "sketches": sketches or [],
        "direction": list(direction),
        "end_view": list(end_view) if end_view is not None else None,
        "sections": sections or [],
        "paper": paper.upper(),
        "scale": scale,
        "all_constraints": all_constraints,
        "strict_iso": strict_iso,
        "notes": notes,
        "title": title,
        "material": material,
        "drawing_number": drawing_number,
        "doc_type": doc_type,
        "owner": owner,
        "save_fcstd": save_fcstd,
    }
    with tempfile.NamedTemporaryFile(prefix="fc_techdraw_", suffix=".json", delete=False) as tf:
        result_file = tf.name
    cfg["result_file"] = result_file

    env = os.environ.copy()
    env["FREECAD_QT_QPA_PLATFORM"] = "offscreen"
    env["FC_TECHDRAW_CONFIG"] = json.dumps(cfg)

    freecad_bin = str(REPO_ROOT / ".local" / "bin" / "freecad")
    script_path = str(Path(__file__).resolve())
    try:
        res = subprocess.run(
            [freecad_bin, script_path],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        fc_dir = Path(cfg["fcstd_path"]).parent
        for bak in fc_dir.glob("*.FCBak"):
            try:
                bak.unlink()
            except OSError:
                pass

        result_path = Path(result_file)
        if result_path.exists() and result_path.stat().st_size > 0:
            data = json.loads(result_path.read_text())
            if data.get("error"):
                raise RuntimeError(f"fc_techdraw internal error:\n{data['error']}")
            return data
        raise RuntimeError(
            f"fc_techdraw failed (rc={res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    finally:
        try:
            Path(result_file).unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# FreeCAD Internal Engine (runs when loaded inside FreeCAD GUI offscreen)
# ---------------------------------------------------------------------------
@dataclass
class ExtractedDim:
    name: str
    dim_type: str        # DistanceX, DistanceY, Distance, Radius, Diameter
    value: float
    p1: tuple[float, float]                 # View-unscaled 2D point 1 (or circle center)
    p2: tuple[float, float] | None = None   # View-unscaled 2D point 2 (None for Radius/Diameter)
    radius: float | None = None             # For Radius/Diameter
    is_closed_circle: bool = False          # True for full Circle, False for Arc
    count_prefix: str = ""                  # e.g. "6x " parsed from "6x_HoleDia"
    is_reference: bool = False              # True -> ISO/GOST parentheses "(value)" & skipped in loop check
    is_diameter_mirrored: bool = False      # True -> revolved shaft full Ø across centerline
    side_hint: str | None = None            # top/bottom/left/right/inside
    target_view: str = "Main"               # "Main", "End", "SecA", "SecB", ...
    sketch_name: str = ""
    tier: int = 0


def _parse_constraint_name(raw_name: str, driving: bool) -> tuple[str, bool, bool, str | None, str, str]:
    """Parse optional prefixes/suffixes from a Sketcher constraint name.

    Returns: (count_prefix, is_reference, force_dia, side_hint, target_view, clean_name)
    """
    name = raw_name.strip()
    target_view = "Main"
    # Optional target view suffix via '__vEnd', '__vSecA', '__vSecB' (Sketcher names only allow [A-Za-z0-9_])
    m_v = re.search(r"__v(Main|End|Sec[A-Z])$", name)
    if m_v:
        target_view = m_v.group(1)
        name = name[: m_v.start()]

    side_hint = None
    for suffix, side in (
        ("__top", "top"),
        ("__bottom", "bottom"),
        ("__bot", "bottom"),
        ("__left", "left"),
        ("__right", "right"),
        ("__in", "inside"),
        ("__inside", "inside"),
    ):
        if name.lower().endswith(suffix):
            side_hint = side
            name = name[: -len(suffix)]
            break

    is_reference = not driving
    if name.lower().startswith("ref_"):
        is_reference = True
        name = name[4:]

    force_dia = False
    if name.lower().startswith("dia_"):
        force_dia = True
        name = name[4:]

    count_prefix = ""
    m = re.match(r"^(\d+)[xX][_\s]+(.+)$", name)
    if m:
        count_prefix = f"{m.group(1)}x "
        name = m.group(2)

    return count_prefix, is_reference, force_dia, side_hint, target_view, name


def _format_spec(dim_type: str, value: float, count_prefix: str, is_reference: bool, is_dia_mirror: bool) -> str:
    """ISO 129-1 / GOST 2.307 number formatting: suppress '.0', add Ø/R, wrap reference dims in ( )."""
    prec = "%.0f" if abs(value - round(value)) < 1e-3 else "%.1f"
    if dim_type == "Diameter" or is_dia_mirror:
        core = f"{count_prefix}Ø{prec}"
    elif dim_type == "Radius":
        core = f"{count_prefix}R{prec}"
    else:
        core = f"{count_prefix}{prec}"
    return f"({core})" if is_reference else core


def _basis_from_direction(direction: tuple[float, float, float]):
    """Build orthonormal (u_axis, v_axis, n_axis) matching TechDraw's orthographic projection."""
    import FreeCAD as App

    n = App.Vector(*direction)
    n.normalize()
    if abs(n.x) < 1e-6 and abs(n.y) < 1e-6:
        u = App.Vector(1.0, 0.0, 0.0) if n.z >= 0 else App.Vector(-1.0, 0.0, 0.0)
        v = App.Vector(0.0, 1.0, 0.0)
    else:
        up = App.Vector(0.0, 0.0, 1.0)
        u = up.cross(n)
        if u.Length < 1e-6:
            u = App.Vector(1.0, 0.0, 0.0)
        u.normalize()
        v = n.cross(u)
        v.normalize()
    return u, v, n


def _project_pt(vec3, center3, u_axis, v_axis) -> tuple[float, float]:
    d = vec3 - center3
    return (d.dot(u_axis), d.dot(v_axis))


def _detect_revolution_info(body) -> dict | None:
    """Detect if body is a revolved shaft and return its revolution/groove sketch names, axis origin & unit vector."""
    import FreeCAD as App

    rev_sketches: set[str] = set()
    first_rev = None
    for feat in body.Group:
        if feat.TypeId in ("PartDesign::Revolution", "PartDesign::Groove"):
            profile = feat.Profile[0] if isinstance(feat.Profile, (list, tuple)) else feat.Profile
            if profile:
                rev_sketches.add(profile.Name)
            if first_rev is None and feat.TypeId == "PartDesign::Revolution":
                ax_dir = App.Vector(1.0, 0.0, 0.0)
                ax_orig = App.Vector(0.0, 0.0, 0.0)
                if hasattr(feat, "Axis") and feat.Axis.Length > 1e-6:
                    ax_dir = App.Vector(feat.Axis.x, feat.Axis.y, feat.Axis.z)
                    ax_dir.normalize()
                if hasattr(feat, "Base"):
                    ax_orig = App.Vector(feat.Base.x, feat.Base.y, feat.Base.z)
                first_rev = {
                    "feature": feat.Name,
                    "sketch": profile.Name if profile else None,
                    "sketches": rev_sketches,
                    "axis_origin": ax_orig,
                    "axis_dir": ax_dir,
                }
    return first_rev


def _check_closed_chains(dims: list[ExtractedDim]) -> list[str]:
    """ISO 129-1 / GOST 2.307 closed dimension chain detector.

    Builds an undirected coordinate graph for non-reference DistanceX and DistanceY
    dimensions per view; any cycle indicates an over-dimensioned closed loop.
    """
    warnings: list[str] = []
    for axis_name, dtype in (("X", "DistanceX"), ("Y", "DistanceY")):
        by_view: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
        for d in dims:
            if d.dim_type != dtype or d.is_reference or d.is_diameter_mirrored or d.p2 is None:
                continue
            c1 = round(d.p1[0] if axis_name == "X" else d.p1[1], 1)
            c2 = round(d.p2[0] if axis_name == "X" else d.p2[1], 1)
            if abs(c1 - c2) < 0.2:
                continue
            by_view[d.target_view].append((min(c1, c2), max(c1, c2), d.name))

        for vname, segs in by_view.items():
            # Union-Find cycle detection
            parent: dict[float, float] = {}

            def find(x: float) -> float:
                while parent.get(x, x) != x:
                    parent[x] = parent.get(parent[x], parent[x])
                    x = parent[x]
                return x

            for a, b, dname in segs:
                ra, rb = find(a), find(b)
                if ra == rb:
                    warnings.append(
                        f"Closed {axis_name}-dimension chain in view '{vname}' involving '{dname}' "
                        f"({a:g}..{b:g}): mark one link with 'ref_' or omit to obey ISO 129-1 / GOST 2.307."
                    )
                else:
                    parent[ra] = rb
    return warnings


def _extract_sketch_dimensions_for_view(
    sketches,
    target_view_name: str,
    center3,
    u_axis,
    v_axis,
    n_axis,
    rev_info: dict | None,
    include_unnamed: bool = False,
) -> list[ExtractedDim]:
    """Extract Sketcher dimensional constraints targeting `target_view_name` and project to 2D."""
    import FreeCAD as App

    supported = {"DistanceX", "DistanceY", "Distance", "Radius", "Diameter"}
    extracted: list[ExtractedDim] = []
    seen_keys: set[tuple] = set()

    # Check if revolution axis projects horizontally onto u_axis in this view
    rev_axis_is_u = False
    rev_v_coord = 0.0
    if rev_info is not None:
        ad = rev_info["axis_dir"]
        if abs(ad.dot(u_axis)) > 0.99 and abs(ad.dot(n_axis)) < 0.05:
            rev_axis_is_u = True
            rev_v_coord = _project_pt(rev_info["axis_origin"], center3, u_axis, v_axis)[1]

    for sk in sketches:
        pl = sk.getGlobalPlacement()
        sk_normal = pl.Rotation.multVec(App.Vector(0.0, 0.0, 1.0))
        sk_parallel_to_view = abs(sk_normal.dot(n_axis)) > 0.95
        is_rev_sketch = rev_info is not None and sk.Name in rev_info.get("sketches", set())

        def sk_pt3(geo_idx: int, pos_id: int):
            if geo_idx == -1:
                return pl.multVec(App.Vector(0.0, 0.0, 0.0))
            if geo_idx < 0 or geo_idx >= len(sk.Geometry):
                return None
            return pl.multVec(sk.getPoint(geo_idx, pos_id))

        for idx, c in enumerate(sk.Constraints):
            if c.Type not in supported:
                continue
            if not include_unnamed and not c.Name:
                continue
            if not c.Driving and not c.Name:
                continue
            if c.Name.startswith("_"):
                continue

            count_prefix, is_ref, force_dia, side_hint, tview, clean_name = _parse_constraint_name(
                c.Name or f"{c.Type}_{idx}", c.Driving
            )
            if tview != target_view_name:
                continue

            val = float(c.Value)

            if c.Type in ("Radius", "Diameter"):
                if not sk_parallel_to_view:
                    continue
                g_idx = c.First
                if g_idx < 0 or g_idx >= len(sk.Geometry):
                    continue
                geom = sk.Geometry[g_idx]
                if not hasattr(geom, "Radius"):
                    continue
                loc = geom.Location if hasattr(geom, "Location") else geom.Center
                cpt = _project_pt(pl.multVec(loc), center3, u_axis, v_axis)
                rad = float(geom.Radius)
                is_closed = type(geom).__name__ == "Circle"
                key = (c.Type, round(cpt[0], 2), round(cpt[1], 2), round(rad, 2))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                extracted.append(
                    ExtractedDim(
                        name=clean_name,
                        dim_type=c.Type,
                        value=val,
                        p1=cpt,
                        radius=rad,
                        is_closed_circle=is_closed,
                        count_prefix=count_prefix,
                        is_reference=is_ref,
                        side_hint=side_hint,
                        target_view=target_view_name,
                        sketch_name=sk.Name,
                    )
                )
            else:
                if c.Second == -2000:
                    if c.FirstPos == 0:
                        w1 = sk_pt3(c.First, 1)
                        w2 = sk_pt3(c.First, 2)
                    else:
                        w1 = sk_pt3(-1, 1)
                        w2 = sk_pt3(c.First, c.FirstPos)
                else:
                    w1 = sk_pt3(c.First, c.FirstPos if c.FirstPos > 0 else 1)
                    w2 = sk_pt3(c.Second, c.SecondPos if c.SecondPos > 0 else 1)

                if w1 is None or w2 is None:
                    continue
                p1 = _project_pt(w1, center3, u_axis, v_axis)
                p2 = _project_pt(w2, center3, u_axis, v_axis)
                du = abs(p2[0] - p1[0])
                dv = abs(p2[1] - p1[1])

                # Axisymmetric Revolution/Groove radial constraints work in ANY longitudinal view/section
                # containing the revolution axis (even when the sketch is on XY and the section cuts XZ!)
                is_dia_mirror = False
                if rev_axis_is_u and (is_rev_sketch or force_dia) and c.Type == "DistanceY":
                    # Compute true 3D radial distance from the revolution axis for w1 and w2
                    ax_o = rev_info["axis_origin"]
                    ax_d = rev_info["axis_dir"]
                    r1_vec = (w1 - ax_o) - ax_d * (w1 - ax_o).dot(ax_d)
                    r2_vec = (w2 - ax_o) - ax_d * (w2 - ax_o).dot(ax_d)
                    r1, r2 = r1_vec.Length, r2_vec.Length
                    if (r1 < 0.05) ^ (r2 < 0.05) or force_dia:
                        r_val = max(r1, r2)
                        u_pos = p2[0] if r1 < 0.05 else p1[0]
                        if r_val > 1e-3:
                            p1 = (u_pos, rev_v_coord - r_val)
                            p2 = (u_pos, rev_v_coord + r_val)
                            proj_type = "DistanceY"
                            is_dia_mirror = True
                            du, dv = 0.0, 2.0 * r_val

                if not is_dia_mirror:
                    if c.Type in ("DistanceX", "DistanceY"):
                        if du > 1e-3 and dv < 1e-3:
                            proj_type = "DistanceX"
                        elif dv > 1e-3 and du < 1e-3:
                            proj_type = "DistanceY"
                        elif du < 1e-3 and dv < 1e-3:
                            continue
                        else:
                            proj_type = c.Type
                    else:
                        proj_type = "Distance"
                        if math.hypot(du, dv) < 1e-3:
                            continue

                meas = abs(p2[0] - p1[0]) if proj_type == "DistanceX" else (
                    abs(p2[1] - p1[1]) if proj_type == "DistanceY" else math.hypot(p2[0] - p1[0], p2[1] - p1[1])
                )
                if meas < 1e-3:
                    continue

                a, b = (p1, p2) if (round(p1[0], 2), round(p1[1], 2)) <= (round(p2[0], 2), round(p2[1], 2)) else (p2, p1)
                if proj_type == "DistanceX":
                    key = ("X", round(a[0], 2), round(b[0], 2), round(meas, 2))
                elif proj_type == "DistanceY":
                    key = ("Y", round(a[0], 2) if is_dia_mirror else 0.0, round(a[1], 2), round(b[1], 2), round(meas, 2))
                else:
                    key = ("D", round(a[0], 2), round(a[1], 2), round(b[0], 2), round(b[1], 2))
                if key in seen_keys:
                    continue
                seen_keys.add(key)

                extracted.append(
                    ExtractedDim(
                        name=clean_name,
                        dim_type=proj_type,
                        value=meas,
                        p1=p1,
                        p2=p2,
                        count_prefix=count_prefix,
                        is_reference=is_ref,
                        is_diameter_mirrored=is_dia_mirror,
                        side_hint=side_hint,
                        target_view=target_view_name,
                        sketch_name=sk.Name,
                    )
                )

    return extracted


def _find_or_make_vertex(view, x: float, y: float, tol: float = 0.45) -> str:
    import FreeCAD as App

    best_name, best_err = None, 1e9
    for idx in range(5000):
        try:
            v = view.getVertexByIndex(idx)
        except ValueError:
            break
        err = math.hypot(v.Point.x - x, v.Point.y - y)
        if err < best_err:
            best_err = err
            best_name = f"Vertex{idx}"
    if best_name is not None and best_err <= tol:
        return best_name

    view.makeCosmeticVertex(App.Vector(x, y, 0.0))
    view.recompute()
    best_name, best_err = None, 1e9
    for idx in range(5000):
        try:
            v = view.getVertexByIndex(idx)
        except ValueError:
            break
        err = math.hypot(v.Point.x - x, v.Point.y - y)
        if err < best_err:
            best_err = err
            best_name = f"Vertex{idx}"
    if best_name is None or best_err > 1.5:
        raise RuntimeError(f"Could not bind TechDraw vertex at ({x:.2f}, {y:.2f})")
    return best_name


def _find_circle_edge(view, cx: float, cy: float, radius: float, is_closed: bool, tol: float = 0.6) -> str | None:
    best_name, best_err = None, 1e9
    for idx in range(len(view.getVisibleEdges())):
        e = view.getEdgeByIndex(idx)
        if type(e.Curve).__name__ != "Circle":
            continue
        if is_closed and not e.isClosed():
            continue
        loc = e.Curve.Location
        err = math.hypot(loc.x - cx, loc.y - cy) + abs(e.Curve.Radius - radius)
        if err < best_err:
            best_err = err
            best_name = f"Edge{idx}"
    return best_name if (best_name is not None and best_err <= tol) else None


def _find_matching_line_edge(view, p1: tuple[float, float], p2: tuple[float, float], tol: float = 0.45) -> str | None:
    best_name, best_err = None, 1e9
    for idx in range(len(view.getVisibleEdges())):
        e = view.getEdgeByIndex(idx)
        if type(e.Curve).__name__ != "Line":
            continue
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        err = min(
            math.hypot(a.x - p1[0], a.y - p1[1]) + math.hypot(b.x - p2[0], b.y - p2[1]),
            math.hypot(a.x - p2[0], a.y - p2[1]) + math.hypot(b.x - p1[0], b.y - p1[1]),
        )
        if err < best_err:
            best_err = err
            best_name = f"Edge{idx}"
    return best_name if (best_name is not None and best_err <= tol) else None


def _find_parallel_edge_at_coord(view, axis: str, coord: float, ref_other: float, tol: float = 0.4) -> str | None:
    best_name, best_dist = None, 1e9
    for idx in range(len(view.getVisibleEdges())):
        e = view.getEdgeByIndex(idx)
        if type(e.Curve).__name__ != "Line":
            continue
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        if axis == "x":
            if abs(a.x - b.x) < 0.05 and abs(a.x - coord) <= tol:
                d = abs(0.5 * (a.y + b.y) - ref_other)
                if d < best_dist:
                    best_dist = d
                    best_name = f"Edge{idx}"
        else:
            if abs(a.y - b.y) < 0.05 and abs(a.y - coord) <= tol:
                d = abs(0.5 * (a.x + b.x) - ref_other)
                if d < best_dist:
                    best_dist = d
                    best_name = f"Edge{idx}"
    return best_name


def _pack_tiers(items: list[tuple[ExtractedDim, float, float]], min_gap_unscaled: float) -> int:
    """Greedy interval packing: chained touching dimensions share a tier; wider spans stack outward."""
    items.sort(key=lambda t: (t[2] - t[1], t[1]))
    tiers: list[list[tuple[float, float]]] = []
    for dim, lo, hi in items:
        placed = False
        for t_idx, intervals in enumerate(tiers):
            ok = True
            for a, b in intervals:
                if abs(hi - a) < 0.5 or abs(lo - b) < 0.5:
                    continue
                if not (hi + min_gap_unscaled <= a or lo >= b + min_gap_unscaled):
                    ok = False
                    break
            if ok:
                intervals.append((lo, hi))
                dim.tier = t_idx
                placed = True
                break
        if not placed:
            dim.tier = len(tiers)
            tiers.append([(lo, hi)])
    return len(tiers)


def _add_auto_centerlines(view, rev_axis_is_u: bool = False, part_u_min: float = 0.0, part_u_max: float = 0.0, rev_v: float = 0.0) -> None:
    """Add clean red dash-dot centerlines for shaft revolution axis, aligned circular holes, and slots."""
    import FreeCAD as App

    if rev_axis_is_u and (part_u_max - part_u_min) > 1.0:
        ext = max(5.0, 0.06 * (part_u_max - part_u_min))
        view.makeCosmeticLine(
            App.Vector(part_u_min - ext, rev_v, 0.0),
            App.Vector(part_u_max + ext, rev_v, 0.0),
            4, 0.16, (0.82, 0.16, 0.16, 1.0),
        )

    circles = []
    arcs_by_x: dict[float, list[tuple[float, float]]] = {}
    for idx in range(len(view.getVisibleEdges())):
        e = view.getEdgeByIndex(idx)
        if type(e.Curve).__name__ != "Circle":
            continue
        loc = e.Curve.Location
        r = e.Curve.Radius
        if e.isClosed():
            circles.append((loc.x, loc.y, r))
        elif r < 10.0:
            arcs_by_x.setdefault(round(loc.x, 1), []).append((loc.x, loc.y))

    by_x: dict[float, list[tuple[float, float, float]]] = {}
    for x, y, r in circles:
        by_x.setdefault(round(x, 1), []).append((x, y, r))
    for grp in by_x.values():
        if len(grp) >= 2:
            x = grp[0][0]
            y_min = min(p[1] - p[2] for p in grp) - 4.0
            y_max = max(p[1] + p[2] for p in grp) + 4.0
            view.makeCosmeticLine(App.Vector(x, y_min, 0.0), App.Vector(x, y_max, 0.0), 4, 0.16, (0.82, 0.16, 0.16, 1.0))

    # Crosshairs on concentric circles in an End View (all sharing (0,0))
    if len(circles) >= 1 and not rev_axis_is_u:
        max_r = max(c[2] for c in circles)
        centered = [c for c in circles if abs(c[0]) < 0.2 and abs(c[1]) < 0.2]
        if centered:
            ext = max_r + 4.0
            view.makeCosmeticLine(App.Vector(-ext, 0.0, 0.0), App.Vector(ext, 0.0, 0.0), 4, 0.16, (0.82, 0.16, 0.16, 1.0))
            view.makeCosmeticLine(App.Vector(0.0, -ext, 0.0), App.Vector(0.0, ext, 0.0), 4, 0.16, (0.82, 0.16, 0.16, 1.0))

    slot_cols = []
    for grp in arcs_by_x.values():
        if len(grp) >= 4:
            x = grp[0][0]
            ys = sorted(p[1] for p in grp)
            view.makeCosmeticLine(App.Vector(x, ys[0] - 8.0, 0.0), App.Vector(x, ys[-1] + 8.0, 0.0), 4, 0.16, (0.82, 0.16, 0.16, 1.0))
            mids = [0.5 * (ys[i] + ys[i + 1]) for i in range(0, len(ys) - 1, 2)]
            slot_cols.append((x, mids))

    if len(slot_cols) >= 2:
        xs = sorted(c[0] for c in slot_cols)
        for mid_y in slot_cols[0][1]:
            view.makeCosmeticLine(App.Vector(xs[0] - 8.0, mid_y, 0.0), App.Vector(xs[-1] + 8.0, mid_y, 0.0), 4, 0.16, (0.82, 0.16, 0.16, 1.0))


def _read_spreadsheet_meta(doc) -> dict[str, str]:
    meta: dict[str, str] = {}
    sp = doc.getObject("Params")
    if sp is None or sp.TypeId != "Spreadsheet::Sheet":
        return meta
    for alias in ("Thickness", "Material", "Title", "DrawingNumber"):
        try:
            val = sp.get(alias)
            if val is not None:
                meta[alias] = str(val)
        except Exception:
            pass
    return meta


def _projected_bbox(body, u_axis, v_axis):
    import FreeCAD as App

    bb = body.Shape.BoundBox
    c3 = bb.Center
    corners = [
        App.Vector(x, y, z)
        for x in (bb.XMin, bb.XMax)
        for y in (bb.YMin, bb.YMax)
        for z in (bb.ZMin, bb.ZMax)
    ]
    us = [_project_pt(c, c3, u_axis, v_axis)[0] for c in corners]
    vs = [_project_pt(c, c3, u_axis, v_axis)[1] for c in corners]
    return c3, min(us), max(us), min(vs), max(vs)


def _wait_for_hlr(view, Gui) -> None:
    for _ in range(120):
        Gui.updateGui()
        if len(view.getVisibleEdges()) > 0:
            return
        time.sleep(0.05)
    raise RuntimeError(f"TechDraw HLR projection timed out for view '{view.Name}'.")


def _classify_and_pack(dims: list[ExtractedDim], part_u_min: float, part_u_max: float, part_v_min: float, part_v_max: float, min_gap_unscaled: float):
    part_w = max(1.0, part_u_max - part_u_min)
    part_h = max(1.0, part_v_max - part_v_min)
    top_items, bot_items, left_items, right_items, inside_items, radial_items = [], [], [], [], [], []

    for d in dims:
        if d.dim_type in ("Radius", "Diameter"):
            radial_items.append(d)
        elif d.dim_type == "DistanceX":
            assert d.p2 is not None
            lo, hi = min(d.p1[0], d.p2[0]), max(d.p1[0], d.p2[0])
            avg_y = 0.5 * (d.p1[1] + d.p2[1])
            side = d.side_hint or ("top" if avg_y >= 0.0 else "bottom")
            (bot_items if side == "bottom" else top_items).append((d, lo, hi))
        elif d.dim_type == "DistanceY":
            assert d.p2 is not None
            lo, hi = min(d.p1[1], d.p2[1]), max(d.p1[1], d.p2[1])
            avg_x = 0.5 * (d.p1[0] + d.p2[0])
            if d.side_hint == "inside":
                inside_items.append(d)
            elif d.side_hint == "left":
                left_items.append((d, lo, hi))
            elif d.side_hint == "right":
                right_items.append((d, lo, hi))
            elif d.is_diameter_mirrored:
                # Place shaft Ø diameters cleanly left/right if near ends, or inside at step midpoint
                if avg_x <= part_u_min + 0.25 * part_w:
                    left_items.append((d, lo, hi))
                elif avg_x >= part_u_max - 0.25 * part_w:
                    right_items.append((d, lo, hi))
                else:
                    inside_items.append(d)
            else:
                if avg_x < part_u_min + 0.25 * part_w or ((hi - lo) >= 0.65 * part_h and avg_x < 0.0):
                    left_items.append((d, lo, hi))
                elif avg_x > part_u_max - 0.25 * part_w:
                    right_items.append((d, lo, hi))
                else:
                    inside_items.append(d)
        else:
            inside_items.append(d)

    n_top = _pack_tiers(top_items, min_gap_unscaled)
    n_bot = _pack_tiers(bot_items, min_gap_unscaled)
    n_left = _pack_tiers(left_items, min_gap_unscaled)
    n_right = _pack_tiers(right_items, min_gap_unscaled)
    return {
        "top": top_items, "bot": bot_items, "left": left_items, "right": right_items,
        "inside": inside_items, "radial": radial_items,
        "n_top": n_top, "n_bot": n_bot, "n_left": n_left, "n_right": n_right,
    }


def _place_dimensions_on_view(
    doc,
    page,
    view,
    packed: dict,
    part_u_min: float,
    part_u_max: float,
    part_v_min: float,
    part_v_max: float,
    scale: float,
    tinfo: dict,
    view_x: float,
    view_y: float,
    prefix: str = "",
) -> int:
    font_sz = tinfo["font_size"]
    first_off = tinfo["first_offset"]
    tier_step = tinfo["tier_step"]
    usable_x_min, usable_x_max = tinfo["margin_l"], tinfo["margin_r"]
    usable_y_min, usable_y_max = tinfo["tb_y_max"] + 1.5, tinfo["margin_t"]
    placed_radial_boxes: list[tuple[float, float]] = []
    count = 0

    def bind_and_create(d: ExtractedDim, lx_paper_rel: float, ly_paper_rel: float, fsz: float = font_sz) -> None:
        nonlocal count
        refs: list[str] = []
        if d.dim_type in ("Radius", "Diameter"):
            edge = _find_circle_edge(view, d.p1[0], d.p1[1], d.radius or 0.0, d.is_closed_circle)
            if edge is None:
                return
            refs = [edge]
        else:
            assert d.p2 is not None
            exact_line = _find_matching_line_edge(view, d.p1, d.p2)
            if exact_line is not None and not d.is_diameter_mirrored:
                refs = [exact_line]
            else:
                r1 = _find_or_make_vertex(view, d.p1[0], d.p1[1])
                r2 = _find_or_make_vertex(view, d.p2[0], d.p2[1])
                if d.dim_type == "DistanceX":
                    e1 = _find_parallel_edge_at_coord(view, "x", d.p1[0], d.p1[1])
                    e2 = _find_parallel_edge_at_coord(view, "x", d.p2[0], d.p2[1])
                    r1 = e1 or r1
                    r2 = e2 or r2
                elif d.dim_type == "DistanceY":
                    e1 = _find_parallel_edge_at_coord(view, "y", d.p1[1], d.p1[0])
                    e2 = _find_parallel_edge_at_coord(view, "y", d.p2[1], d.p2[0])
                    r1 = e1 or r1
                    r2 = e2 or r2
                if r1 == r2:
                    return
                refs = [r1, r2]

        safe_id = re.sub(r"[^A-Za-z0-9_]", "_", f"{prefix}{d.name}")
        dim_obj = doc.addObject("TechDraw::DrawViewDimension", f"Dim_{safe_id}")
        dim_obj.Type = d.dim_type
        dim_obj.References2D = [(view, r) for r in refs]
        dim_obj.FormatSpec = _format_spec(d.dim_type, d.value, d.count_prefix, d.is_reference, d.is_diameter_mirrored)
        page.addView(dim_obj)
        dim_obj.X = lx_paper_rel
        dim_obj.Y = ly_paper_rel
        if getattr(dim_obj, "ViewObject", None) is not None:
            dim_obj.ViewObject.Fontsize = fsz
        count += 1

    for d, lo, hi in packed["top"]:
        bind_and_create(d, 0.5 * (lo + hi) * scale, part_v_max * scale + first_off + d.tier * tier_step)

    for d, lo, hi in packed["bot"]:
        bind_and_create(d, 0.5 * (lo + hi) * scale, part_v_min * scale - (first_off + d.tier * tier_step))

    for d, lo, hi in packed["left"]:
        bind_and_create(d, part_u_min * scale - (first_off + d.tier * tier_step), 0.5 * (lo + hi) * scale)

    for d, lo, hi in packed["right"]:
        bind_and_create(d, part_u_max * scale + first_off + d.tier * tier_step, 0.5 * (lo + hi) * scale)

    for d in packed["inside"]:
        assert d.p2 is not None
        x_anchor = max(d.p1[0], d.p2[0]) if abs(d.p1[0] - d.p2[0]) > 2.0 else d.p1[0]
        my = 0.5 * (d.p1[1] + d.p2[1])
        off_x = 0.0 if d.is_diameter_mirrored else 16.0
        if d.dim_type == "DistanceY" and not d.is_diameter_mirrored:
            if d.value <= 15.0:
                off_x = 14.0 if my >= 0.0 else -18.0
            elif d.value >= 60.0:
                off_x = 20.0
        lx = (x_anchor + off_x) * scale
        ly = my * scale
        if d.is_diameter_mirrored:
            # Place mid-shaft / internal bore Ø label cleanly centered vertically on the shaft step (avoids top axial dims!)
            ly = my * scale
            if d.value < 0.55 * (part_v_max - part_v_min):
                lx = (x_anchor - 5.0) * scale
        bind_and_create(d, lx, ly, fsz=font_sz - 0.3 if d.value <= 15.0 else font_sz)

    for d in packed["radial"]:
        cx_s = d.p1[0] * scale
        cy_s = d.p1[1] * scale
        dir_x = 1.0 if cx_s >= 0.0 else -1.0
        if d.p1[0] > part_u_max - 30.0:
            lx = part_u_max * scale + 15.0
            ly = cy_s + (6.0 if d.dim_type == "Radius" else 2.0)
        elif d.p1[0] < part_u_min + 30.0:
            lx = part_u_min * scale - 15.0
            ly = cy_s + 6.0
        else:
            lx = cx_s + dir_x * 15.0
            ly = cy_s - 10.0 if (d.dim_type == "Radius" and cy_s > 10.0 and cx_s >= 0.0) else cy_s - 5.0
            if cx_s < 0.0 and cy_s > 0.0:
                lx = cx_s - 18.0
                ly = cy_s - 7.0

        for px, py in placed_radial_boxes:
            if abs(lx - px) < 16.0 and abs(ly - py) < 6.5:
                ly += 8.0
        lx = max(usable_x_min + 10.0 - view_x, min(usable_x_max - 10.0 - view_x, lx))
        ly = max(usable_y_min + 4.0 - view_y, min(usable_y_max - 4.0 - view_y, ly))
        placed_radial_boxes.append((lx, ly))
        bind_and_create(d, lx, ly)

    return count


def _execute_inside_freecad(cfg: dict) -> dict:
    import FreeCAD as App
    import FreeCADGui as Gui
    import TechDraw  # noqa: F401
    import TechDrawGui

    fcstd_path = cfg["fcstd_path"]
    pdf_path = cfg["pdf_path"]
    paper = cfg["paper"]
    if paper not in TEMPLATES:
        raise ValueError(f"Unsupported paper '{paper}', expected one of {list(TEMPLATES)}")
    tinfo = TEMPLATES[paper]

    doc = App.openDocument(fcstd_path)

    body = doc.getObject(cfg["body"]) if cfg["body"] else None
    if body is None:
        bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
        if not bodies:
            raise RuntimeError("No PartDesign::Body found in document; pass --body explicitly.")
        body = bodies[0]

    if cfg["sketches"]:
        sketches = [doc.getObject(s) for s in cfg["sketches"] if doc.getObject(s) is not None]
    else:
        sketches = [o for o in body.Group if o.TypeId == "Sketcher::SketchObject"]
    if not sketches:
        raise RuntimeError(f"No Sketcher::SketchObject found inside body '{body.Name}'.")

    # Clean previous TechDraw objects cleanly (children before pages)
    td_names = [o.Name for o in doc.Objects if o.TypeId.startswith("TechDraw::")]
    for name in reversed(td_names):
        if doc.getObject(name) is not None:
            doc.removeObject(name)
    doc.recompute()

    rev_info = _detect_revolution_info(body)
    main_dir = tuple(cfg["direction"])
    u_m, v_m, n_m = _basis_from_direction(main_dir)
    c3, u_min, u_max, v_min, v_max = _projected_bbox(body, u_m, v_m)
    part_w, part_h = u_max - u_min, v_max - v_min

    # Extract Main view dimensions
    main_dims = _extract_sketch_dimensions_for_view(
        sketches, "Main", c3, u_m, v_m, n_m, rev_info, include_unnamed=cfg["all_constraints"]
    )
    if not main_dims:
        main_dims = _extract_sketch_dimensions_for_view(
            sketches, "Main", c3, u_m, v_m, n_m, rev_info, include_unnamed=True
        )

    # Extract optional End View & Section View dimensions
    end_dir = tuple(cfg["end_view"]) if cfg.get("end_view") else None
    end_dims: list[ExtractedDim] = []
    end_bbox = None
    if end_dir is not None:
        u_e, v_e, n_e = _basis_from_direction(end_dir)
        end_bbox = _projected_bbox(body, u_e, v_e)
        end_dims = _extract_sketch_dimensions_for_view(
            sketches, "End", end_bbox[0], u_e, v_e, n_e, rev_info, include_unnamed=False
        )

    sec_specs = cfg.get("sections") or []
    sec_meta = []
    for sp_s in sec_specs:
        sym = sp_s["symbol"]
        sn = tuple(sp_s["normal"])
        so = tuple(sp_s["origin"])
        u_s, v_s, n_s = _basis_from_direction(sn)
        sb = _projected_bbox(body, u_s, v_s)
        sdims = _extract_sketch_dimensions_for_view(
            sketches, f"Sec{sym}", sb[0], u_s, v_s, n_s, rev_info, include_unnamed=False
        )
        sec_meta.append({"spec": sp_s, "bbox": sb, "dims": sdims, "basis": (u_s, v_s, n_s)})

    # ISO 129-1 / GOST 2.307 Closed Dimension Chain Audit
    all_dims_for_audit = list(main_dims) + list(end_dims)
    for sm in sec_meta:
        all_dims_for_audit.extend(sm["dims"])
    closed_warnings = _check_closed_chains(all_dims_for_audit)
    if cfg.get("strict_iso") and closed_warnings:
        raise RuntimeError("ISO 129-1 closed dimension chain detected:\n  - " + "\n  - ".join(closed_warnings))

    # Pack tiers & compute optimal ISO scale for single-view or multi-view sheet
    min_gap = 10.0 if rev_info else 14.0
    main_packed = _classify_and_pack(main_dims, u_min, u_max, v_min, v_max, min_gap)
    tier_step = tinfo["tier_step"]
    first_off = tinfo["first_offset"]

    need_l = (first_off + max(0, main_packed["n_left"] - 1) * tier_step + 5.5) if main_packed["n_left"] else 8.0
    need_r = (first_off + max(0, main_packed["n_right"] - 1) * tier_step + 15.0) if (main_packed["n_right"] or main_packed["radial"]) else 8.0
    need_t = (first_off + max(0, main_packed["n_top"] - 1) * tier_step + 4.0) if main_packed["n_top"] else 6.0
    need_b = (first_off + max(0, main_packed["n_bot"] - 1) * tier_step + 4.5) if main_packed["n_bot"] else 6.0

    usable_x_min, usable_x_max = tinfo["margin_l"], tinfo["margin_r"]
    usable_y_min, usable_y_max = tinfo["tb_y_max"] + 1.5, tinfo["margin_t"]
    usable_w = usable_x_max - usable_x_min
    usable_h = usable_y_max - usable_y_min

    # Multi-view envelope requirement:
    # Row 1: Main View (+ End View to its right if requested)
    # Row 2 (below Main View, above title block / left space): Section views side-by-side if requested
    has_end = end_bbox is not None
    has_secs = len(sec_meta) > 0
    end_w = (end_bbox[2] - end_bbox[1]) if has_end else 0.0
    end_h = (end_bbox[4] - end_bbox[3]) if has_end else 0.0
    sec_row_h = max((sm["bbox"][4] - sm["bbox"][3]) for sm in sec_meta) if has_secs else 0.0
    sec_row_w = sum((sm["bbox"][2] - sm["bbox"][1]) for sm in sec_meta) if has_secs else 0.0

    extra_w_end = (end_w if has_end else 0.0)
    gap_views = 20.0 if has_end else 0.0
    sec_gap_y = 14.0 if has_secs else 0.0
    sec_extra_h_mm = (12.0 if has_secs else 0.0)

    if cfg["scale"] is not None:
        chosen_scale = float(cfg["scale"])
        scale_str = f"1 : {1.0/chosen_scale:g}" if chosen_scale < 1.0 else f"{chosen_scale:g} : 1"
    else:
        chosen_scale, scale_str = ISO_SCALES[-1]
        for sc, s_lbl in ISO_SCALES:
            row1_w = part_w * sc + need_l + need_r + (extra_w_end * sc + gap_views + 18.0 if has_end else 0.0)
            row2_w = (sec_row_w * sc + 30.0 * len(sec_meta)) if has_secs else 0.0
            total_h = (
                max(part_h, end_h) * sc + need_t + need_b
                + (sec_row_h * sc + sec_gap_y + sec_extra_h_mm if has_secs else 0.0)
            )
            if max(row1_w, row2_w) <= usable_w and total_h <= usable_h:
                chosen_scale, scale_str = sc, s_lbl
                break

    # Compute exact view centers strictly inside safe area
    if not has_end and not has_secs:
        view_x = 0.5 * ((usable_x_min + need_l + 0.5 * part_w * chosen_scale) + (usable_x_max - need_r - 0.5 * part_w * chosen_scale))
        view_y = 0.5 * ((usable_y_min + need_b + 0.5 * part_h * chosen_scale) + (usable_y_max - need_t - 0.5 * part_h * chosen_scale))
    else:
        # Row 1 (Main + optional End) sits cleanly in upper band; Row 2 (Sections) sits cleanly below Row 1
        top_y_center = usable_y_max - need_t - 0.5 * max(part_h, end_h) * chosen_scale - 2.0
        if has_end:
            total_r1_w = part_w * chosen_scale + need_l + need_r + gap_views + end_w * chosen_scale + 16.0
            x_start = usable_x_min + max(0.0, 0.5 * (usable_w - total_r1_w))
            view_x = x_start + need_l + 0.5 * part_w * chosen_scale
            end_x = view_x + 0.5 * part_w * chosen_scale + need_r + gap_views + 0.5 * end_w * chosen_scale
            end_y = top_y_center
        else:
            view_x = 0.5 * ((usable_x_min + need_l + 0.5 * part_w * chosen_scale) + (usable_x_max - need_r - 0.5 * part_w * chosen_scale))
        view_y = top_y_center

    # Create ISO 5457 Page + Template
    sp_meta = _read_spreadsheet_meta(doc)
    bb = body.Shape.BoundBox
    thickness_str = sp_meta.get("Thickness", f"{bb.ZLength:g}")
    mass_kg = body.Shape.Volume * 7.85e-6

    page = doc.addObject("TechDraw::DrawPage", "DrawingPage")
    page.Scale = chosen_scale
    tmpl = doc.addObject("TechDraw::DrawSVGTemplate", "Template")
    tmpl.Template = os.path.join(App.getResourceDir(), tinfo["rel_path"])
    texts = dict(tmpl.EditableTexts)
    def _fmt_mm(v: float) -> str:
        r = round(v, 1)
        return f"{int(round(r))}" if abs(r - round(r)) < 0.08 else f"{r:.1f}"

    texts.update({
        "title": cfg["title"] or sp_meta.get("Title") or f"{body.Label}",
        "part_material": cfg["material"] or sp_meta.get("Material") or f"Mild Steel S235, t = {thickness_str} mm",
        "document_type": cfg["doc_type"] or ("Machined Shaft Drawing" if rev_info else "Laser Cut Drawing"),
        "drawing_number": cfg["drawing_number"] or sp_meta.get("DrawingNumber") or doc.Name,
        "general_tolerances": "ISO 2768-mK",
        "scale": scale_str,
        "sheet_number": "1 / 1",
        "revision_index": "A",
        "creator": "FreeCAD TechDraw",
        "approval_person": "",
        "legal_owner_1": cfg["owner"] or f"{_fmt_mm(part_w)} x {_fmt_mm(part_h)} x {_fmt_mm(bb.ZLength)} mm ({mass_kg:.2f} kg)",
    })
    tmpl.EditableTexts = texts
    page.Template = tmpl

    # Create Main View
    view = doc.addObject("TechDraw::DrawViewPart", "MainView")
    view.Source = [body]
    view.Direction = main_dir
    view.ScaleType = "Page"
    view.Caption = ""
    page.addView(view)
    view.X = view_x
    view.Y = view_y
    doc.recompute()

    page.ViewObject.show()
    _wait_for_hlr(view, Gui)
    if getattr(view, "ViewObject", None) is not None:
        view.ViewObject.ArcCenterMarks = True
        view.ViewObject.CenterScale = 0.45

    total_dims = _place_dimensions_on_view(
        doc, page, view, main_packed, u_min, u_max, v_min, v_max, chosen_scale, tinfo, view_x, view_y
    )

    rev_axis_is_u = False
    rev_v = 0.0
    if rev_info is not None:
        ad = rev_info["axis_dir"]
        if abs(ad.dot(u_m)) > 0.99 and abs(ad.dot(n_m)) < 0.05:
            rev_axis_is_u = True
            rev_v = _project_pt(rev_info["axis_origin"], c3, u_m, v_m)[1]
    _add_auto_centerlines(view, rev_axis_is_u=rev_axis_is_u, part_u_min=u_min, part_u_max=u_max, rev_v=rev_v)

    # Create optional End View
    if has_end:
        eview = doc.addObject("TechDraw::DrawViewPart", "EndView")
        eview.Source = [body]
        eview.Direction = end_dir
        eview.ScaleType = "Page"
        eview.Caption = "END VIEW"
        page.addView(eview)
        eview.X = end_x
        eview.Y = end_y
        doc.recompute()
        _wait_for_hlr(eview, Gui)
        if getattr(eview, "ViewObject", None) is not None:
            eview.ViewObject.ArcCenterMarks = True
            eview.ViewObject.CenterScale = 0.45
        if end_dims:
            epacked = _classify_and_pack(end_dims, end_bbox[1], end_bbox[2], end_bbox[3], end_bbox[4], 6.0)
            total_dims += _place_dimensions_on_view(
                doc, page, eview, epacked, end_bbox[1], end_bbox[2], end_bbox[3], end_bbox[4],
                chosen_scale, tinfo, end_x, end_y, prefix="End_"
            )
        _add_auto_centerlines(eview, rev_axis_is_u=False)

    # Create optional Hatched Section Views (A-A, B-B, ...)
    hatch_svg = os.path.join(App.getResourceDir(), "Mod", "TechDraw", "Patterns", "general_steel.svg")
    if has_secs:
        sec_y = view_y - 0.5 * max(part_h, end_h) * chosen_scale - need_b - sec_gap_y - 0.5 * sec_row_h * chosen_scale
        # Keep sections comfortably above the title block!
        sec_y = max(usable_y_min + 0.5 * sec_row_h * chosen_scale + 14.0, sec_y)
        n_s_views = len(sec_meta)
        sec_xs = [
            usable_x_min + (i + 0.5) * (usable_w / n_s_views)
            for i in range(n_s_views)
        ]
        for idx_s, sm in enumerate(sec_meta):
            sp_s = sm["spec"]
            sym = sp_s["symbol"]
            sn = App.Vector(*sp_s["normal"])
            so = App.Vector(*sp_s["origin"])
            sec = doc.addObject("TechDraw::DrawViewSection", f"Section_{sym}")
            sec.BaseView = view
            sec.Source = [body]
            sec.SectionSymbol = sym
            sec.SectionNormal = sn
            sec.Direction = sn
            sec.SectionOrigin = so
            sec.FuseBeforeCut = True
            sec.CutSurfaceDisplay = "SvgHatch"
            if hasattr(sec, "FileHatchPattern") and os.path.exists(hatch_svg):
                sec.FileHatchPattern = hatch_svg
            if hasattr(sec, "HatchScale"):
                sec.HatchScale = 1.0
            sec.ScaleType = "Page"
            sec.Caption = f"SECTION {sym}-{sym}"
            page.addView(sec)
            sx = sec_xs[idx_s]
            sec.X = sx
            sec.Y = sec_y
            doc.recompute()
            _wait_for_hlr(sec, Gui)
            if getattr(sec, "ViewObject", None) is not None:
                sec.ViewObject.ArcCenterMarks = True
                sec.ViewObject.CenterScale = 0.45

            sb = sm["bbox"]
            if sm["dims"]:
                spacked = _classify_and_pack(sm["dims"], sb[1], sb[2], sb[3], sb[4], 8.0)
                total_dims += _place_dimensions_on_view(
                    doc, page, sec, spacked, sb[1], sb[2], sb[3], sb[4],
                    chosen_scale, tinfo, sx, sec_y, prefix=f"Sec{sym}_"
                )
            u_s, v_s, n_s = sm["basis"]
            s_rev_u = False
            s_rev_v = 0.0
            if rev_info is not None and abs(rev_info["axis_dir"].dot(u_s)) > 0.99 and abs(rev_info["axis_dir"].dot(n_s)) < 0.05:
                s_rev_u = True
                s_rev_v = _project_pt(rev_info["axis_origin"], sb[0], u_s, v_s)[1]
            _add_auto_centerlines(sec, rev_axis_is_u=s_rev_u, part_u_min=sb[1], part_u_max=sb[2], rev_v=s_rev_v)

    # Optional ISO General Notes block (placed cleanly in lower-left empty area clear of title block)
    if cfg.get("notes"):
        ann = doc.addObject("TechDraw::DrawViewAnnotation", "GeneralNotes")
        ann.Text = list(cfg["notes"])
        ann.Font = "osifont"
        ann.TextSize = 2.6
        ann.LineSpace = 115
        ann.MaxWidth = 78.0
        page.addView(ann)
        ann.X = tinfo["margin_l"] + 38.0
        ann.Y = tinfo["margin_b"] + 16.0

    doc.recompute()
    page.ViewObject.show()
    for _ in range(15):
        Gui.updateGui()
        time.sleep(0.02)

    if cfg["save_fcstd"]:
        doc.save()
    if pdf_path:
        TechDrawGui.exportPageAsPdf(page, pdf_path)

    return {
        "fcstd": fcstd_path,
        "pdf": pdf_path,
        "paper": paper,
        "scale": chosen_scale,
        "scale_label": scale_str,
        "view_xy": [round(view_x, 2), round(view_y, 2)],
        "revolution_detected": rev_info["feature"] if rev_info else None,
        "end_view": has_end,
        "sections": [sm["spec"]["symbol"] for sm in sec_meta],
        "dimensions_placed": total_dims,
        "closed_chain_warnings": closed_warnings,
        "pdf_bytes": os.path.getsize(pdf_path) if (pdf_path and os.path.exists(pdf_path)) else 0,
    }


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Generic FreeCAD TechDraw auto-drawing & PDF generator.")
    parser.add_argument("fcstd", help="Path to FreeCAD .FCStd document")
    parser.add_argument("--pdf", default=None, help="Output PDF path")
    parser.add_argument("--body", default=None, help="Target PartDesign::Body name")
    parser.add_argument("--sketch", action="append", default=[], help="Target Sketch name (repeatable)")
    parser.add_argument("--direction", default="0,0,1", help="Main view projection vector x,y,z (default: 0,0,1)")
    parser.add_argument("--end-view", default=None, help="Optional End View direction x,y,z (e.g. 1,0,0)")
    parser.add_argument("--section", action="append", default=[], help="Section cut 'SYM:nx,ny,nz:ox,oy,oz' (repeatable)")
    parser.add_argument("--paper", default="A4", choices=["A4", "A3"], help="ISO 5457 landscape sheet size")
    parser.add_argument("--scale", type=float, default=None, help="Override automatic ISO scale")
    parser.add_argument("--all-constraints", action="store_true", help="Include unnamed driving sketch constraints")
    parser.add_argument("--strict-iso", action="store_true", help="Fail if any ISO 129-1 closed dimension loop is found")
    parser.add_argument("--note", action="append", default=None, help="General note line (repeatable)")
    parser.add_argument("--title", default=None)
    parser.add_argument("--material", default=None)
    parser.add_argument("--drawing-number", default=None)
    parser.add_argument("--doc-type", default=None)
    parser.add_argument("--owner", default=None)
    parser.add_argument("--no-save", action="store_true", help="Do not save DrawingPage back into .FCStd")
    args = parser.parse_args()

    result = run_techdraw(
        args.fcstd,
        pdf_path=args.pdf,
        body=args.body,
        sketches=args.sketch,
        direction=tuple(_parse_vec(args.direction)),
        end_view=tuple(_parse_vec(args.end_view)) if args.end_view else None,
        sections=[_parse_section_spec(s) for s in args.section],
        paper=args.paper,
        scale=args.scale,
        all_constraints=args.all_constraints,
        strict_iso=args.strict_iso,
        notes=args.note,
        title=args.title,
        material=args.material,
        drawing_number=args.drawing_number,
        doc_type=args.doc_type,
        owner=args.owner,
        save_fcstd=not args.no_save,
    )
    print(json.dumps(result, indent=2))


# Entrypoint dispatch: FreeCAD loads .py scripts with __name__ != "__main__"
if _running_inside_freecad() and os.environ.get("FC_TECHDRAW_CONFIG"):
    _cfg = json.loads(os.environ["FC_TECHDRAW_CONFIG"])
    _rf = _cfg.get("result_file")
    try:
        res = _execute_inside_freecad(_cfg)
        if _rf:
            Path(_rf).write_text(json.dumps(res))
        os._exit(0)
    except Exception:
        import traceback
        err_txt = traceback.format_exc()
        if _rf:
            Path(_rf).write_text(json.dumps({"error": err_txt}))
        sys.stderr.write(err_txt)
        os._exit(1)
elif __name__ == "__main__":
    _cli()
