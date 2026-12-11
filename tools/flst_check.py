#!/usr/bin/env python3
"""flst_check.py - validate a pedal effect list (FLST_SEQ.ZT2) OFFLINE.

FLST_SEQ.ZT2 is the pedal's master effect list, the one place it finds its
effects, so a missing, truncated or malformed FLST could leave the pedal
unable to start (SAFETY.md "An invalid ZD2 file can brick your pedal too"
has what is known about the pedals lost after failed transfers). Because the
stakes of writing a bad FLST are so high, every FLST this project is about to upload
is validated HERE, on the PC, before a single byte goes to the pedal.

This tool never touches the pedal. It parses with the same grammar zoomzt2
uses (zoom-zt2/zoomzt2.py, the `ZT2` construct), so "valid here" means
"exactly what the proven tooling would produce".

What "valid" means, precisely:
  1. The file is exactly 8502 bytes (the ZT2 grammar's fixed padded size), OR
     LARGER with every byte past 8502 zero - the NATIVE size of a list this
     tooling has never rewritten (a factory-fresh MS-70CDR+ ships 12324
     bytes; the real catalogue data ends far below 8502 and everything after
     it is zero padding). A larger file with a NONZERO byte past 8502 is
     refused: the 8502-byte grammar cannot represent it without losing data.
  2. The first 8502 bytes parse with the ZT2 grammar.
  3. Rebuilding the parse result reproduces those 8502 bytes BYTE-FOR-BYTE
     (round-trip identity - proves the grammar models every byte).
  4. No file name is listed more than once, compared without regard to
     case. (On one MS-70CDR+, firmware
     1.20, a second entry for one file emptied a whole browser column until
     the list was restored.)

An entry's id may have a top byte that differs from the group section it
sits in: the section is the browser category on that pedal model, the id is
the effect's own. Such an entry is counted and printed as a note, never a
problem. zoomzt2's own list grammar ties the two together, so reading a list
with such an entry needs the group patch
(tools-pedal/patches/zoom-zt2-group.patch, checked by
tools-pedal/zoomzt2_check.py). Without the patch such a list fails check 2
or 3 and is refused; nothing is written.

Native-size preservation: grammar edits always BUILD exactly 8502 bytes, so
an edited list is padded back to the length of the list the pedal actually
held (`pad_to_native`) before it is written. An install on a factory-fresh
12324-byte pedal therefore writes 12324 bytes back - the file's size never
changes under this tooling (allocate exactly the source catalogue's size,
never a hardcoded constant).

Usage (from the repo root; never needs the pedal):
    .venv/bin/python3 tools/flst_check.py <FLST_SEQ.ZT2>
    .venv/bin/python3 tools/flst_check.py <FLST_SEQ.ZT2> --simulate-add <FILE.ZD2>
    .venv/bin/python3 tools/flst_check.py <FLST_SEQ.ZT2> --simulate-remove <NAME.ZD2>
    .venv/bin/python3 tools/flst_check.py --selftest
  Windows: .venv/Scripts/python.exe tools/flst_check.py ...

`--simulate-add` / `--simulate-remove` run the SAME catalog edit an install or
uninstall would perform, entirely offline, then validate the result and show
exactly which entries changed. Run this before any real install if you want to
see the FLST change it will make. Exit code 0 = valid, 1 = NOT valid.

The library entry points (used by tools-pedal/pedal_diy.py before an upload):
  validate_flst(data)          -> (ok, problems, entries)
  pad_to_native(new_data, native_size) -> bytes (never truncates)
  diff_entries(old, new)       -> (added, removed) entry lists
  expect_single_add(old, new, filename)    -> (ok, problems)
  expect_single_remove(old, new, filename) -> (ok, problems)
  add_section_problems(old, new, hdr_group) -> problems (the same rule as
      the installer's section check, which keeps its own copy)
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "zoom-zt2"))

import zoomzt2

FLST_SIZE = 8502   # what the ZT2 grammar Padded(8502, ...) BUILDS - the
                   # canonical size; a pedal's native file may be larger
                   # (zero-tailed), see validate_flst/pad_to_native


def grammar_has_group_patch():
    """True when this zoom-zt2 clone has the group patch
    (tools-pedal/patches/zoom-zt2-group.patch): a list entry's group comes
    from its section, and a new entry is filed by the file's header group
    byte. The patch adds zoomzt2.remove_effect_from_config()."""
    return hasattr(zoomzt2.zoomzt2, "remove_effect_from_config")


GROUP_PATCH_HINT = (
    "this zoom-zt2 clone does not have the group patch, and a list holding "
    "an entry whose id's top byte differs from its section fails this way "
    "without it. If the pedal holds such an effect: apply "
    "tools-pedal/patches/zoom-zt2-group.patch (see tools-pedal/README.md), "
    "run tools-pedal/zoomzt2_check.py, then try again")


def parse_entries(data):
    """Parse FLST bytes -> list of (group:int, filename:str, version:str,
    id:int, installed:int), in file order. Only the canonical first 8502
    bytes are parsed (a native-size list's tail is zero padding by
    definition; validate_flst proves that before anything trusts it).
    Raises on parse failure."""
    config = zoomzt2.ZT2.parse(bytes(data[:FLST_SIZE]))
    entries = []
    for group in config[1]:
        for effect in group["effects"]:
            entries.append((int(group["group"]), str(effect["effect"]),
                            str(effect["version"]), int(effect["id"]),
                            int(effect["installed"])))
    return entries


def validate_flst(data):
    """Return (ok:bool, problems:list[str], entries or None).

    The four checks in the module docstring. Fail-closed: any exception
    from the grammar is reported as a problem, never raised to the caller.
    """
    problems = []
    if len(data) < FLST_SIZE:
        problems.append("size is %d bytes, expected %d or more - a SHORTER "
                        "file cannot be a complete effect list"
                        % (len(data), FLST_SIZE))
        return False, problems, None
    if len(data) > FLST_SIZE:
        tail_nonzero = sum(1 for b in bytes(data[FLST_SIZE:]) if b)
        if tail_nonzero:
            problems.append(
                "size is %d bytes and %d byte(s) past offset %d are NONZERO "
                "- the %d-byte grammar cannot represent them, so any edit "
                "would LOSE DATA; refusing (a native-size list is accepted "
                "only when everything past %d is zero padding)"
                % (len(data), tail_nonzero, FLST_SIZE, FLST_SIZE, FLST_SIZE))
            return False, problems, None
        # Native size (e.g. the factory-fresh MS-70CDR+ 12324-byte list):
        # same catalogue, longer all-zero tail. Valid; writes preserve this
        # length (pad_to_native), never truncate it to the grammar's 8502.
    canon = bytes(data[:FLST_SIZE])
    try:
        entries = parse_entries(canon)
    except Exception as e:
        problems.append("does not parse with the ZT2 grammar: %s" % e)
        if not grammar_has_group_patch():
            problems.append(GROUP_PATCH_HINT)
        return False, problems, None
    if not entries:
        problems.append("parses but contains ZERO effect entries")
    try:
        rebuilt = zoomzt2.ZT2.build(zoomzt2.ZT2.parse(canon))
    except Exception as e:
        problems.append("parses but does not REBUILD: %s" % e)
        if not grammar_has_group_patch():
            problems.append(GROUP_PATCH_HINT)
        return False, problems, entries
    if rebuilt != canon:
        problems.append("round-trip is NOT byte-identical (parse+build "
                        "changed %d of %d bytes) - the grammar does not "
                        "fully model this file; do not upload anything "
                        "derived from it"
                        % (sum(1 for a, b in zip(rebuilt, canon) if a != b),
                           len(canon)))
        if not grammar_has_group_patch():
            problems.append(GROUP_PATCH_HINT)
    # Check 4: one file NAME listed more than once is refused. An entry
    # whose id's top byte differs from its section is NOT a problem (see
    # id_section_mismatches).
    seen = {}
    for group, name, version, eid, installed in entries or []:
        seen.setdefault(name.upper(), []).append(group)
    for name, groups in sorted(seen.items()):
        if len(groups) > 1:
            problems.append("file '%s' is listed %d times (sections %s) - "
                            "one file must have ONE entry"
                            % (name, len(groups),
                               ", ".join(str(g) for g in groups)))
    return not problems, problems, entries


def id_section_mismatches(entries):
    """The entries whose id's top byte differs from their section: a list
    of (group, filename, version, id, installed). Information only: a list
    holding such entries is valid; a caller may print the count."""
    return [e for e in entries or [] if ((e[3] >> 24) & 0xFF) != e[0]]


def pad_to_native(new_data, native_size):
    """Pad a grammar-built (8502-byte) effect list back to `native_size` -
    the length of the list the pedal actually held. The grammar always
    BUILDS exactly 8502 bytes, but a pedal this tooling has never written
    holds a larger, zero-tailed list (factory-fresh MS-70CDR+: 12324 bytes);
    writing 8502 back would silently shrink the file. That shrink is proven
    benign, but needless - preserving the source length means the file's
    size never changes under this tooling. Raises ValueError rather than
    ever truncating."""
    new_data = bytes(new_data)
    if native_size < len(new_data):
        raise ValueError(
            "refusing to truncate the effect list: computed %d bytes, "
            "native size only %d" % (len(new_data), native_size))
    return new_data + b"\x00" * (native_size - len(new_data))


def diff_entries(old_data, new_data):
    """Entry-level diff of two VALID FLSTs -> (added, removed)."""
    old = parse_entries(old_data)
    new = parse_entries(new_data)
    added = [e for e in new if e not in old]
    removed = [e for e in old if e not in new]
    return added, removed


def expect_single_add(old_data, new_data, filename):
    """Confirm new_data is old_data plus EXACTLY one entry for `filename`
    and nothing else changed. Returns (ok, problems)."""
    problems = []
    ok, val_problems, _ = validate_flst(new_data)
    if not ok:
        return False, ["new FLST is not valid: " + p for p in val_problems]
    added, removed = diff_entries(old_data, new_data)
    if removed:
        problems.append("entries REMOVED that should not be: %s"
                        % [e[1] for e in removed])
    if len(added) != 1:
        problems.append("expected exactly 1 added entry, found %d: %s"
                        % (len(added), [e[1] for e in added]))
    elif added[0][1] != filename:
        problems.append("added entry is '%s', expected '%s'"
                        % (added[0][1], filename))
    return not problems, problems


def expect_single_remove(old_data, new_data, filename):
    """Confirm new_data is old_data minus EXACTLY the entry for `filename`."""
    problems = []
    ok, val_problems, _ = validate_flst(new_data)
    if not ok:
        return False, ["new FLST is not valid: " + p for p in val_problems]
    added, removed = diff_entries(old_data, new_data)
    if added:
        problems.append("entries ADDED that should not be: %s"
                        % [e[1] for e in added])
    if len(removed) != 1:
        problems.append("expected exactly 1 removed entry, found %d: %s"
                        % (len(removed), [e[1] for e in removed]))
    elif removed[0][1] != filename:
        problems.append("removed entry is '%s', expected '%s'"
                        % (removed[0][1], filename))
    return not problems, problems


def add_section_problems(old_data, new_data, hdr_group):
    """The same rule as the installer's section check (pedal_diy.py keeps
    its own copy) for a single add: the new entry must
    sit in the section of the file's header group byte. Returns a list of
    problems (empty when it does). Without the group patch zoom-zt2 files
    the entry by the id's top byte, so the hint names the patch."""
    added = diff_entries(old_data, new_data)[0]
    if not added or added[0][0] == hdr_group:
        return []
    problems = ["the new entry sits in section %d, the file's group byte is "
                "%d" % (added[0][0], hdr_group)]
    if not grammar_has_group_patch():
        problems.append(GROUP_PATCH_HINT)
    return problems


