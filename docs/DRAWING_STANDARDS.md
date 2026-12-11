# Mechanical Engineering Drawing Standards (ISO 128 / ISO 129-1 / ISO 2768 / GOST 2.307)

Reference rules enforced across all production drawings and automated `tools/fc_techdraw.py` outputs in `freecadFactory`.

---

## 1. Required Sheet Elements (ISO 5457 / ISO 7200)

Every released manufacturing drawing must include:

- **Standard ISO Sheet & Frame:** A4 (`297 × 210 mm`) or A3 (`420 × 297 mm`) landscape per ISO 5457 (`A4_Landscape_ISO5457_minimal.svg` / `A3_Landscape_ISO5457_minimal.svg`).
- **Title Block (ISO 7200, bottom-right):**
  - Part title / description
  - Drawing / part number and revision index (`A`, `B`, ...)
  - Full material specification + stock/thickness (e.g. `Mild Steel S235, t = 4.0 mm` or `Steel C45 / 1.0503 (Ø35 bar)`)
  - Primary scale (`1:1`, `1:2`, `1:2.5`, `2:1`, etc.)
  - Units (`mm`, default under ISO)
  - General tolerance standard (e.g. `ISO 2768-mK`)
  - Sheet number (`1 / 1`), date, creator/approval fields, and envelope/mass summary
- **Projection Symbol:** First-Angle (ISO/Europe/ESKD) or Third-Angle orthographic projection symbol explicitly shown in the title block.
- **General Manufacturing Notes (lower-left, clear of views and title block):**
  1. Units (`ALL DIMENSIONS IN mm`)
  2. General tolerances (`ISO 2768-mK` or `ISO 2768-m`)
  3. Unspecified chamfers / radii (if applicable)
  4. Edge condition (`BREAK SHARP EDGES 0.3x45° (ISO 13715)` — prefer controlled values over vague "deburr")
  5. General surface roughness (e.g. `Ra 1.6 µm` per ISO 1302 for machined parts; laser-cut notes for sheet metal)
  6. Reference dimension note (`DIMENSIONS IN ( ) ARE REFERENCE`)

---

## 2. Dimensioning Rules (ISO 129-1 & GOST 2.307)

### 2.1 No Closed Dimension Chains (No Over-Dimensioning)
- **Rule:** Never dimension every link in a linear chain AND also dimension the overall length as a toleranced dimension (`A + B + C = Total` forms a closed loop). Doing so creates contradictory manufacturing tolerances.
- **Allowed solutions:**
  1. **Leave one non-critical link open** (absorbs tolerance stack-up), e.g., on a `120 mm` shaft: dimension `25`, `65`, and overall `120`, leaving the `30 mm` right step undimensioned.
  2. **Mark one link as a Reference (Auxiliary) Dimension in parentheses `( )`**, e.g., `(145)` or `(30)` — purely informational, carries no independent tolerance.
- **Automated check:** `tools/fc_techdraw.py` runs a cycle detector on all non-reference `DistanceX` and `DistanceY` dimensions per view; pass `--strict-iso` to fail the build on any closed chain.

### 2.2 Baseline (Datum) vs Chain Dimensioning
- Prefer **datum/baseline dimensioning** from a primary functional face or shoulder (e.g. shaft left face `X = 0` or primary mounting shoulder) so critical features do not accumulate chain tolerances.
- Place chain dimensions that share an endpoint in a single aligned tier; stack progressively wider spans outward (`tier 0` shortest → outermost overall length) so extension lines do not cross dimension lines.

