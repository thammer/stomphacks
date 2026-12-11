#!/usr/bin/env python3
"""Find the TI C6000 code generation tools (CGT) install root.

The root is the directory that holds `bin/cl6x` (the compiler driver; also
asm6x, lnk6x and dis6x). zd2_make_effect.py asks this module for it and hands
the same root to build_zd2_from_asm.sh, so both steps use the same TI tools.

Resolution order (first hit wins):

  1. The ZOOM_TI_CGT environment variable, used as given, even when the
     directory does not exist, so the build's error message names the path
     you asked for. This is the override for an unusual install.
  2. A probe of the platform's standard install locations, newest version
     first. A candidate counts only when `bin/cl6x` (Windows:
     `bin/cl6x.exe`) exists in it.
       macOS:   /Applications/ti/ti-cgt-c6000_*
       Linux:   /opt/ti/ti-cgt-c6000_*, then $HOME/ti/ti-cgt-c6000_*
       Windows: C:/programs/ti-cgt-c6000_*, then C:/ti/ti-cgt-c6000_*
     The version is the dotted number after `ti-cgt-c6000_`, with a
     trailing `.LTS` stripped, compared as numbers (so 8.5.0 beats 8.3.15
     and 8.10.0 beats 8.5.0). A directory whose suffix is not such a number
     is ignored. Nothing outside these lists is ever guessed.
  3. /Applications/ti/ti-cgt-c6000_8.5.0.LTS, the macOS 8.5.0 path, so a
     machine with no install gets an error message that names a real
     install path.

So a standard install needs no environment variable. With two installs side
by side the newest wins; set ZOOM_TI_CGT to pick another one.

No MIDI, no pedal, no network.

Usage:
  .venv/bin/python3 tools/ti_cgt_root.py --show       # the root it finds
  .venv/bin/python3 tools/ti_cgt_root.py --selftest   # ends TI CGT ROOT SELFTEST PASS
"""

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Callable, List, Mapping, Optional, Tuple

ENV_VAR = "ZOOM_TI_CGT"
DIR_PREFIX = "ti-cgt-c6000_"
DEFAULT_ROOT = "/Applications/ti/ti-cgt-c6000_8.5.0.LTS"

_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)(?:\.LTS)?$")


def _platform_kind(platform: str) -> str:
    """'darwin', 'linux' or 'windows' from a sys.platform-style string;
    '' for anything else (then nothing is probed)."""
    if platform == "darwin":
        return "darwin"
    if platform.startswith("linux"):
        return "linux"
    if platform in ("win32", "cygwin", "msys") or platform.startswith("win"):
        return "windows"
    return ""


def standard_bases(platform: str, variables: Mapping[str, str]) -> List[str]:
    """The directories whose `ti-cgt-c6000_*` children are probed, in
    order, for one platform. The fixed lists of the module docstring."""
    kind = _platform_kind(platform)
    if kind == "darwin":
        return ["/Applications/ti"]
    if kind == "linux":
        bases = ["/opt/ti"]
        home = variables.get("HOME")
        if home:
            bases.append(os.path.join(home, "ti"))
        return bases
    if kind == "windows":
        return ["C:/programs", "C:/ti"]
    return []


def _version_tuple(name: str) -> Optional[Tuple[int, ...]]:
    """(8, 5, 0) for 'ti-cgt-c6000_8.5.0.LTS'; None when the name is not a
    CGT directory with a numeric version."""
    if not name.startswith(DIR_PREFIX):
        return None
    m = _VERSION_RE.match(name[len(DIR_PREFIX):])
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split("."))


def ti_cgt_version(root) -> Optional[str]:
    """The version string of a CGT root, from its directory name:
    '8.5.0.LTS' for .../ti-cgt-c6000_8.5.0.LTS, '8.3.15' for
    .../ti-cgt-c6000_8.3.15. None when the name does not follow the
    pattern (an override pointing somewhere else)."""
    name = Path(str(root)).name
    if _version_tuple(name) is None:
        return None
    return name[len(DIR_PREFIX):]


def _cl6x_name(platform: str) -> str:
    return "cl6x.exe" if _platform_kind(platform) == "windows" else "cl6x"


