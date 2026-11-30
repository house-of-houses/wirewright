"""HOLA (Human-like Orthogonal Layout) placer adapter.

Uses the ``hola_graph`` Python package (https://github.com/shakfu/hola-graph,
the renamed ``pyhola``). HOLA does not have port constraints; we build one
node per Component, one edge per non-power/ground net pair, run layout,
then route between the placed symbol pins on the shared LTspice grid.

Power and ground use the selected rail mode.

The actual HOLA layout call runs in a subprocess (see
``_hola_subprocess.py``) so HOLA's C++ asserts (which abort the process)
don't kill the parent — they surface as :class:`PlacerEngineError`.

Reference:
    Kieffer, Dwyer, Marriott, Wybrow.
    "HOLA: Human-like Orthogonal Network Layout."
    IEEE TVCG 22(1), 2016.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from typing import Any

from wirewright.ir.model import Orientation, Schematic
from wirewright.ir.validate import LTSPICE_GRID, validate, validate_placed
from wirewright.placers.base import Placer, PlacerEngineError, PlacerError
from wirewright.routing.orthogonal import snap_to_grid
from wirewright.routing.rails import RailMode, route_schematic
from wirewright.symbols.builtin import drawing_bounds


def _biconnect_leaf_extras(nodes: list[str], edges: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Virtual edges that chain each articulation point's leaf neighbors.

    HOLA's planar-embedding step (``faces.cpp::identifyExternalFace``) aborts
    on graphs where an articulation point dangles multiple degree-1 leaves —
    the external face becomes ill-defined. Chaining the leaves into a path
    (a→b, b→c, ...) per articulation point makes the graph 2-edge-connected
    around the cut vertex without changing the visible topology that the
    schematic actually wires (these extras are only used as input to the HOLA
    layout solver, never emitted as IR wires).
    """
    import networkx as nx  # type: ignore[import-untyped]

    g = nx.Graph()
    g.add_nodes_from(nodes)
    g.add_edges_from(edges)
    extras: list[tuple[str, str]] = []
    for cut in nx.articulation_points(g):
        leaves = [n for n in g.neighbors(cut) if g.degree(n) == 1]
        for i in range(len(leaves) - 1):
            extras.append((leaves[i], leaves[i + 1]))
    return extras


