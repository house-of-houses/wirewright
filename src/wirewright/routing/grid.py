"""Route named connections on the LTspice grid and split wires at real junctions."""

from __future__ import annotations

from collections import defaultdict
from heapq import heappop, heappush
from itertools import pairwise

from wirewright.ir.model import Wire
from wirewright.ir.validate import LTSPICE_GRID, ValidationError

Point = tuple[int, int]
Connection = tuple[str, Point, Point]
Bounds = tuple[int, int, int, int]
_STEPS = ((-LTSPICE_GRID, 0), (LTSPICE_GRID, 0), (0, -LTSPICE_GRID), (0, LTSPICE_GRID))


def distance(a: Point, b: Point) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


class RoutingGrid:
    def __init__(self, terminals: dict[str, list[Point]], bodies: list[Bounds]) -> None:
        self.terminals: dict[Point, str] = {}
        for net, points in terminals.items():
            for point in points:
                owner = self.terminals.setdefault(point, net)
                if owner != net:
                    raise ValidationError(f"Overlapping terminals at {point}: {owner} and {net}")
        xs, ys = zip(*self.terminals, strict=True)
        margin = 4 * LTSPICE_GRID
        self.bounds = min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin
        self.bodies = {
            (x, y)
            for left, top, right, bottom in bodies
            for x in range(left, right + 1, LTSPICE_GRID)
            for y in range(top, bottom + 1, LTSPICE_GRID)
        }
        # A foreign straight wire may cross only on the perpendicular axis.
        # A bend occupies both axes. A pin or rail tap occupies the entire point.
        self.tracks: tuple[dict[Point, str], dict[Point, str]] = ({}, {})
        self.edges: dict[str, dict[Point, set[Point]]] = defaultdict(lambda: defaultdict(set))

    def connect(self, net: str, start: Point, end: Point) -> None:
        if start == end:
            return
        # A* state includes the arrival axis so bends can carry a cost.
        first = (start, -1)
        costs = {first: 0}
        previous: dict[tuple[Point, int], tuple[Point, int]] = {}
        queue = [(distance(start, end), 0, start, -1)]
        left, top, right, bottom = self.bounds
        while queue:
            _, cost, point, axis = heappop(queue)
            state = (point, axis)
            if cost != costs[state]:
                continue
            if point == end:
                path = [end]
                while state != first:
                    state = previous[state]
                    path.append(state[0])
                self._occupy(net, path)
                return
            for dx, dy in _STEPS:
                x, y = point[0] + dx, point[1] + dy
                if not (left <= x <= right and top <= y <= bottom):
                    continue
                target = (x, y)
                direction = int(dy != 0)
                track = self.tracks[direction]
                if self.terminals.get(target, net) != net:
                    continue
                if track.get(point, net) != net or track.get(target, net) != net:
                    continue
                step = LTSPICE_GRID
                if axis >= 0 and axis != direction:
                    step += LTSPICE_GRID * 2
                if target != end and target in self.bodies:
                    step += LTSPICE_GRID * 8
                if self.tracks[1 - direction].get(target, net) != net:
                    step += LTSPICE_GRID * 2
                new_cost = cost + step
                neighbor = (target, direction)
                if neighbor not in costs or new_cost < costs[neighbor]:
                    costs[neighbor] = new_cost
                    previous[neighbor] = (point, axis)
                    heappush(queue, (new_cost + distance(target, end), new_cost, target, direction))
        raise ValidationError(f"No route for {net!r} between {start} and {end}")

    def _occupy(self, net: str, path: list[Point]) -> None:
        neighbors = self.edges[net]
        for a, b in pairwise(path):
            track = self.tracks[int(a[0] == b[0])]
            track[a] = track[b] = net
            neighbors[a].add(b)
            neighbors[b].add(a)

    def label_signal(self, net: str, anchor: Point, occupied: set[Point]) -> Point:
        """Give the FLAG a free wire end so LTspice draws its text away from the circuit."""
        points = sorted(self.edges[net], key=lambda p: (distance(anchor, p), p)) or [anchor]
        outward = LTSPICE_GRID if 2 * anchor[0] > self.bounds[0] + self.bounds[2] else -LTSPICE_GRID
        best = None
        for point in points:
            if any(track.get(point, net) != net for track in self.tracks):
                continue  # Adding a junction here would short an unsplit crossover.
            for dx, dy in _STEPS:
                tip = (point[0] + dx, point[1] + dy)
                if tip in occupied:
                    continue
                # LTspice extends the text along the free end of the stub. Allow
                # roughly one cell per character, with one cell on either side.
                area = {
                    (tip[0] + i * dx + j * dy, tip[1] + i * dy + j * dx)
                    for i in range(len(net) + 1)
                    for j in (-1, 0, 1)
                }
                score = (len(area & occupied), dy != 0, dx != outward, distance(point, anchor))
                if best is None or score < best[0]:
                    best = (score, point, tip, area)
                if score[:3] == (0, False, False):
                    break
            if best is not None and best[0][:3] == (0, False, False):
                break
        if best is None:
            return anchor
        _, point, tip, area = best
        self._occupy(net, [point, tip])
        self.terminals[tip] = net
        occupied.update(area)
        return tip

    def wires(self) -> list[Wire]:
        wires = []
        for net, neighbors in self.edges.items():
            junctions = set()
            for p, adjacent in neighbors.items():
                if self.terminals.get(p) == net or len(adjacent) != 2:
                    junctions.add(p)
                else:
                    a, b = adjacent
                    if a[0] != b[0] and a[1] != b[1]:
                        junctions.add(p)
            for start in sorted(junctions):
                for point in sorted(neighbors[start]):
                    # Visit each horizontal or vertical span in increasing order.
                    if point < start:
                        continue
                    prev = start
                    while point not in junctions:
                        prev, point = point, next(p for p in neighbors[point] if p != prev)
                    wires.append(Wire(*start, *point))
        return wires
