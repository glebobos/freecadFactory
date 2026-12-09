"""Headless FreeCAD smoke test: builds a parametric solid and exports STEP + FCStd."""

from __future__ import annotations

import os
import tempfile
import FreeCAD
import Part


def main() -> None:
    doc = FreeCAD.newDocument("SmokeTest")

    # 20x10x5 mm box with a central 4 mm diameter through-hole
    box = Part.makeBox(20.0, 10.0, 5.0)
    hole = Part.makeCylinder(2.0, 5.0, FreeCAD.Vector(10.0, 5.0, 0.0))
    plate = box.cut(hole)

    feat = doc.addObject("Part::Feature", "TestPlate")
    feat.Shape = plate
    doc.recompute()

    # Expected volume: 20*10*5 - pi*(2^2)*5 = 1000 - 20*pi ~= 937.1681 mm^3
    vol = feat.Shape.Volume
    assert abs(vol - 937.1681469) < 1e-2, f"Unexpected volume: {vol}"

    with tempfile.TemporaryDirectory(prefix="freecad_smoke_") as tmp:
        fcstd_path = os.path.join(tmp, "smoke_test.FCStd")
        step_path = os.path.join(tmp, "smoke_test.step")
        doc.saveAs(fcstd_path)
        Part.export([feat], step_path)
        assert os.path.getsize(fcstd_path) > 0, "FCStd export empty"
        assert os.path.getsize(step_path) > 0, "STEP export empty"

    FreeCAD.closeDocument(doc.Name)
    print(f"SMOKE_TEST_OK volume={vol:.3f}mm3 freecad={'.'.join(FreeCAD.Version()[:3])}")


# FreeCADCmd executes scripts with module name != "__main__", so invoke main() directly.
main()