def _report(data, label):
    ok, problems, entries = validate_flst(data)
    print("%s: %d bytes, %s" % (label, len(data),
                                "VALID" if ok else "NOT VALID"))
    if ok and len(data) > FLST_SIZE:
        print("  native-size list: the list format's fixed %d bytes + %d "
              "bytes of zeros past them (the same whatever the entry count; "
              "a write preserves this length)"
              % (FLST_SIZE, len(data) - FLST_SIZE))
    if entries is not None:
        groups = sorted(set(e[0] for e in entries))
        print("  %d effect entries in %d groups %s"
              % (len(entries), len(groups), groups))
        for g, name, _v, eid, _i in id_section_mismatches(entries):
            print("  note: '%s' id 0x%08x sits in section %d (its id's top "
                  "byte is %d; allowed)"
                  % (name, eid, g, (eid >> 24) & 0xFF))
    for p in problems:
        print("  problem: %s" % p)
    return ok


def selftest():
    """Offline checks of this file's own rules, on a small list built with
    the grammar. They hold on a zoom-zt2 clone with or without the group
    patch; the cases that depend on it say which way they ran."""
    fails = []

    def check(label, ok, detail=""):
        print("  %s  %s%s" % ("ok  " if ok else "FAIL", label,
                              (": " + str(detail)) if detail and not ok
                              else ""))
        if not ok:
            fails.append(label)

    def make(entries):
        groups = {}
        for name, eid in entries:
            groups.setdefault((eid >> 24) & 0xFF, []).append(
                dict(effect=name, version="1.00", id=eid, installed=1))
        return zoomzt2.ZT2.build(
            [dict(name="FLST_SEQ"),
             [dict(group=g, groupname=g, effects=effs)
              for g, effs in sorted(groups.items())]])

    base_entries = [("DELAY.ZD2", 0x08000010), ("CHORUS.ZD2", 0x06000020),
                    ("STOCKSFX.ZD2", 0x07000001)]
    base = make(base_entries)
    ok, problems, entries = validate_flst(base)
    check("a small built list is %d bytes and valid" % FLST_SIZE,
          len(base) == FLST_SIZE and ok and len(entries) == 3, problems)
    check("no entry of it differs from its section",
          id_section_mismatches(entries) == [])
    ok, problems, _ = validate_flst(base[:-1])
    check("a shorter file is refused",
          not ok and "SHORTER" in " ".join(problems), problems)
    native = base + bytes(3822)
    ok, problems, entries = validate_flst(native)
    check("a longer file with a zero tail is valid",
          ok and len(entries) == 3, problems)
    ok, problems, _ = validate_flst(native[:-1] + b"\x01")
    check("a longer file with a nonzero byte in the tail is refused",
          not ok and "NONZERO" in " ".join(problems), problems)
    twice = make(base_entries + [("DELAY.ZD2", 0x08000011)])
    ok, problems, _ = validate_flst(twice)
    check("a file name listed twice is refused",
          not ok and any("listed 2 times" in p for p in problems), problems)

    check("pad_to_native pads with zero bytes to the given length",
          pad_to_native(base, 12324) == native)
    try:
        pad_to_native(native, FLST_SIZE)
        truncated = True
    except ValueError:
        truncated = False
    check("pad_to_native refuses to truncate", not truncated)

    pedal = zoomzt2.zoomzt2()       # grammar helpers only; never connects
    added = pedal.add_effect(base, "NEW.ZD2", "1.00", 0x07001000)
    good, problems = expect_single_add(base, added, "NEW.ZD2")
    check("one added entry is a clean single add", good, problems)
    good, _ = expect_single_add(base, added, "OTHER.ZD2")
    check("an add under another name is not", not good)
    good, _ = expect_single_add(base, base, "NEW.ZD2")
    check("an unchanged list is not a single add", not good)
    # the section rule, as --simulate-add runs it: the entry
    # (id top byte 7) sits in section 7
    sect = diff_entries(base, added)[0][0][0]
    check("the added entry sits in section 7", sect == 7, sect)
    check("the section check passes a file whose group byte is 7",
          add_section_problems(base, added, 7) == [])
    probs = add_section_problems(base, added, 6)
    check("the section check refuses a file whose group byte is 6, naming "
          "both, and names the patch exactly when it is missing",
          probs and "sits in section 7" in probs[0]
          and "group byte is 6" in probs[0]
          and (("zoom-zt2-group.patch" in " ".join(probs))
               == (not grammar_has_group_patch())), probs)
    removed = pedal.remove_effect(added, "NEW.ZD2")
    good, problems = expect_single_remove(added, removed, "NEW.ZD2")
    check("removing it again is a clean single remove, back to the same "
          "bytes", good and removed == base, problems)
    good, _ = expect_single_remove(added, base[:0] + added, "NEW.ZD2")
    check("an unchanged list is not a single remove", not good)

    # an entry whose id's top byte (the 4th id byte, 22 bytes into its
    # record) differs from its section: DELAY.ZD2 with top byte 4 in
    # section 8
    at = base.index(b"DELAY.ZD2\x00") + 22
    odd = base[:at] + b"\x04" + base[at + 1:]
    ok, problems, entries = validate_flst(odd)
    if grammar_has_group_patch():
        check("with the group patch: a list holding an entry whose id's top "
              "byte differs from its section is valid", ok, problems)
        check("with the group patch: that entry is counted, in its section",
              [(e[0], e[1], e[3]) for e in id_section_mismatches(entries)]
              == [(8, "DELAY.ZD2", 0x04000010)],
              id_section_mismatches(entries))
    else:
        check("without the group patch: such a list is refused and the "
              "patch is named",
              not ok and "zoom-zt2-group.patch" in " ".join(problems),
              problems)

    print("selftest: FAIL (%d cases)" % len(fails) if fails
          else "selftest: PASS")
    return 1 if fails else 0


