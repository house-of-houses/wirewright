"""Round-trip synthetic circuits and the seven-part 3bute pulse shaper through ASC."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from wirewright.emit.asc import emit_asc, write_asc
from wirewright.ir.model import Component, Flag, Net, Schematic, Wire
from wirewright.ir.validate import ValidationError
from wirewright.parse.ltspice_asc import parse_asc_file, parse_asc_text
from wirewright.parse.spice import parse_spice_file
from wirewright.patterns.orchestrate import build_hints_from_patterns, matches_to_pinned_hints
from wirewright.placers import get_placer
from wirewright.routing.rails import RailMode
from wirewright.symbols import absolute_pin_position


def _flagged_two_resistor_schematic() -> Schematic:
    """Two resistors in series with every net flagged."""
    return Schematic(
        components=[
            Component(
                ref="R1",
                symbol="res",
                value="10k",
                pins={"1": "n1", "2": "vin"},
                spice_prefix="R",
                x=64,
                y=64,
                orientation="R0",
            ),
            Component(
                ref="R2",
                symbol="res",
                value="10k",
                pins={"1": "n1", "2": "0"},
                spice_prefix="R",
                x=256,
                y=64,
                orientation="R0",
            ),
        ],
        nets=[Net("vin"), Net("n1"), Net("0", is_ground=True)],
        wires=[
            Wire(80, 80, 80, 48),  # R1.pin1 → bend
            Wire(80, 48, 272, 48),  # bend (n1)
            Wire(272, 48, 272, 80),  # bend → R2.pin1
        ],
        flags=[
            Flag(80, 160, "vin"),  # at R1.pin2
            Flag(80, 48, "n1"),
            Flag(272, 160, "0"),  # at R2.pin2
        ],
        directives=[".tran 1m"],
    )


def _three_resistor_with_unflagged_internal_net() -> Schematic:
    """Three resistors in series with the middle nodes intentionally un-flagged.

    The parser must re-discover the un-flagged nets via union-find and assign
    synthetic names. The test asserts connectivity isomorphism, not name
    identity.
    """
    return Schematic(
        components=[
            Component(
                ref="R1",
                symbol="res",
                value="1k",
                pins={"1": "internal_a", "2": "vin"},
                spice_prefix="R",
                x=64,
                y=64,
                orientation="R0",
            ),
            Component(
                ref="R2",
                symbol="res",
                value="1k",
                pins={"1": "internal_a", "2": "internal_b"},
                spice_prefix="R",
                x=256,
                y=64,
                orientation="R0",
            ),
            Component(
                ref="R3",
                symbol="res",
                value="1k",
                pins={"1": "internal_b", "2": "0"},
                spice_prefix="R",
                x=448,
                y=64,
                orientation="R0",
            ),
        ],
        nets=[
            Net("vin"),
            Net("internal_a"),
            Net("internal_b"),
            Net("0", is_ground=True),
        ],
        wires=[
            # internal_a: R1.pin1=(80,80) ↔ R2.pin1=(272,80) via L-shape above.
            Wire(80, 80, 80, 48),
            Wire(80, 48, 272, 48),
            Wire(272, 48, 272, 80),
            # internal_b: R2.pin2=(272,160) ↔ R3.pin1=(464,80). Routed *around*
            # R3 (down → right of R3 → up → left → down) so it never crosses
            # R3.pin2=(464,160).
            Wire(272, 160, 272, 192),
            Wire(272, 192, 560, 192),
            Wire(560, 48, 560, 192),
            Wire(464, 48, 560, 48),
            Wire(464, 48, 464, 80),
        ],
        flags=[
            Flag(80, 160, "vin"),  # R1.pin2 only
            Flag(464, 160, "0"),  # R3.pin2 only
            # internal_a and internal_b deliberately un-flagged.
        ],
        directives=[],
    )


# ----------------------------- All-flagged tests -----------------------------


def test_round_trip_preserves_components() -> None:
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    refs_a = {c.ref for c in original.components}
    refs_b = {c.ref for c in parsed.components}
    assert refs_a == refs_b
    for ref in refs_a:
        a = original.component_by_ref(ref)
        b = parsed.component_by_ref(ref)
        assert (a.symbol, a.value, a.x, a.y, a.orientation) == (
            b.symbol,
            b.value,
            b.x,
            b.y,
            b.orientation,
        )


def test_round_trip_preserves_pin_connectivity() -> None:
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    for ref in {c.ref for c in original.components}:
        assert parsed.component_by_ref(ref).pins == original.component_by_ref(ref).pins


def test_round_trip_preserves_wires() -> None:
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    assert {(w.x1, w.y1, w.x2, w.y2) for w in original.wires} == {
        (w.x1, w.y1, w.x2, w.y2) for w in parsed.wires
    }


def test_round_trip_preserves_flags() -> None:
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    assert {(f.x, f.y, f.net) for f in original.flags} == {(f.x, f.y, f.net) for f in parsed.flags}


def test_round_trip_preserves_directives() -> None:
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    assert parsed.directives == original.directives


def test_round_trip_preserves_net_names() -> None:
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    assert {n.name for n in original.nets} == {n.name for n in parsed.nets}


# ------------------- Connectivity-isomorphism test ---------------------


def _connectivity_signature(s: Schematic) -> dict[str, frozenset[tuple[str, str]]]:
    """For each net, the frozenset of (component_ref, pin_name) tuples on it."""
    sig: dict[str, set[tuple[str, str]]] = {}
    for c in s.components:
        for pin_name, net_name in c.pins.items():
            sig.setdefault(net_name, set()).add((c.ref, pin_name))
    return {k: frozenset(v) for k, v in sig.items()}


def test_round_trip_with_unflagged_nets_preserves_connectivity_isomorphism() -> None:
    """Net names may be renamed by the parser; topology must still match."""
    original = _three_resistor_with_unflagged_internal_net()
    parsed = parse_asc_text(emit_asc(original))

    sig_a = _connectivity_signature(original)
    sig_b = _connectivity_signature(parsed)

    # Same multiset of net signatures (frozensets of (ref, pin) tuples)
    # implies a bijection exists by construction. Sort by canonicalized
    # tuple-of-tuples since frozenset's `<` is subset, not lex order.
    multiset_a = sorted(tuple(sorted(s)) for s in sig_a.values())
    multiset_b = sorted(tuple(sorted(s)) for s in sig_b.values())
    assert multiset_a == multiset_b


# -------------------- Lossy-property documentation tests --------------------


def test_round_trip_drops_is_power_flag() -> None:
    original = _flagged_two_resistor_schematic()
    for n in original.nets:
        if n.name == "vin":
            n.is_power = True
    parsed = parse_asc_text(emit_asc(original))
    parsed_vin = next(n for n in parsed.nets if n.name == "vin")
    assert parsed_vin.is_power is False  # documented loss; emitter has no convention


def test_round_trip_drops_standard_spice_prefix() -> None:
    """Standard prefixes (R/C/L/V/I/D/Q/M) are not written by the emitter."""
    original = _flagged_two_resistor_schematic()
    parsed = parse_asc_text(emit_asc(original))
    r1_parsed = parsed.component_by_ref("R1")
    assert r1_parsed.spice_prefix is None  # documented loss


def test_round_trip_preserves_nonstandard_spice_prefix() -> None:
    """Non-standard prefixes (e.g. 'B', 'E') ARE written and round-trip."""
    original = _flagged_two_resistor_schematic()
    original.component_by_ref("R1").spice_prefix = "B"
    parsed = parse_asc_text(emit_asc(original))
    assert parsed.component_by_ref("R1").spice_prefix == "B"


PULSE = Path(__file__).parents[1] / "fixtures/medium/3bute-pulse.net"
PORTS = {"RBUF", "COLLECTOR", "VCC", "FIVE", "0"}


@pytest.mark.parametrize("placer", ["hola", "naive"])
@pytest.mark.parametrize("rails", ["clustered", "global", "scattered"])
def test_pulse_shaper_render(placer: str, rails: RailMode, tmp_path: Path) -> None:
    source = parse_spice_file(PULSE)
    path = tmp_path / f"{placer}.asc"
    write_asc(get_placer(placer, rails=rails).place(source), path, source=source)
    actual = parse_asc_file(path)
    before, after = _connectivity_signature(source), _connectivity_signature(actual)
    assert set(after.values()) == set(before.values())
    assert {flag.net for flag in actual.flags} >= PORTS
    assert {port: after[port] for port in PORTS} == {port: before[port] for port in PORTS}
    assert actual.directives == source.directives
    assert {(c.ref, c.symbol, c.value, c.spice_model) for c in actual.components} == {
        (c.ref, c.symbol, c.value, c.spice_model) for c in source.components
    }


@pytest.mark.parametrize("fault", ["cut", "bridge", "baseline"])
def test_emitter_rejects_changed_pulse_connectivity(fault: str, tmp_path: Path) -> None:
    source = parse_spice_file(PULSE)
    if fault == "baseline":
        # Recheck the original HOLA geometry against the source pin assignments.
        placed = parse_asc_file(PULSE.with_name("3bute-pulse-shorted.asc"))
        placed.nets = source.nets
        for c in placed.components:
            c.pins = source.component_by_ref(c.ref).pins
    else:
        placed = get_placer("naive").place(source)
        if fault == "cut":
            resistor = placed.component_by_ref("R330")
            assert resistor.x is not None and resistor.y is not None
            pin = absolute_pin_position((resistor.x, resistor.y), "res", "1", resistor.orientation)
            placed.wires = [w for w in placed.wires if pin not in ((w.x1, w.y1), (w.x2, w.y2))]
        else:
            q = placed.component_by_ref("Q341")
            assert q.x is not None and q.y is not None
            collector, emitter = (
                absolute_pin_position((q.x, q.y), q.symbol, pin, q.orientation)
                for pin in ("C", "E")
            )
            placed.wires.append(Wire(*collector, *emitter))
    path = tmp_path / "output.asc"
    path.write_text("previous drawing")
    with pytest.raises(ValidationError, match=r"RBUF|COLLECTOR|EMITTER"):
        write_asc(placed, path)
    assert path.read_text() == "previous drawing"


@pytest.mark.parametrize("placer", ["auto", "naive"])
def test_pulse_layout_hints_follow_the_two_input_paths(placer: str) -> None:
    source = parse_spice_file(PULSE)
    hints = build_hints_from_patterns(source)
    assert [m.pattern_name for m in hints["_matches"]] == ["pnp_pulse_shaper"]
    placed = get_placer(placer).place(source, hints=hints)
    actual = parse_asc_text(emit_asc(placed))
    assert _connectivity_signature(source) == _connectivity_signature(actual)
    c, r, q = (actual.component_by_ref(ref) for ref in ("C310", "R331", "Q341"))
    assert c.x is not None and r.x is not None and q.x is not None
    assert c.x < r.x < q.x
    assert c.y == r.y
    assert c.orientation == r.orientation == "R270"
    assert q.y is not None
    collector = absolute_pin_position((q.x, q.y), q.symbol, "C", q.orientation)
    labels = {flag.net: flag for flag in actual.flags}
    assert labels["COLLECTOR"].x > collector[0]
    assert labels["RBUF"].x < c.x


def test_repeated_pulse_layouts_have_separate_space() -> None:
    (match,) = build_hints_from_patterns(parse_spice_file(PULSE))["_matches"]
    second = replace(match, role_to_ref={k: v + "b" for k, v in match.role_to_ref.items()})
    positions = matches_to_pinned_hints([match, second])
    assert max(positions[ref][0] for ref in match.role_to_ref.values()) < min(
        positions[ref][0] for ref in second.role_to_ref.values()
    )


@pytest.mark.parametrize("placer", ["hola", "naive"])
def test_pulse_signal_labels_clear_symbol_bodies(placer: str) -> None:
    from wirewright.symbols.builtin import symbol_geometry

    placed = get_placer(placer).place(parse_spice_file(PULSE))
    for c in placed.components:
        assert c.x is not None and c.y is not None
        left, top, right, bottom = symbol_geometry(c.symbol).bbox
        for f in placed.flags:
            assert not (c.x + left <= f.x <= c.x + right and c.y + top <= f.y <= c.y + bottom)


def test_directives_clear_the_ground_symbol() -> None:
    placed = get_placer("hola").place(parse_spice_file(PULSE))
    first = next(line for line in emit_asc(placed).splitlines() if line.startswith("TEXT "))
    assert int(first.split()[2]) >= max(f.y for f in placed.flags) + 32


def test_hola_keeps_wires_out_of_q341_text_windows() -> None:
    placed = get_placer("hola").place(parse_spice_file(PULSE))
    q = placed.component_by_ref("Q341")
    assert q.x is not None and q.y is not None
    # The native PNP symbol places its reference and value at offsets (84,32) and (84,68).
    for dy, length in [(32, 4), (68, 6)]:
        left, right = q.x + 84, q.x + 84 + 12 * length
        assert not any(
            min(w.x1, w.x2) <= right
            and max(w.x1, w.x2) >= left
            and min(w.y1, w.y2) <= q.y + dy <= max(w.y1, w.y2)
            for w in placed.wires
        )


def test_pulse_bjt_overrides_the_native_symbol_default_model() -> None:
    placed = get_placer("naive").place(parse_spice_file(PULSE))
    asc = emit_asc(placed)
    attrs = asc.split("SYMATTR InstName Q341\n", 1)[1].split("SYMBOL ", 1)[0]
    assert attrs.splitlines() == ["SYMATTR Value 2N3906"]
    assert parse_asc_text(asc).component_by_ref("Q341").spice_model == "2N3906"


def test_render_checks_ports_against_input_even_if_placer_omits_one(tmp_path: Path) -> None:
    source = parse_spice_file(PULSE)
    placed = get_placer("naive").place(source)
    placed.flags = [f for f in placed.flags if f.net != "FIVE"]
    with pytest.raises(ValidationError, match="FIVE"):
        write_asc(placed, tmp_path / "bad.asc", source=source)