### 2.3 Placement, Readability & Symbols
- **Place dimensions outside the part outline** whenever practical; avoid dimension lines crossing visible outlines, hatching, or other dimension lines.
- **Never dimension to hidden (dashed) lines.** Expose internal features (bores, counterbores, radial cross-holes, keyways) via a **Section Cut** (`A–A`, `B–B`) and place internal dimensions on the hatched section view.
- **Prefixes & notation:**
  - `Ø` for diameters (cylinders, holes, bores) — **never** dimension a full circle or turned cylinder by radius `R`.
  - `R` for arcs, fillets, and slot ends (`R4.5`, `R5`).
  - Quantity prefix for repeated identical features (`6x Ø7`, `4x R4.5`, `8x R5`).
  - `(value)` for reference/auxiliary dimensions.
- **Centerlines (ISO 128-24):** Thin dash-dot centerlines through all axes of revolution, bolt-hole columns, slots, and concentric circular views, extending slightly past the part outline.

---

## 3. Part-Type Specific Guidelines

### 3.1 Turned Shafts & Revolved Parts
- **Main View:** Orient the shaft axis horizontally (`X` axis). Show axial lengths from a datum face (non-closed chain!) and show stepped **diameters (`Ø`)** across the full top-to-bottom silhouette (placed outside left/right ends when possible).
- **Centerline:** Draw a continuous dash-dot revolution centerline extending past both ends of the shaft.
- **Surface Holes, Bores & Keyways:**
  - Use a **Longitudinal Section (`SECTION A-A`)** through the shaft centerline to expose axial bores, counterbores, threads, and radial cross-holes with 45° steel hatching (`general_steel.svg`).
  - Use a **Transverse Section (`SECTION B-B`)** at the station of radial cross-holes, flats, or keyways to show cross-sectional geometry.
  - Include an aligned **End View** when end-face features (bolt circles, flats, stepped bores) need circular clarity.
- **Model Chamfers & Grooves in the Sketch:** Draw lead-in chamfers, relief grooves, and fillets directly inside the `0-DoF` revolution profile sketch so dimensions stay parametrically linked.

### 3.2 Sheet Metal & Laser-Cut Flat Parts
- **1:1 Cut DXF:** Single clean closed outer contour + closed internal loops (`LINE`, `ARC`, `CIRCLE` only; zero splines, zero duplicates, `Z = 0`, `$INSUNITS = 4` mm). Do not include bend lines on the laser cut layer unless requested; use `2 mm` 90° edge V-notches on bend centerlines when press-brake alignment marks are wanted.
- **Dimensioned Drawing:** Show overall blank envelope, mounting hole pitches, slot width/length/pitch, notch dimensions, outer/inner corner radii, material grade, and sheet thickness (`t = X.X mm`).

---

## 4. Automated Workflow in `freecadFactory`

1. Put all design parameters & formulas in a `Spreadsheet::Sheet` named **`Params`**.
2. Build **`0-DoF` fully constrained Sketches** (`sk.solve() == 0`, `sk.DoF == 0`, zero redundant/conflicting constraints) bound via expressions (`Params.<Alias>`).
3. Name every Sketcher constraint that should appear on the technical drawing using the `tools/fc_techdraw.py` convention:
   - `_InternalHelper` → solver-only (hidden from drawing)
   - `ref_Name` or driven (`setDriving(idx, False)`) → formatted as `(value)` and excluded from closed-loop checks
   - `dia_Name` (or radial `DistanceY` anchored to a `Revolution` axis) → auto-mirrored to full `Ø` diameter
   - `6x_HoleDia` / `8x_OuterR` → formatted as `6x Ø7` / `8x R5`
   - `__top` / `__bot` / `__left` / `__right` / `__in` → optional side placement hint
   - `__vEnd` / `__vSecA` / `__vSecB` → target a specific End View or Section Cut
4. Run `python3 tools/fc_techdraw.py <Part.FCStd> --pdf <Part_drawing.pdf> --strict-iso ...` to generate the native editable TechDraw `DrawingPage` inside `.FCStd` and export the vector ISO 5457 PDF.
5. **Always visually inspect the exported PDF** (`read_file`) to confirm zero overlapping labels, proper hatching, and readable title block fields.
