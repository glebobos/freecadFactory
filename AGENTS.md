# freecadFactory — FreeCAD WSL2 + MCP Agent Instructions

This repository (`freecadFactory`) automates a self-contained **FreeCAD 26.3** installation (`.local/freecad`) and **`freecad-robust-mcp` 0.8.0** controller (`.local/mcp-venv`) on WSL2 (Ubuntu 24.04 + WSLg).

## Local Binaries & Entry Points

- `./.local/bin/freecadcmd` — headless FreeCAD CLI (read-only `.FCStd` inspection, B-rep edge queries, headless tests)
- `./.local/bin/freecad` — FreeCAD GUI launcher
- `./.local/bin/freecad-robust-mcp` — paired MCP stdio server CLI
- `tools/fc_mcp.py` — reusable stdlib-only Python helper (`FreeCADMCP`, `offset_sketch`, `close_sketch_loop`, `save_screenshot`, `list_edges`)

## Choosing Between Python-over-MCP vs Direct MCP Tool Calls

1. **Multi-step CAD modeling & assemblies (4+ operations) — Prefer Python driving the paired MCP server via `tools/fc_mcp.py`:**
   - Batching typed MCP calls in a single Python script runs in **~1–2 seconds** in one turn instead of dozens of LLM round-trips.
   - Keeps dimensions parameterized, reproducible, and trivial to iterate on when the user asks for changes.
   - Uses typed `freecad-robust-mcp` tools and `.mcp.json` pairing (`FREECAD_ALLOW_UNSAFE_CODE` stays `false`).
2. **Quick inspections & single tweaks (1–3 calls) — Use native MCP tool calls on server `freecad`:**
   - Ideal for `get_connection_status`, `list_documents`, `inspect_object`, `validate_document`, `set_view_angle`, `fit_all`, `get_screenshot`, or changing a single color/visibility.
3. **Check bridge health first:** Verify `get_connection_status` (or port `127.0.0.1:9876`) before modeling.
   - If not running, ask the user to start FreeCAD with `make launch-mcp` (GUI + auto-bridge) or `make headless-bridge` (headless console).
