r"""
Writes the run profiles as LaTeX tables for the thesis appendix.

One table per profile in pico/profiles.py, in the order defined there. The
profiles go through Profile.from_dict, the loader the firmware itself runs,
so every default is resolved and every value in the tables is one a run
would actually use. Register values are converted to physical quantities:
the gain index to its nominal factor, ATIME/ASTEP to the integration time
per SMUX cycle and to the exposure over all cycles.

The output holds only the tables, no preamble and no section: the thesis
\input{}s it. Packages it needs: booktabs (and T1 fontenc for the
underscores in the profile names).

Usage: python tools/profiles_tex.py [output.tex]
Without an argument it writes latex/messprofile.tex.
"""

import binascii
import contextlib
import io
import subprocess
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PICO_DIR = REPO_ROOT / "pico"
OUTPUT = REPO_ROOT / "latex" / "messprofile.tex"

ILL_NAMES = {"dark": "dunkel", "nir": "NIR", "blue": "blau", "vis": "weiß"}
LED_OF_ILL = {"nir": "nir", "blue": "blue", "vis": "vis"}
GAIN_TEXT = {
    "fixed": "fest",
    "ams": "geregelt nach ams AN001051",
    "dark": "geregelt, vorhergesagt aus der Dunkelmessung",
}

COLUMNS = "@{}rlrrrrrrrrr@{}"
HEAD = (
    r"& & & \multicolumn{4}{c}{Sensor} & \multicolumn{4}{c}{LED-Phasen in ms} \\",
    r"\cmidrule(lr){4-7} \cmidrule(l){8-11}",
    r"Nr. & Beleuchtung & Duty & Gain & ATIME/ASTEP & $t_\mathrm{int}$/ms"
    r" & $t_\mathrm{bel}$/ms & Lücke & Einschw. & Verz. & Halten \\",
)


def _install_stubs() -> None:
    """Stands in for the MicroPython modules config.py imports, if absent."""
    if "machine" not in sys.modules:
        machine = types.ModuleType("machine")
        machine.unique_id = lambda: b"\x00" * 8  # type: ignore[attr-defined]
        sys.modules["machine"] = machine
    if "ubinascii" not in sys.modules:
        ubinascii = types.ModuleType("ubinascii")
        ubinascii.hexlify = binascii.hexlify  # type: ignore[attr-defined]
        sys.modules["ubinascii"] = ubinascii


def _load_firmware():
    """Imports profiles and run_profile from pico/ as the firmware does."""
    _install_stubs()
    if str(PICO_DIR) not in sys.path:
        sys.path.insert(0, str(PICO_DIR))
    # config.py reports the missing secrets.json on import; not relevant here.
    with contextlib.redirect_stdout(io.StringIO()):
        import profiles  # type: ignore[import-not-found]
        import run_profile  # type: ignore[import-not-found]

    return profiles, run_profile


