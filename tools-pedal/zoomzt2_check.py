#!/usr/bin/env python3
"""zoomzt2_check.py - is your zoom-zt2 clone patched? Offline: it opens no MIDI
port and needs no pedal.

The tools in tools-pedal/ use mungewell's zoom-zt2 (the `zoom-zt2/` clone in
the repo root) for the pedal's file listing and file checks. Two fixes are
needed in that clone, and a fresh `git clone` has neither until you apply
them (README, "Getting started"):

  1. The file listing (pull request 112 upstream). `file_wild()` read one
     byte past the 12-byte filename slot. With a 12-character name, such as
     FLST_SEQ.ZT2, and a non-zero flag byte after it, it returned nothing,
     and a backup's walk of the pedal's files silently stopped there.
  2. Unexpected MIDI messages (tools-pedal/patches/zoom-zt2-receive-sysex.patch).
     The pedal sometimes sends a message that is not SysEx in the middle of
     a file check. Unpatched, `file_check()` crashes on it and a backup dies
     mid-walk with the pedal's file session still open. Patched, it skips
     such messages, and fails loudly after 16 in a row that are not SysEx.
     It has no timeout: like every read in zoom-zt2, it still waits for
     ever if the pedal sends nothing at all.

Run it after cloning zoom-zt2, after applying the fixes, and after any
`git pull` in that clone:
    .venv/bin/python3 tools-pedal/zoomzt2_check.py
It ends with "zoomzt2_check: PASS" when both fixes are in. Exit 0 = both in,
1 = at least one is missing (it says which, and how to apply it). The PASS
path is run against a patched clone by the repository's build check; the
FAIL messages have been checked by reading the code, not yet by a run
against an unpatched clone.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "zoom-zt2"))

import mido      # noqa: E402
import zoomzt2   # noqa: E402


# Fix 1: the 12-byte filename slot

def listing_entry(name, flag):
    """A wildcard-listing reply: bytes 14 to 25 are the 12-byte name slot
    (null-padded, never null-terminated when full), 26 is the flag byte."""
    data = bytearray([0x52, 0x00, 0x6E, 0x60, 0x04, 0x25, 0x00, 0x00,
                      0x17, 0x00, 0x00, 0x00, 0x00, 0x00])
    data += name.encode("ascii").ljust(12, b"\x00")
    data.append(flag)
    data += bytes(10)
    return mido.Message("sysex", data=data)


LISTING_CASES = [
    ("COMP.ZD2", 0x00, "short name, zero flag"),
    ("COMP.ZD2", 0x70, "short name, non-zero flag"),
    ("7HEVN_LT.ZD2", 0x00, "12-character name, zero flag"),
    ("7HEVN_LT.ZD2", 0x70, "12-character name, non-zero flag (the defect)"),
    ("FLST_SEQ.ZT2", 0x7F, "the effect list itself, non-zero flag"),
]


def check_listing():
    pedal = zoomzt2.zoomzt2()
    failures = []
    for name, flag, why in LISTING_CASES:
        pedal.filename = (lambda packet, pattern,
                          _m=listing_entry(name, flag): _m)
        got = pedal.file_wild(True)
        ok = got == name
        print(f"  {'ok  ' if ok else 'FAIL'}  {name:13} flag 0x{flag:02x}  "
              f"-> {got!r}  ({why})")
        if not ok:
            failures.append(name)
    return not failures


# Fix 2: non-SysEx messages during a file check

class FakeIn:
    def __init__(self, msgs):
        self.msgs = list(msgs)

    def receive(self):
        if not self.msgs:
            raise IOError("the fake pedal has nothing more to send")
        return self.msgs.pop(0)


class FakeOut:
    def send(self, msg):
        pass


def sx(*data):
    return mido.Message("sysex", data=list(data))


JUNK = mido.Message("program_change", program=1)
FILENAME_ACK = sx(0x52, 0x00, 0x6E, 0x60, 0x25, 0x00, 0x00)
PRESENT = sx(0x52, 0x00, 0x6E, 0x60, 0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00)
ABSENT = sx(0x52, 0x00, 0x6E, 0x60, 0x05, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01)
CLOSE_ACK = sx(0x52, 0x00, 0x6E, 0x60, 0x27)


def pedal_with(msgs):
    p = zoomzt2.zoomzt2()
    p.inport = FakeIn(msgs)
    p.outport = FakeOut()
    return p


def check_receive():
    if not hasattr(zoomzt2.zoomzt2, "receive_sysex"):
        print("  FAIL  zoomzt2 has no receive_sysex(): the patch is not "
              "applied")
        return False
    ok = True

    def case(label, fn):
        nonlocal ok
        try:
            good = fn()
        except Exception as e:     # an unpatched path crashes here
            good = False
            label += f" ({type(e).__name__}: {e})"
        print(f"  {'ok  ' if good else 'FAIL'}  {label}")
        ok &= bool(good)

    case("a file check skips non-SysEx messages (file present)",
         lambda: pedal_with([JUNK, FILENAME_ACK, JUNK, JUNK, PRESENT, JUNK,
                             CLOSE_ACK]).file_check("XXGAIN.ZD2") is True)
    case("... and still reads a file as absent",
         lambda: pedal_with([FILENAME_ACK, JUNK, ABSENT, CLOSE_ACK])
         .file_check("NOPE.ZD2") is False)

    def all_junk():
        try:
            pedal_with([JUNK] * 32).file_check("X.ZD2")
        except IOError:
            return True
        return False
    case("only non-SysEx messages: it fails loudly instead of guessing",
         all_junk)
    return ok


def main():
    print("1. the file listing (pull request 112)")
    listing_ok = check_listing()
    print("2. non-SysEx messages during a file check "
          "(patches/zoom-zt2-receive-sysex.patch)")
    receive_ok = check_receive()
    print()
    if listing_ok and receive_ok:
        print("zoomzt2_check: PASS - both fixes are in your zoom-zt2 clone")
        return 0
    print("zoomzt2_check: FAIL - apply what is missing, from the repo root:")
    if not listing_ok:
        print("  git -C zoom-zt2 fetch origin pull/112/head")
        print("  git -C zoom-zt2 cherry-pick -n FETCH_HEAD")
    if not receive_ok:
        print("  git -C zoom-zt2 apply --ignore-whitespace "
              "../tools-pedal/patches/zoom-zt2-receive-sysex.patch")
    print("  then run this check again.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
