#!/usr/bin/env python3
"""load_limit.py - the per-effect LOAD LIMIT, checked by the build and by the
installer. Pedal-safe: reads local files only, no MIDI, no network.

WHY: an effect whose LOADED IMAGE is 80,512 bytes loads and runs on an
MS-70CDR+ (firmware 1.20); one of 81,448 bytes FREEZES the pedal when a patch
with it is loaded (a full freeze, recovered only by a power-cycle). The limit
is on the TOTAL of the loaded sections (moving data from .const to .text does
not help), it does not depend on which effect it is, it is NOT the ZD2 file
size, and it is PER EFFECT (several such effects in one patch all run).
Storage is not the limit. The MS-50G+, the MS-60B+ and the MS-80IR+ have
not been measured this way and are assumed to share the limit.

WHAT: "loaded image" = the sum of the ELF's SHF_ALLOC sections with a
non-zero size (.text + .const for these builds). A built ZD2 carries the same
ELF as its DATA section, so a finished effect FILE is measured with exactly
the same definition.

THE GATES: tools/zd2_make_effect.py refuses a build above LOAD_LIMIT_BYTES,
and tools-pedal/pedal_diy.py refuses to install (or writetest) a file above
it, and a file it cannot measure. A freeze is recoverable, so this is a
convenience gate at the desk, not an anti-bricking gate.

Usage (measure any linked ELF, or a finished ZD2):
    .venv/bin/python3 tools/load_limit.py effects/gain/build/XXGAIN.ZD2
    .venv/bin/python3 tools/load_limit.py --selftest
Exit 0 = every file at or under the limit (or the selftest passed); 1 = one
is over it or cannot be measured (or the selftest failed).
"""
import io
import struct
import sys
from pathlib import Path
from typing import BinaryIO, Dict, Optional, Tuple

# The hardware-measured edge: 80,512 B runs, 81,448 B freezes (MS-70CDR+,
# firmware 1.20). Change only on a new hardware result.
LOAD_LIMIT_BYTES = 80512

SHF_ALLOC = 0x2

# The ZD2 container frame: tagged sections (4-byte tag + uint32le length +
# payload) from offset 128 up to a 16-byte trailer. The DSP ELF is the
# payload of the one DATA section.
ZD2_MAGIC = b"ZDLF"
ZD2_SECTIONS_START = 128
ZD2_TRAILER_LEN = 16


class LoadLimitError(Exception):
    """The loaded image exceeds LOAD_LIMIT_BYTES."""


class LoadLimitUnmeasurable(Exception):
    """The loaded image of a ZD2 could not be measured: not a ZD2 container,
    no (or more than one) DATA section, a DATA payload that is not a parseable
    ELF, or no loaded section at all. A gate that cannot measure must REFUSE,
    never assume the file is small."""


def _alloc_sections_stream(f: BinaryIO) -> Dict[str, int]:
    """name -> sh_size of every SHF_ALLOC section with a non-zero size. A
    repeated section name gets a '#n' suffix instead of overwriting the
    first, so the total can never undercount."""
    from elftools.elf.elffile import ELFFile
    elf = ELFFile(f)
    out: Dict[str, int] = {}
    for s in elf.iter_sections():
        if (s["sh_flags"] & SHF_ALLOC) and s["sh_size"]:
            key, n = s.name, 2
            while key in out:
                key, n = f"{s.name}#{n}", n + 1
            out[key] = int(s["sh_size"])
    return out


def alloc_sections(elf_path: Path) -> Dict[str, int]:
    """Name -> size of every loaded (SHF_ALLOC, non-empty) section."""
    with open(str(elf_path), "rb") as f:
        return _alloc_sections_stream(f)