def find_candidates(bases: List[str], platform: str,
                    exists: Callable[[str], bool] = os.path.isfile,
                    listdir: Callable[[str], List[str]] = os.listdir
                    ) -> List[Path]:
    """Every valid root under `bases`, newest version first (ties keep the
    order of `bases`). Valid = a numeric-version CGT directory name AND
    bin/cl6x (bin/cl6x.exe on Windows) present."""
    found = []  # (version, base index, path)
    cl6x = _cl6x_name(platform)
    for i, base in enumerate(bases):
        try:
            names = listdir(base)
        except OSError:
            continue
        for name in names:
            ver = _version_tuple(name)
            if ver is None:
                continue
            root = os.path.join(base, name)
            if exists(os.path.join(root, "bin", cl6x)):
                found.append((ver, i, root))
    found.sort(key=lambda t: (tuple(-v for v in t[0]), t[1]))
    return [Path(r) for _, _, r in found]


def ti_cgt_root(variables: Optional[Mapping[str, str]] = None,
                platform: Optional[str] = None,
                probe: Optional[List[str]] = None) -> Path:
    """The TI C6000 CGT install root (see the module docstring for the
    order). `variables` (the environment variables to read, never written)
    defaults to os.environ, `platform` to sys.platform; `probe` replaces the
    platform's standard base directories (the selftest uses it; callers
    leave it None)."""
    variables = os.environ if variables is None else variables
    platform = sys.platform if platform is None else platform
    override = variables.get(ENV_VAR)
    if override:
        return Path(override)
    bases = (standard_bases(platform, variables) if probe is None
             else list(probe))
    cands = find_candidates(bases, platform)
    if cands:
        return cands[0]
    return Path(DEFAULT_ROOT)


# --------------------------------------------------------------------------
# selftest
# --------------------------------------------------------------------------

def _fake_root(base: Path, name: str, exe: str = "cl6x") -> Path:
    root = base / name
    (root / "bin").mkdir(parents=True)
    (root / "bin" / exe).write_text("")
    return root