def main(argv):
    if argv and argv[0] == "--selftest":
        return selftest()
    if not argv or argv[0].startswith("-"):
        sys.exit(__doc__)
    with open(argv[0], "rb") as f:
        data = f.read()
    ok = _report(data, os.path.basename(argv[0]))

    if "--simulate-add" in argv or "--simulate-remove" in argv:
        if not ok:
            print("refusing to simulate an edit on an invalid input FLST")
            return 1
        pedal = zoomzt2.zoomzt2()   # grammar helpers only; never connects
        # Grammar edits run on the canonical first 8502 bytes; the result is
        # padded back to the input's own length - exactly what an install/
        # uninstall does, so the simulation shows the real write.
        canon = bytes(data[:FLST_SIZE])
        if "--simulate-add" in argv:
            zd2 = argv[argv.index("--simulate-add") + 1]
            new = pad_to_native(pedal.add_effect_from_filename(canon, zd2),
                                len(data))
            name = os.path.basename(zd2)
            print()
            new_ok = _report(new, "after add_effect(%s)" % name)
            good, problems = expect_single_add(data, new, name)
            added, removed = diff_entries(data, new)
            # the same rule as the installer's section check: the new entry must sit in
            # the section of the file's header group byte (offset 95)
            with open(zd2, "rb") as f:
                hdr_group = f.read(96)[95]
            if good:
                problems = add_section_problems(data, new, hdr_group)
                good = not problems
            for p in problems:
                print("  problem: %s" % p)
            for e in added:
                print("  added: group=%d %s v%s id=0x%08x installed=%d" % e)
            ok = new_ok and good
        if "--simulate-remove" in argv:
            name = os.path.basename(argv[argv.index("--simulate-remove") + 1])
            new = pad_to_native(pedal.remove_effect(canon, name), len(data))
            print()
            new_ok = _report(new, "after remove_effect(%s)" % name)
            good, problems = expect_single_remove(data, new, name)
            for p in problems:
                print("  problem: %s" % p)
            removed = diff_entries(data, new)[1]
            for e in removed:
                print("  removed: group=%d %s v%s id=0x%08x installed=%d" % e)
            ok = new_ok and good

    print()
    print("flst_check: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