def zd2_data_blob(zd2: bytes) -> bytes:
    """The DATA section payload (the DSP ELF) of a ZD2 container, or raise
    LoadLimitUnmeasurable. The tagged sections must tile the file exactly to
    the trailer and hold exactly ONE DATA section."""
    if len(zd2) < ZD2_SECTIONS_START + ZD2_TRAILER_LEN or zd2[:4] != ZD2_MAGIC:
        raise LoadLimitUnmeasurable(
            "not a ZD2 container (bad magic or shorter than header + "
            "trailer)")
    end = len(zd2) - ZD2_TRAILER_LEN
    off = ZD2_SECTIONS_START
    blobs = []
    while off + 8 <= end:
        tag = zd2[off:off + 4]
        if not tag.isalnum():
            raise LoadLimitUnmeasurable(
                f"the section walk hit a non-tag at offset {off}")
        ln = struct.unpack_from("<I", zd2, off + 4)[0]
        if off + 8 + ln > end:
            raise LoadLimitUnmeasurable(
                f"section {tag.decode('ascii', 'replace')} at offset {off} "
                f"runs past the trailer")
        if tag == b"DATA":
            blobs.append(zd2[off + 8:off + 8 + ln])
        off += 8 + ln
    if off != end:
        raise LoadLimitUnmeasurable(
            f"the sections end at offset {off} but the trailer starts at "
            f"{end}; the container does not tile the file")
    if len(blobs) != 1:
        raise LoadLimitUnmeasurable(
            f"{len(blobs)} DATA sections in the container (need exactly one)")
    return blobs[0]


def zd2_alloc_sections(zd2: bytes) -> Dict[str, int]:
    """alloc_sections() for the DSP ELF inside a ZD2 container, or raise
    LoadLimitUnmeasurable. Same definition, same numbers as the build's .out."""
    blob = zd2_data_blob(zd2)
    if blob[:4] != b"\x7fELF":
        raise LoadLimitUnmeasurable(
            "the DATA section is not an ELF image (no \\x7fELF magic)")
    try:
        secs = _alloc_sections_stream(io.BytesIO(blob))
    except ImportError as e:
        raise LoadLimitUnmeasurable(
            f"pyelftools is not importable in this interpreter ({e}); use "
            f"the repo's .venv")
    except Exception as e:   # any parse failure means: cannot measure
        raise LoadLimitUnmeasurable(
            f"the DATA ELF does not parse ({type(e).__name__}: {e})")
    if not secs:
        raise LoadLimitUnmeasurable(
            "the DATA ELF has no loaded (SHF_ALLOC, non-empty) section")
    return secs


def loaded_image_bytes(sections: Dict[str, int]) -> int:
    return sum(int(v) for v in sections.values())


def describe(sections: Dict[str, int]) -> str:
    total = loaded_image_bytes(sections)
    parts = ", ".join(f"{n} {v:,} B" for n, v in sorted(sections.items(),
                                                       key=lambda kv: -kv[1]))
    return f"{total:,} B loaded ({parts})"


def check(sections: Dict[str, int], where: str = "built ELF",
          limit: int = LOAD_LIMIT_BYTES) -> str:
    """Return the report line, or raise LoadLimitError."""
    total = loaded_image_bytes(sections)
    headroom = limit - total
    if total > limit:
        raise LoadLimitError(
            f"{where}: {describe(sections)} exceeds the per-effect LOAD "
            f"limit of {limit:,} B by {-headroom:,} B. An image this size "
            f"FREEZES the pedal when a patch with it is loaded. Shrink the "
            f"image (tables in .const count too).")
    note = ""
    if headroom < 1024:
        note = (f" - WARNING: only {headroom:,} B of headroom; this image is "
                f"close to the size that freezes the pedal")
    return (f"load limit: {describe(sections)} <= {limit:,} B "
            f"(headroom {headroom:,} B){note}")


def check_elf(elf_path: Path,
              where: Optional[str] = None) -> Tuple[str, Dict[str, int]]:
    secs = alloc_sections(Path(elf_path))
    return check(secs, where or str(elf_path)), secs


def check_zd2(zd2_path: Path,
              where: Optional[str] = None) -> Tuple[str, Dict[str, int]]:
    """check_elf() for a finished ZD2 file. Raises LoadLimitError (over the
    limit) or LoadLimitUnmeasurable (cannot measure)."""
    secs = zd2_alloc_sections(Path(zd2_path).read_bytes())
    return check(secs, where or str(zd2_path)), secs