def _stitching_edges(
    all_refs: list[str], existing_pairs: set[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Compute virtual edges that stitch disconnected components into one graph.

    HOLA's stress-majorization aborts on disconnected input. Returns a list of
    extra ``(a, b)`` edges that, added to the connectivity, produce a single
    connected component. Components with no edges (isolated nodes) are chained
    in along with the rest.
    """
    from collections import defaultdict

    adj: dict[str, set[str]] = defaultdict(set)
    for a, b in existing_pairs:
        adj[a].add(b)
        adj[b].add(a)

    visited: set[str] = set()
    components: list[list[str]] = []
    for ref in all_refs:
        if ref in visited:
            continue
        stack = [ref]
        comp: list[str] = []
        while stack:
            n = stack.pop()
            if n in visited:
                continue
            visited.add(n)
            comp.append(n)
            stack.extend(adj[n])
        components.append(comp)

    return [(components[i - 1][0], components[i][0]) for i in range(1, len(components))]


def _run_hola_subprocess(
    nodes: list[dict[str, Any]], edges: list[tuple[str, str]]
) -> dict[str, dict[str, float]]:
    """Run the HOLA subprocess; raise ``PlacerEngineError`` on abort or error."""
    payload = json.dumps({"nodes": nodes, "edges": [list(e) for e in edges]})
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "wirewright.placers._hola_subprocess"],
            input=payload,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as e:
        raise PlacerEngineError(f"hola subprocess timed out after {e.timeout}s") from e
    if proc.returncode != 0:
        # Negative returncode = signal (e.g., -6 = SIGABRT from C++ assertion).
        signal_hint = (
            f"signal {-proc.returncode}" if proc.returncode < 0 else f"exit {proc.returncode}"
        )
        stderr_tail = proc.stderr.strip().splitlines()[-3:]
        raise PlacerEngineError(
            f"hola subprocess failed ({signal_hint}); HOLA cannot lay out this graph. "
            f"Try --placer naive as a fallback. stderr: {' | '.join(stderr_tail)}"
        )
    try:
        result: dict[str, dict[str, float]] = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise PlacerEngineError(f"hola subprocess produced invalid JSON: {e}") from e
    return result


class HolaPlacer(Placer):
    """Stress-majorization placement via the HOLA algorithm (hola-graph)."""

    name = "hola"

    def __init__(self, rails: RailMode = "clustered") -> None:
        self.rails = rails

    def place(
        self,
        schematic: Schematic,
        hints: dict[str, Any] | None = None,
    ) -> Schematic:
        try:
            import hola_graph  # noqa: F401
        except ImportError as e:
            raise PlacerEngineError(
                "hola placer requires hola-graph; install with "
                "'uv sync --extra hola' or 'uv add hola-graph'"
            ) from e

        validate(schematic)
        out = copy.deepcopy(schematic)

        power_or_ground: set[str] = {n.name for n in out.nets if n.is_power or n.is_ground}

        pinned: dict[str, tuple[int, int, Orientation]] = (hints or {}).get("pinned") or {}
        # Contract fixed components into a rigid rectangle for the unconstrained
        # solver. Its edges represent every connection across the block boundary.
        block = next((c.ref for c in out.components if c.ref in pinned), None)
        bounds: dict[str, tuple[int, int, int, int]] = {}
        node_for: dict[str, str] = {}
        for c in out.components:
            node = c.ref
            if c.ref in pinned:
                c.x, c.y, c.orientation = pinned[c.ref]
                assert block is not None
                node = block
            else:
                c.x, c.y, c.orientation = 0, 0, "R0"
            node_for[c.ref] = node
            try:
                left, top, right, bottom = drawing_bounds(c)
            except KeyError as e:
                raise PlacerError(f"Component {c.ref!r}: unknown symbol {c.symbol!r}") from e
            if node in bounds:
                x1, y1, x2, y2 = bounds[node]
                left, top, right, bottom = (
                    min(x1, left),
                    min(y1, top),
                    max(x2, right),
                    max(y2, bottom),
                )
            bounds[node] = left, top, right, bottom

        nodes = [
            {
                "label": ref,
                "width": max(x2 - x1, LTSPICE_GRID),
                "height": max(y2 - y1, LTSPICE_GRID),
            }
            for ref, (x1, y1, x2, y2) in bounds.items()
        ]

        # Pairwise edges per non-power/ground net (deduplicated by component pair).
        net_to_refs: dict[str, list[str]] = {}
        for c in out.components:
            for _pin_name, net_name in c.pins.items():
                if net_name in power_or_ground:
                    continue
                net_to_refs.setdefault(net_name, []).append(node_for[c.ref])

        edges: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for refs in net_to_refs.values():
            anchor = refs[0]
            for target in refs[1:]:
                if anchor == target:
                    continue
                pair = (anchor, target) if anchor < target else (target, anchor)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                edges.append((anchor, target))

        # HOLA aborts on disconnected graphs. Compute virtual edges between
        # disconnected components and append them.
        component_refs = list(bounds)
        edges.extend(_stitching_edges(component_refs, seen_pairs))

        # Run the layout in a subprocess so HOLA's C++ asserts in faces.cpp
        # (and similar) don't kill the parent. On the planar-embedding abort
        # (faces.cpp::identifyExternalFace), retry once with virtual edges
        # that chain articulation-point leaves — this fixes graphs where a
        # cut vertex carries 3+ leaves, without regressing simpler paths
        # where adding a leaf-chain edge would collapse the graph to K3.
        if len(nodes) > 1:
            try:
                layout = _run_hola_subprocess(nodes, edges)
            except PlacerEngineError as e:
                if "identifyExternalFace" not in str(e):
                    raise
                extras = _biconnect_leaf_extras(component_refs, edges)
                if not extras:
                    raise
                layout = _run_hola_subprocess(nodes, edges + extras)

            offsets = {}
            for ref, (left, top, _, _) in bounds.items():
                if ref not in layout:
                    raise PlacerEngineError(f"hola subprocess did not place {ref!r}")
                offsets[ref] = snap_to_grid(
                    (round(layout[ref]["left"]) - left, round(layout[ref]["top"]) - top)
                )
            # Translate the whole solution back into the caller's coordinate frame.
            dx, dy = offsets[block] if block is not None else (0, 0)
            for c in out.components:
                if c.ref not in pinned:
                    x, y = offsets[c.ref]
                    c.x, c.y = x - dx, y - dy

        route_schematic(out, self.rails)
        validate_placed(out)
        return out
