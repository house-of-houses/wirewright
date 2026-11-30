"""Replay 3bute's powered voice tests with a block netlisted by LTspice."""

import argparse
from pathlib import Path

from ltspice.tests.test_complete_voice import CLI, SHEET, CompleteVoiceTests, export_circuit

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures"
PORTS = {
    "ladder": {
        "DRIVE_W": "/DRIVE_W",
        "EXT_IN": "/EXT_IN",
        "VREF": "/VREF",
        "VCC": "/VCC",
        **{n: f"/Filter/{n}" for n in ("TOPL", "TOPR", "TAIL", "FEEDBACK")},
    },
    "release": {
        "GATE_BUF": "/GATE_BUF",
        "AMP_ENV": "/Amplifier/AMP_ENV",
        "FIVE": "/FIVE",
        "VCC": "/VCC",
    },
}


def load_block(path: Path, expected: set[str]) -> list[str]:
    data = path.read_bytes()
    deck = data.decode("utf-16-le" if b"\0" in data[:16] else "utf-8-sig")
    lines = []
    found = []
    inside_model = False
    for line in deck.lstrip("\ufeff").replace("µ", "u").splitlines():
        words = line.split()
        if not words or line.startswith("*"):
            continue
        tag = words[0].lower()
        if tag == ".lib" and line.lower().endswith(
            ("/standard.dio", "/standard.bjt", "\\standard.dio", "\\standard.bjt")
        ):
            continue  # Both fixture device models are defined inline.
        if tag in {".end", ".backanno", ".op"} or line.lower() == ".param chirp=0.5":
            continue  # The voice harness supplies analysis and panel settings.
        if tag == ".subckt":
            inside_model = True
        elif tag == ".ends":
            inside_model = False
        elif not inside_model and not tag.startswith((".", "+")):
            found.append(words[0])
        lines.append(line)
    if sorted(found) != sorted(expected):
        raise ValueError(f"{path}: expected {sorted(expected)}, found {sorted(found)}")
    return lines


def replace_block(voice: str, name: str, path: Path) -> str:
    pins = next(FIXTURES.glob(f"*/3bute-{name}.pins")).read_text().split()
    devices = {pin.split(".")[0] for pin in pins}
    # KiCad exports the rheostat as a three-pin pot and both comparators as one IC.
    spice_ref = {"RV309": "XRV309", "U10": "XU10"}
    to_remove = {spice_ref.get(ref, ref) for ref in devices}
    export_refs = {"XU10B" if ref == "U10" else ref for ref in devices}
    block = load_block(path, export_refs)
    lines = []
    for line in voice.splitlines():
        words = line.split()
        if words and words[0] in to_remove:
            to_remove.remove(words[0])
            if words[0] == "XU10":
                # Reconnect the untouched A channel to its original package pins.
                ao, am, ap, vn, _, _, _, vp = words[1:-1]
                lines.append(f"XU10A {ap} {am} {ao} {vn} {vp} LM339CH")
        else:
            lines.append(line)
    if to_remove:
        raise ValueError(f"KiCad export missing {sorted(to_remove)}")
    ports = PORTS[name]
    return "\n".join(
        [
            *lines,
            f".subckt WW_{name} {' '.join(ports)}",
            *block,
            f".ends WW_{name}",
            f"XWW_{name} {' '.join(ports.values())} WW_{name}",
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ladder", type=Path, help="LTspice ladder .net export")
    parser.add_argument("release", type=Path, help="LTspice release .net export")
    args = parser.parse_args()
    voice = export_circuit(SHEET, CLI)
    for name, method in (
        ("ladder", "test_center_cutoff_service_calibration"),
        ("release", "test_unaccented_note_release_at_audio_jack"),
    ):
        for label, circuit in (
            ("KiCad", voice),
            ("LTspice", replace_block(voice, name, getattr(args, name))),
        ):
            test = CompleteVoiceTests(method)
            test.circuit = circuit
            getattr(test, method)()
            print(f"{label} {name}: {method} passed", flush=True)


if __name__ == "__main__":
    main()
