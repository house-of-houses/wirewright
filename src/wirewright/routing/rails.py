"""Power/ground rail synthesis.

After component placement, ground/power nets get rendered as one of three
visual styles selected by ``mode``:

- ``"scattered"`` — one FLAG per pin, no rail wires (LTspice default).
  Good when pins are spread thin across the canvas.
- ``"clustered"`` (default) — pins are 1-D clustered by x-proximity.
  Each cluster of size ≥2 gets its own short horizontal rail segment with
  one FLAG. A singleton gets a stub to its FLAG in the rail band.
- ``"global"`` — every pin on the same net is wired to one cross-canvas
  rail (top for power, bottom for ground). Visually clean on tightly
  packed schematics; noisy on sparse ones.

Per :doc:`docs/specs/placer-interface.md` "Power and ground handling":
every placer back end emits these via this helper.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import pairwise
from typing import Literal

from wirewright.ir.model import Flag, Schematic, Wire
from wirewright.ir.validate import LTSPICE_GRID
from wirewright.routing.grid import Connection, Point, RoutingGrid, distance
from wirewright.symbols.builtin import absolute_pin_position, drawing_bounds

RailMode = Literal["scattered", "clustered", "global"]

_RAIL_OFFSET = LTSPICE_GRID * 4
"""Distance from the canvas extremum to the rail itself."""

_DEFAULT_CLUSTER_GAP = LTSPICE_GRID * 6
"""x-distance threshold for joining adjacent pins in clustered mode (~one
component-width-and-a-half). Pins closer than this group together; pins
farther apart become separate rail segments."""


def _cluster_by_x(
    positions: list[tuple[int, int]], gap_threshold: int
) -> list[list[tuple[int, int]]]:
    """Group pin positions into x-adjacent clusters.

    Sorts by x, then splits whenever the gap to the previous pin exceeds
    ``gap_threshold``. Singletons stay as length-1 clusters.
    """
    if not positions:
        return []
    sorted_pins = sorted(positions, key=lambda p: p[0])
    clusters: list[list[tuple[int, int]]] = [[sorted_pins[0]]]
    for p in sorted_pins[1:]:
        if p[0] - clusters[-1][-1][0] <= gap_threshold:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    return clusters


def _plan_rail(
    net: str, pins: list[Point], rail_y: int, mode: RailMode, cluster_gap: int
) -> tuple[list[Connection], list[Flag]]:
    if mode == "scattered":
        return [], [Flag(x, y, net) for x, y in pins]

    connections: list[Connection] = []
    flags: list[Flag] = []
    for group in _cluster_by_x(pins, cluster_gap) if mode == "clustered" else [pins]:
        taps = sorted({(x, rail_y) for x, _ in group})
        connections.extend((net, a, b) for a, b in pairwise(taps))
        connections.extend((net, pin, (pin[0], rail_y)) for pin in group)
        end = taps[0]
        if net == "0":
            end = (taps[-1][0], rail_y + 2 * LTSPICE_GRID)
            connections.append((net, taps[-1], end))
        flags.append(Flag(*end, net))
    return connections, flags


def _route(
    schematic: Schematic, mode: RailMode, cluster_gap: int, *, include_signals: bool
) -> tuple[list[Wire], list[Flag]]:
    pins: dict[str, list[Point]] = defaultdict(list)
    bodies = []
    for component in schematic.components:
        if component.x is None or component.y is None:
            continue
        origin = (component.x, component.y)
        bodies.append(drawing_bounds(component))
        for pin, net_name in component.pins.items():
            pins[net_name].append(
                absolute_pin_position(origin, component.symbol, pin, component.orientation)
            )
    if not pins:
        return [], []

    for net in schematic.nets:
        if net.is_ground and net.name != "0" and net.name in pins:
            pins["0"].extend(pins.pop(net.name))

    top = min(body[1] for body in bodies) // LTSPICE_GRID * LTSPICE_GRID
    bottom = -(-max(body[3] for body in bodies) // LTSPICE_GRID) * LTSPICE_GRID
    supplies = sorted(
        n.name
        for n in schematic.nets
        if n.is_power and not n.is_ground and n.name != "0" and n.name in pins
    )
    rails = {name: top - i * _RAIL_OFFSET for i, name in enumerate(supplies, start=1)}
    if "0" in pins:
        rails["0"] = bottom + _RAIL_OFFSET

    connections: list[Connection] = []
    flags: list[Flag] = []
    for name, rail_y in rails.items():
        routes, labels = _plan_rail(name, pins[name], rail_y, mode, cluster_gap)
        connections.extend(routes)
        flags.extend(labels)

    signals = {}
    if include_signals:
        for net in schematic.nets:
            if net.is_ground or net.is_power or net.name == "0" or net.name not in pins:
                continue
            points = list(dict.fromkeys(pins[net.name]))
            # SPICE has no port metadata. Keep every named signal, including one-pin ports.
            signals[net.name] = points[0]
            for index, point in enumerate(points[1:], start=1):
                nearest = min(points[:index], key=lambda other: distance(point, other))
                connections.append((net.name, nearest, point))

    if not connections and not signals:
        return [], flags
    for name, start, end in connections:
        pins[name].extend((start, end))
    grid = RoutingGrid(pins, bodies)
    for name, start, end in connections:
        grid.connect(name, start, end)
    occupied = grid.bodies.union(grid.terminals, *grid.tracks)
    for net_name, anchor in signals.items():
        flags.append(Flag(*grid.label_signal(net_name, anchor, occupied), net_name))
    return grid.wires(), flags


def route_schematic(schematic: Schematic, mode: RailMode) -> None:
    """Route rails and signals together so every wire respects earlier connections."""
    schematic.wires, schematic.flags = _route(
        schematic, mode, _DEFAULT_CLUSTER_GAP, include_signals=True
    )


def emit_power_ground_rails(
    schematic: Schematic, mode: RailMode = "clustered", cluster_gap: int = _DEFAULT_CLUSTER_GAP
) -> tuple[list[Wire], list[Flag]]:
    """Return only the rail geometry, reserving the signal pins as obstacles."""
    return _route(schematic, mode, cluster_gap, include_signals=False)


def remove_per_pin_rail_flags(schematic: Schematic) -> None:
    """Strip pre-existing per-pin power/ground stubs/flags from the schematic.

    Called before :func:`emit_power_ground_rails` so the rail emission has
    a clean slate.
    """
    nets_by_name = {n.name: n for n in schematic.nets}
    keep_flags: list[Flag] = []
    for fl in schematic.flags:
        net = nets_by_name.get(fl.net)
        if fl.net == "0":
            continue
        if net is not None and (net.is_power or net.is_ground):
            continue
        keep_flags.append(fl)
    schematic.flags = keep_flags
