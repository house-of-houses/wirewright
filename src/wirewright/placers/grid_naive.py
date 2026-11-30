"""Naive grid placer: arrange components in a regular grid in input order.

This is intentionally trivial. Its job is to prove the IR → placer → emitter
pipeline works end-to-end and to serve as a fallback when HOLA can't lay
out a particular graph (the 3 known abort fixtures).

Quality of layout: bad. Use ``hola`` for real circuits.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from wirewright.ir.model import Orientation, Schematic
from wirewright.ir.validate import validate, validate_placed
from wirewright.placers.base import Placer
from wirewright.routing.rails import RailMode, route_schematic

# Grid spacing for the naive placer. 16 = LTspice grid; 8 grid cells = 128 IR units.
CELL_W = 16 * 12
CELL_H = 16 * 10
MARGIN = 16 * 4


class NaivePlacer(Placer):
    """Drop every component into a grid cell, no overlap, simple wire stubs."""

    name = "naive"

    def __init__(self, rails: RailMode = "clustered") -> None:
        self.rails = rails

    def place(
        self,
        schematic: Schematic,
        hints: dict[str, Any] | None = None,
    ) -> Schematic:
        validate(schematic)
        out = copy.deepcopy(schematic)

        pinned: dict[str, tuple[int, int, Orientation]] = (hints or {}).get("pinned") or {}

        # Pinned components first; remaining fill a square-ish grid around them.
        unpinned = [c for c in out.components if c.ref not in pinned]
        n = len(unpinned)
        cols = max(1, math.ceil(math.sqrt(n)))
        # Reserve x=0..pinned_xmax for pinned components; grid starts to the right.
        pinned_x_max = max((px for px, _, _ in pinned.values()), default=-CELL_W)
        grid_origin_x = MARGIN + pinned_x_max + CELL_W

        for c in out.components:
            if c.ref in pinned:
                px, py, orient = pinned[c.ref]
                c.x, c.y = px, py
                c.orientation = orient
        for i, comp in enumerate(unpinned):
            row, col = divmod(i, cols)
            comp.x = grid_origin_x + col * CELL_W
            comp.y = MARGIN + row * CELL_H
            comp.orientation = "R0"

        route_schematic(out, self.rails)
        validate_placed(out)
        return out