4. **Specialized MCP workflows (CAM, advanced booleans):** Read the MCP resource `freecad://best-practices` (e.g., via your client's MCP resource reader) on demand. Note that upstream MCP prompts assume `execute_python`/`safe_execute` are enabled, whereas this repo keeps them disabled.

## Minimal Python-over-MCP Example

Run from the repository root using [tools/fc_mcp.py](tools/fc_mcp.py):

```python
#!/usr/bin/env python3
from tools.fc_mcp import FreeCADMCP

with FreeCADMCP() as fc:
    status = fc.call("get_connection_status")
    assert status["connected"], f"Bridge not connected: {status}"

    doc = "Demo_Spacer"
    for d in fc.call("list_documents").get("result", []):
        if d.get("name", "").startswith(doc):
            fc.call("close_document", {"doc_name": d["name"], "save_changes": False})

    fc.call("create_document", {"name": doc})
    fc.call("create_partdesign_body", {"name": "SpacerBody", "doc_name": doc})
    fc.call("create_sketch", {"body_name": "SpacerBody", "plane": "XY_Plane", "name": "Profile", "doc_name": doc})

    pts = [(0.0, 6.0), (20.0, 6.0), (20.0, 15.0), (0.0, 15.0)]
    for i, (x1, y1) in enumerate(pts):
        x2, y2 = pts[(i + 1) % len(pts)]
        fc.call("add_sketch_line", {"sketch_name": "Profile", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "doc_name": doc})
    fc.close_sketch_loop("Profile", len(pts), doc_name=doc)

    fc.call("revolution_sketch", {"sketch_name": "Profile", "angle": 360.0, "axis": "Base_X", "name": "SpacerRev", "doc_name": doc})
    fc.call("set_object_visibility", {"object_name": "Profile", "visible": False, "doc_name": doc})
    fc.call("set_object_color", {"object_name": "SpacerBody", "color": [0.72, 0.75, 0.79], "doc_name": doc})
    fc.call("recompute_document", {"doc_name": doc})

    assert fc.call("validate_document", {"doc_name": doc})["valid"]
    info = fc.call("inspect_object", {"object_name": "SpacerBody", "doc_name": doc})["shape_info"]
    print(f"Valid={info['is_valid']} Closed={info['is_closed']} Volume={info['volume']:.2f} mm³")
    fc.save_screenshot("/tmp/demo_spacer_iso.png", view_angle="Isometric", doc_name=doc)
```

## FreeCAD 26.3 + `freecad-robust-mcp` 0.8.0 Best Practices & Gotchas

- **Close sketch loops explicitly:** Always add `Coincident` constraints between consecutive sketch segments (`fc.close_sketch_loop(...)` or `constrain_coincident`) before `revolution_sketch`, `pad_sketch`, `pocket_sketch`, or `groove_sketch`.
- **Offsetting attached XY sketches (`MapMode` gotcha):** `create_sketch(body_name=..., plane="XY_Plane")` attaches with `MapMode="FlatFace"`, which silently resets `set_placement(position=[0, 0, z])` back to `[0, 0, 0]`. Always deactivate attachment first (`edit_object(sketch, {"MapMode": "Deactivated"})`, or use `fc.offset_sketch(...)` / `create_datum_plane`), and confirm `volume_removed > 0` on pockets/grooves.
- **Non-XY sketch orientation:** `create_sketch(plane="YZ_Plane")` may leave the sketch on `XY_Plane` without support. Orient explicitly with `fc.offset_sketch(sketch, position=[x, 0, 0], rotation=[0, 90, 0])`.
- **Selective `fillet_edges` / `chamfer_edges` behavior:**
  - `fillet_edges` creates a **standalone `Part::Fillet` wrapper** outside the `PartDesign::Body` and leaves the parent body visible. Hide the parent body, apply `set_object_color` to the final `Part::Fillet`, chain subsequent fillets onto the previous `Part::Fillet`, and export the final `Part::Fillet` names to STEP/STL.
  - Because `inspect_object` returns edge counts rather than coordinates, query exact `Edge1..EdgeN` names via `list_edges(fcstd_path, obj_name)` in `tools/fc_mcp.py` (uses `./.local/bin/freecadcmd` read-only).
  - On junctions with tangent arcs (such as mounting ears meeting walls), fillet the **entire closed tangent loop** rather than a partial chain ending at a zero-angle cusp so OCCT succeeds cleanly.
- **File save / export permissions:** `config.env.example` sets `FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS="true"` by default so typed file operations (`save_document`, `export_*`, `import_*`, `open_document`, CSV/part library/CAM post-processing) run without blocking on local Qt review popups. If overridden to `"false"` in `config.env`, file-writing calls will pause until confirmed in the FreeCAD GUI window (and may hit tool timeouts if left unconfirmed).
- **Keep the viewport clean:** Hide source sketches and superseded pre-fillet bodies with `set_object_visibility(..., False)`, apply contrasting colors to multi-body assemblies with `set_object_color`, and finish with `set_view_angle("Isometric")` + `fit_all`.
- **Always verify geometry visually and numerically before finishing:**
  1. Run `recompute_document` and `validate_document` — confirm `valid: true` and zero invalid objects.
  2. Call `inspect_object` on each final body/wrapper to verify `is_valid: true`, `is_closed: true`, and sanity-check `volume` against hand calculations.
  3. In GUI mode (`gui_available: true`), capture `get_screenshot` for `Isometric` plus key orthographic views (`Front`, `Left`, `Right`, `Top`, and an exploded view for multi-part enclosures) and visually inspect them before exporting.
- **External hardware & 2D drawings:** For enclosures around commercial boards/components, prefer official manufacturer CAD/PCB files (`.kicad_pcb`, `.dxf`, `.step`) over web text summaries (which frequently mix up button/connector placement across board revisions). When a minor dimension is omitted from a 2D drawing, calibrate transparently or state the assumption clearly.

## Repository Layout & Hygiene

- **`models/`** — Local-only (gitignored except `.gitkeep`). Save parametric CAD builder scripts (`models/<part>/build_<part>.py`) and exported CAD artifacts (`.FCStd`, `.step`, `.stl`, `.3mf`) here. Keep throwaway scripts in `/tmp/`.
- **`scripts/`** — Installation, configuration, launcher, and diagnostics (`make install`, `make configure`, `make configure-antigravity`, `make doctor`). All generated MCP configs come from `make configure` / `make configure-antigravity` — never hand-edit generated config files.
- **`tools/`** — Reusable MCP helper (`fc_mcp.py`), repo verification utilities (`smoke_test_headless.py`, `verify_mcp_e2e.py`), and reusable FreeCAD macros (`tools/macros/`).
- **Never commit** `.local/`, `config.env`, `.mcp.json`, `.agents/mcp_config.json`, `models/*` (other than `.gitkeep`), or large binary archives.
