"""3bute physical pin groups and reading tasks for the ladder and note release."""

from collections import defaultdict
from pathlib import Path

import pytest

from wirewright.emit.asc import emit_asc
from wirewright.ir.model import Schematic
from wirewright.parse.ltspice_asc import parse_asc_text
from wirewright.parse.spice import parse_spice_file, parse_spice_text
from wirewright.patterns.orchestrate import build_hints_from_patterns
from wirewright.placers import get_placer
from wirewright.symbols.builtin import drawing_bounds

FIXTURES = Path(__file__).parents[1] / "fixtures"
LADDER = FIXTURES / "hard/3bute-ladder.net"
RELEASE = FIXTURES / "medium/3bute-release.net"


def package_groups(drawing: Schematic) -> list[str]:
    groups: dict[str, list[str]] = defaultdict(list)
    for part in drawing.components:
        # 3bute uses E/B/C on package pins 1/2/3 and cathode/anode on 1/2.
        numbers = {"E": "1", "B": "2", "C": "3", "A": "2", "K": "1"}
        ref = part.ref
        if ref == "U10B":
            ref = "U10"
            numbers = {"In+": "5", "In-": "6", "V+": "8", "V-": "4", "OUT": "7"}
        for pin, net in part.pins.items():
            groups[net].append(f"{ref}.{numbers.get(pin, pin)}")
            if ref == "RV309" and pin == "2":
                groups[net].append("RV309.3")  # wiper strapped to high end
    return sorted(" ".join(sorted(group)) for group in groups.values())


@pytest.mark.parametrize("backend", ["naive", "hola", "auto"])
@pytest.mark.parametrize("fixture", [LADDER, RELEASE], ids=["ladder", "release"])
def test_render_sheet(fixture: Path, backend: str) -> None:
    source = parse_spice_file(fixture)
    placed = get_placer(backend).place(source, hints=build_hints_from_patterns(source))
    actual = parse_asc_text(emit_asc(placed, source=source))
    assert {c.ref: (c.pins, c.value, c.spice_model, c.symbol) for c in actual.components} == {
        c.ref: (c.pins, c.value, c.spice_model, c.symbol) for c in source.components
    }
    assert actual.directives == source.directives
    assert {f.net for f in actual.flags} == {n.name for n in source.nets}
    assert package_groups(actual) == fixture.with_suffix(".pins").read_text().splitlines()

    if fixture == LADDER:
        # Follow both legs upward. Each capacitor bridges a single transistor pair.
        previous = None
        for index in range(5):
            left = actual.component_by_ref(f"Q{320 + 2 * index}")
            right = actual.component_by_ref(f"Q{321 + 2 * index}")
            assert left.y == right.y
            assert left.x is not None and right.x is not None and left.x < right.x
            assert left.y is not None
            if previous is not None:
                assert (left.x, right.x) == previous[:2]
                assert left.y < previous[2]
            previous = left.x, right.x, left.y
    else:
        # Gate charges the storage capacitor via R373 and D324; HOLD drives U10B.
        diode = actual.component_by_ref("D324")
        storage = actual.component_by_ref("C322")
        assert diode.pins["K"] == storage.pins["1"] == "AMP_ENV"
        assert actual.component_by_ref("U10B").pins == {
            "In+": "REF",
            "In-": "HOLD",
            "V+": "VCC",
            "V-": "0",
            "OUT": "DISCHARGE",
        }
        assert diode.x is not None and storage.x is not None and diode.x < storage.x
        assert diode.orientation == "R270"
        charge = actual.component_by_ref("R373")
        hold = actual.component_by_ref("R450")
        comparator = actual.component_by_ref("U10B")
        sink = actual.component_by_ref("Q340")
        assert charge.y == diode.y
        assert charge.y is not None and hold.y is not None and charge.y < hold.y
        assert hold.x is not None and comparator.x is not None and sink.x is not None
        assert hold.x < comparator.x < sink.x


def test_partial_hola_hints_preserve_rigid_positions_and_route_other_parts() -> None:
    source = parse_spice_text("R1 in x 1k\nR2 x y 2k\nR3 y out 3k\nC1 out 0 1n")
    pinned = {"R1": (-128, 64, "R270"), "R2": (96, 64, "R270")}
    placed = get_placer("hola").place(source, hints={"pinned": pinned})
    for ref, target in pinned.items():
        c = placed.component_by_ref(ref)
        assert (c.x, c.y, c.orientation) == target
    fixed = [drawing_bounds(placed.component_by_ref(ref)) for ref in pinned]
    x1, y1, x2, y2 = zip(*fixed, strict=True)
    for ref in ("R3", "C1"):
        left, top, right, bottom = drawing_bounds(placed.component_by_ref(ref))
        assert right <= min(x1) or bottom <= min(y1) or left >= max(x2) or top >= max(y2)
    emit_asc(placed, source=source)