def selftest() -> int:
    """Prove the gate bites where the hardware says it must. Needs no
    compiler and no pedal; the ZD2 checks use the gain build when it exists."""
    fails = []

    def ok(cond, label):
        print(f"  {'OK  ' if cond else 'FAIL'} {label}")
        if not cond:
            fails.append(label)

    line = check({".text": 13568, ".const": 66944}, where="at the limit")
    ok("<= 80,512 B" in line, "80,512 B (the largest image proven to run) "
                              "passes")
    try:
        check({".text": 960, ".const": 79553}, where="one over")
        ok(False, "80,513 B is refused")
    except LoadLimitError as e:
        ok("exceeds" in str(e) and "1 B" in str(e), "80,513 B is refused")
    try:
        check({".text": 960, ".const": 80488}, where="freezes")
        ok(False, "81,448 B (the first size that froze a pedal) is refused")
    except LoadLimitError as e:
        ok("81,448 B" in str(e), "81,448 B (the first size that froze a "
                                 "pedal) is refused")
    try:
        check({".const": 66168, ".text": 29824}, where="split")
        ok(False, "a split 95,992 B image is refused (the total counts)")
    except LoadLimitError as e:
        ok("95,992 B" in str(e), "a split 95,992 B image is refused (the "
                                 "total counts)")
    warn = check({".text": 1000, ".const": 79000}, where="tight")
    wide = check({".text": 1000, ".const": 69000}, where="wide")
    ok("WARNING" in warn and "WARNING" not in wide,
       "the headroom warning appears under 1,024 B only")

    root = Path(__file__).resolve().parents[1]
    zd2 = root / "effects" / "gain" / "build" / "XXGAIN.ZD2"
    if not zd2.is_file():
        print("  SKIP the ZD2 checks: build effects/gain first")
    else:
        good = zd2.read_bytes()
        line, secs = check_zd2(zd2)
        ok("<= 80,512 B" in line and ".text" in secs
           and 0 < loaded_image_bytes(secs) < 40000,
           f"XXGAIN.ZD2 measures {loaded_image_bytes(secs):,} B, far below "
           f"the limit")
        blob = zd2_data_blob(good)
        at = good.index(blob)

        def unmeasurable(data, label):
            try:
                zd2_alloc_sections(data)
                ok(False, label)
            except LoadLimitUnmeasurable:
                ok(True, label)

        unmeasurable(b"not a zd2 at all" * 20, "a non-ZD2 is unmeasurable")
        bad = bytearray(good)
        bad[at:at + 4] = b"XELF"
        unmeasurable(bytes(bad), "a DATA payload without ELF magic is "
                                 "unmeasurable")
        bad = bytearray(good)
        bad[at + 32:at + 36] = (len(blob) + 4096).to_bytes(4, "little")
        unmeasurable(bytes(bad), "an ELF whose section table lies past its "
                                 "end is unmeasurable")
        bad = bytearray(good)
        i = at - 8
        ok(good[i:i + 4] == b"DATA", "the DATA tag sits 8 B before the "
                                     "payload")
        bad[i:i + 4] = b"DATB"
        unmeasurable(bytes(bad), "a container with no DATA section is "
                                 "unmeasurable")

    if fails:
        print(f"load_limit selftest: FAIL - {len(fails)} check(s): {fails}")
        return 1
    print("load_limit selftest: PASS - the gate passes 80,512 B, refuses "
          "80,513 B and more, counts the total, measures a ZD2 like its ELF, "
          "and refuses to guess on a file it cannot measure")
    return 0


def main(argv) -> int:
    if len(argv) >= 2 and argv[1] == "--selftest":
        return selftest()
    if len(argv) < 2:
        print(__doc__)
        return 2
    rc = 0
    for p in argv[1:]:
        try:
            if p.upper().endswith(".ZD2"):
                line, _ = check_zd2(Path(p), where=p)
            else:
                line, _ = check_elf(Path(p), where=p)
            print(f"OK   {p}: {line}")
        except LoadLimitError as e:
            print(f"OVER {e}")
            rc = 1
        except LoadLimitUnmeasurable as e:
            print(f"UNMEASURABLE {p}: {e}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