def firmware_version() -> str:
    """
    The firmware version the tables describe, from git describe.

    :return: Tag and hash, or the hash alone without a tag
    :rtype: str
    """
    try:
        out = subprocess.run(
            ["git", "describe", "--tags", "--always", "--dirty"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except OSError, subprocess.CalledProcessError:
        return "unbekannt"
    return out.stdout.strip()


def _num(value: float, digits: int = 1, strip: bool = True) -> str:
    """German decimal comma; trailing zeros dropped unless strip is False."""
    text = f"{value:.{digits}f}"
    if strip and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", "{,}")


def _gain(index: int) -> str:
    return _num(0.5 * 2**index, 1) + r"$\times$"


def _duty(capture) -> str:
    if capture.ill == "dark":
        return "--"
    return _num(capture.led[LED_OF_ILL[capture.ill]] * 100, 1) + r"\,\%"


def _ms(value: int) -> str:
    return str(value) if value else "0"


def _tt(name: str) -> str:
    return r"\texttt{" + name.replace("_", r"\_") + "}"


def _legend(run_profile) -> str:
    cycles = run_profile.TCS3448_SMUX_CYCLES[run_profile.TCS3448_SMUX_MODE]
    return (
        r"$t_\mathrm{int}$: Integrationszeit je SMUX-Durchlauf,"
        rf" $t_\mathrm{{bel}}$: Belichtung über alle {cycles} Durchläufe;"
        " Gain als Nennfaktor; Duty der beleuchtenden LED"
    )


def _caption(profile, is_default: bool, legend: str | None = None) -> str:
    parts = [
        f"Messprofil {_tt(profile.name)}"
        + (" (Standardprofil)" if is_default else "")
        + f": Messintervall {profile.sample_interval_s}\\,s,"
        + f" PWM {_num(profile.pwm_hz / 1000)}\\,kHz,"
        + f" Gain {GAIN_TEXT[profile.gain_mode]}"
    ]
    if profile.gain_stages:
        stages = ", ".join(_gain(s) for s in profile.gain_stages)
        parts[0] += f" (Stufen {stages}; in der Tabelle der Startwert)"
    total = sum(c.duration_ms for c in profile.captures)
    parts.append(f"Dauer der Messungen eines Zyklus etwa {_num(total / 1000, 2)}\\,s")
    if profile.steady:
        parts.append(
            "Dauerlicht: die LED der letzten Messung bleibt zwischen den Zyklen an"
        )
    if any(c.gated for c in profile.captures):
        parts.append(
            "gated: LED vor der Integration wieder aus, gemessen wird das Nachleuchten"
        )
    if legend:
        parts.append(legend)
    return ". ".join(parts) + "."


def _row(index: int, capture, run_profile) -> str:
    ill = ILL_NAMES[capture.ill] + (" (gated)" if capture.gated else "")
    cells = (
        str(index),
        ill,
        _duty(capture),
        _gain(capture.gain),
        f"{capture.atime}/{capture.astep}",
        _num(run_profile.integration_ms(capture.atime, capture.astep), strip=False),
        _num(capture.exposure_ms, strip=False),
        _ms(capture.gap_ms),
        _ms(capture.settle_ms),
        _ms(capture.delay_ms),
        _ms(capture.on_ms),
    )
    return " & ".join(cells) + r" \\"


def table(profile, run_profile, is_default: bool, legend: bool = False) -> list[str]:
    """
    One profile as a table float.

    :param profile: A loaded Profile
    :param run_profile: The run_profile module, for integration_ms
    :param is_default: Whether it is the profile a start without one uses
    :param legend: Whether the caption explains the columns
    :return: Lines of LaTeX
    :rtype: list
    """
    label = "tab:profil-" + profile.name.replace("_", "-")
    caption = _caption(profile, is_default, _legend(run_profile) if legend else None)
    rows = [_row(i, c, run_profile) for i, c in enumerate(profile.captures, start=1)]
    return [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{4pt}",
        rf"\caption{{{caption}}}",
        rf"\label{{{label}}}",
        rf"\begin{{tabular}}{{{COLUMNS}}}",
        r"\toprule",
        *HEAD,
        r"\midrule",
        *rows,
        r"\bottomrule",
        r"\end{tabular}",
        r"\end{table}",
    ]


def render() -> str:
    """
    Every profile of pico/profiles.py as LaTeX.

    :return: The file content
    :rtype: str
    """
    profiles, run_profile = _load_firmware()
    cycles = run_profile.TCS3448_SMUX_CYCLES[run_profile.TCS3448_SMUX_MODE]
    lines = [
        "% Generated by tools/profiles_tex.py from pico/profiles.py, do not edit.",
        f"% Firmware {firmware_version()}.",
        "% Packages: booktabs. Integration time t_int per SMUX cycle,",
        f"% exposure t_bel = t_int x {cycles}"
        " SMUX cycles; gain is the nominal factor 0.5 * 2^index.",
        "",
    ]
    for i, (name, raw) in enumerate(profiles.PROFILES.items()):
        profile = run_profile.Profile.from_dict(raw, name)
        lines += table(profile, run_profile, name == profiles.DEFAULT, legend=i == 0)
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    """
    Writes the tables.

    :param argv: Command line arguments without the program name
    :return: Exit code
    :rtype: int
    """
    out = Path(argv[0]) if argv else OUTPUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