def selftest() -> int:
    failures = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        print("  %s  %s%s" % ("OK  " if ok else "FAIL", label,
                             (" - " + detail) if detail and not ok else ""))
        if not ok:
            failures.append(label)

    print("ti_cgt_root selftest")
    with tempfile.TemporaryDirectory(prefix="ti-cgt-root-") as tmp:
        t = Path(tmp)
        empty = {}

        # The platform lists themselves.
        check("macOS probes /Applications/ti only",
              standard_bases("darwin", empty) == ["/Applications/ti"])
        check("Linux probes /opt/ti then $HOME/ti",
              standard_bases("linux", {"HOME": "/home/u"})
              == ["/opt/ti", os.path.join("/home/u", "ti")])
        check("Linux without HOME probes /opt/ti only",
              standard_bases("linux", empty) == ["/opt/ti"])
        check("Windows probes C:/programs then C:/ti",
              standard_bases("win32", empty) == ["C:/programs", "C:/ti"])
        check("an unknown platform probes nothing",
              standard_bases("sunos5", empty) == [])

        # macOS: newest first, 8.5.0 beats 8.3.15.
        mac = t / "Applications" / "ti"
        _fake_root(mac, "ti-cgt-c6000_8.3.15")
        r850 = _fake_root(mac, "ti-cgt-c6000_8.5.0.LTS")
        got = ti_cgt_root(variables=empty, platform="darwin", probe=[str(mac)])
        check("macOS: 8.5.0.LTS beats 8.3.15", got == r850, str(got))

        # Numeric, not string, ordering: 8.10.0 beats 8.5.0.
        r8100 = _fake_root(mac, "ti-cgt-c6000_8.10.0")
        got = ti_cgt_root(variables=empty, platform="darwin", probe=[str(mac)])
        check("newest first by number: 8.10.0 beats 8.5.0", got == r8100,
              str(got))
        cands = find_candidates([str(mac)], "darwin")
        check("candidates ordered 8.10.0, 8.5.0.LTS, 8.3.15",
              [c.name for c in cands] == ["ti-cgt-c6000_8.10.0",
                                          "ti-cgt-c6000_8.5.0.LTS",
                                          "ti-cgt-c6000_8.3.15"],
              repr([c.name for c in cands]))

        # A directory without bin/cl6x does not count, however new.
        (mac / "ti-cgt-c6000_9.0.0" / "bin").mkdir(parents=True)
        got = ti_cgt_root(variables=empty, platform="darwin", probe=[str(mac)])
        check("a root without bin/cl6x is skipped", got == r8100, str(got))
        # Nor does a name that is not a numeric version.
        _fake_root(mac, "ti-cgt-c6000_latest")
        _fake_root(mac, "ti-cgt-arm_99.0.0")
        got = ti_cgt_root(variables=empty, platform="darwin", probe=[str(mac)])
        check("non-numeric and non-C6000 names are ignored", got == r8100,
              str(got))

        # Linux: /opt/ti and $HOME/ti; the newest across both wins.
        opt = t / "opt" / "ti"
        home = t / "home" / "u"
        r8315 = _fake_root(opt, "ti-cgt-c6000_8.3.15")
        got = ti_cgt_root(variables={"HOME": str(home)}, platform="linux",
                          probe=[str(opt), str(home / "ti")])
        check("Linux: /opt/ti/8.3.15 found ($HOME/ti absent)", got == r8315,
              str(got))
        rhome = _fake_root(home / "ti", "ti-cgt-c6000_8.5.0.LTS")
        got = ti_cgt_root(variables={"HOME": str(home)}, platform="linux",
                          probe=[str(opt), str(home / "ti")])
        check("Linux: a newer $HOME/ti install beats /opt/ti", got == rhome,
              str(got))
        _fake_root(home / "ti", "ti-cgt-c6000_8.3.15")
        cands = find_candidates([str(opt), str(home / "ti")], "linux")
        check("Linux: equal versions keep the base order (/opt/ti first)",
              len(cands) == 3 and cands[1] == r8315, repr(cands))

        # Windows: needs cl6x.exe; a bare cl6x does not count there.
        progs = t / "programs"
        cti = t / "ti"
        _fake_root(progs, "ti-cgt-c6000_8.5.0.LTS", exe="cl6x")
        got = ti_cgt_root(variables=empty, platform="win32",
                          probe=[str(progs), str(cti)])
        check("Windows: a root with cl6x but no cl6x.exe is skipped",
              got == Path(DEFAULT_ROOT), str(got))
        rwin = _fake_root(cti, "ti-cgt-c6000_8.3.15", exe="cl6x.exe")
        got = ti_cgt_root(variables=empty, platform="win32",
                          probe=[str(progs), str(cti)])
        check("Windows: C:/ti/8.3.15 with cl6x.exe found", got == rwin,
              str(got))

        # The override wins, as given, even when it does not exist.
        missing = str(t / "no" / "such" / "cgt")
        got = ti_cgt_root(variables={ENV_VAR: missing}, platform="darwin",
                          probe=[str(mac)])
        check("ZOOM_TI_CGT wins over the probe, used as given",
              got == Path(missing), str(got))
        got = ti_cgt_root(variables={ENV_VAR: ""}, platform="darwin",
                          probe=[str(mac)])
        check("an EMPTY ZOOM_TI_CGT counts as unset", got == r8100, str(got))

        # The fallback.
        got = ti_cgt_root(variables=empty, platform="darwin",
                          probe=[str(t / "nothing-here")])
        check("nothing found: the macOS 8.5.0 path",
              got == Path(DEFAULT_ROOT), str(got))
        got = ti_cgt_root(variables=empty, platform="sunos5")
        check("unknown platform: the macOS 8.5.0 path",
              got == Path(DEFAULT_ROOT), str(got))

        # Versions.
        check("version of 8.5.0.LTS",
              ti_cgt_version(r850) == "8.5.0.LTS", repr(ti_cgt_version(r850)))
        check("version of 8.3.15",
              ti_cgt_version("/opt/ti/ti-cgt-c6000_8.3.15") == "8.3.15")
        check("version of an odd override is None",
              ti_cgt_version("/somewhere/cgt") is None)

    if failures:
        print("TI CGT ROOT SELFTEST FAIL (%d)" % len(failures))
        return 1
    print("TI CGT ROOT SELFTEST PASS")
    return 0


def show() -> int:
    root = ti_cgt_root()
    src = ("%s (override)" % ENV_VAR if os.environ.get(ENV_VAR)
           else "probe/default")
    cl6x = root / "bin" / _cl6x_name(sys.platform)
    print("TI CGT root: %s  [%s]" % (root, src))
    print("version:     %s" % (ti_cgt_version(root) or "unknown"))
    print("bin/%s:  %s" % (cl6x.name,
                           "present" if cl6x.is_file() else "MISSING"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--show", action="store_true",
                   help="print the resolved root and whether bin/cl6x exists")
    g.add_argument("--selftest", action="store_true",
                   help="run the desk selftest")
    a = ap.parse_args()
    return selftest() if a.selftest else show()


if __name__ == "__main__":
    sys.exit(main())
