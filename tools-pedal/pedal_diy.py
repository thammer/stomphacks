#!/usr/bin/env python3
"""pedal_diy.py - a safe, fail-closed installer for your own DIY effects.

Installs or uninstalls DIY effect binaries you built. It exists so the easy
way to install an effect is also the safe way.

The guarantees this script enforces:
  1. It only ever installs or uninstalls an effect BINARY and edits the
     on-pedal effect list. It never writes a patch or a memory slot, so it
     can never put a DIY effect into the boot patch (one of the two brick
     paths in SAFETY.md). Before an uninstall it READS the patches: it lists
     every saved patch that uses the effect, and refuses while the current
     patch uses it (select a patch without it first).
  2. The other brick path, the interrupted file transfer, is closed by
     construction. The whole job runs over ONE MIDI connection in this one
     process, and every transfer goes through file_session.py: every pedal
     receive has a timeout, and any failure triggers a clean file-session
     close before the tool exits, so a stall becomes a fast, self-unwinding
     error instead of a pedal abandoned mid-write.
  3. The new effect list is computed and VALIDATED offline before a single
     byte is written (tools/flst_check.py: it must parse, round-trip
     byte-for-byte, and differ from the current list by exactly the one
     intended entry). A malformed effect list is what the pedal's boot
     reads first, so it is caught on the PC, never on flash.
  4. Every uploaded file is read back and byte-compared before it counts.
  5. It acts only on effects whose id is in your own DIY id range AND whose
     id, name, filename and icon collide with no stock Zoom effect (a
     built-in catalog covers the whole MS Plus series). It refuses to
     uninstall a stock effect, or an effect of unknown origin.
  6. Before any real install or uninstall it forces autosave OFF and
     requires the pedal's own ACK (pedal_common.assert_autosave_off).
  7. Before any upload (install, writetest) the file's container ENVELOPE
     must satisfy the stock-corpus invariants (check_envelope): header @4
     = 120, valid checksum, a target @12 with bit 0x0080, 0x0200 or
     0x0100 set (see 7b), sections that tile
     the file exactly to the trailer, the constant-zero header bytes, a
     group byte that is a group of one of the five models in
     tools/model_groups.py (MS-50G+, MS-60B+, MS-70CDR+, MS-80IR+,
     MS-200D+; it need not equal
     the id's top byte, see 7c), and a printable name and
     version. An install additionally requires the companion icon to pass
     check_zic (the pedal parses the icon too). The file uploaded in both
     2026-07 pedal losses violated the first invariant; nothing out of
     invariant reaches a pedal's storage again. Uninstall is exempt (it
     deletes by name), so a bad file can always be removed.
  7b. Once the pedal has said which model it is, an upload (install,
     writetest) is refused unless the file's target @12 has the bit that
     every stock effect of THAT model has: 0x0200 on an MS-80IR+, 0x0100
     on an MS-200D+, 0x0080 on an MS-50G+, MS-60B+ or MS-70CDR+. A model
     with no such rule here
     is refused. It runs before any file is sent. `--skip-model-check`
     leaves 7's target check out without a word, turns this check into a
     printed warning that names the flag, and changes nothing else
     (SAFETY.md, "Installing on an untested model").
  7c. The file's group byte @95 and group name @111 must be a category of
     the model the pedal says it is (same gate as 7b). The group byte may
     differ from the id's top byte: the new effect-list entry goes into
     the section of the GROUP byte. zoomzt2 files a new entry that way
     only with the group patch (tools-pedal/patches/zoom-zt2-group.patch);
     without it a file whose two bytes differ is refused before any pedal
     contact (a dry run gives the same verdict), and in every case the computed list must hold the new
     entry in the group byte's section.
  8. Fail-closed: any parse error, any check that does not clearly pass,
     any surprise, and it refuses without touching the pedal. If a transfer
     fails mid-way it either unwinds to a verified-safe state, or prints a
     loud TRANSFER UNRESOLVED banner and tells you to run `rescue` before
     anything else.

Every failure path of the transfer engine is proven off-hardware against a
mock pedal before any real pedal is touched: `install_selftest.py`.

Usage (from the repo root):
    .venv/bin/python3 tools-pedal/pedal_diy.py install    <FILE.ZD2> [--dry-run]
    .venv/bin/python3 tools-pedal/pedal_diy.py uninstall  <FILE.ZD2> [--dry-run]
    .venv/bin/python3 tools-pedal/pedal_diy.py writetest  <FILE.ZD2> [--dry-run]
    .venv/bin/python3 tools-pedal/pedal_diy.py classify    <FILE.ZD2>  # decision only, never touches the pedal
    .venv/bin/python3 tools-pedal/pedal_diy.py rescue      [GOOD_FLST_SEQ.ZT2] [--write-back] [--remove FILE.ZD2] [--expect-model MODEL]
    .venv/bin/python3 tools-pedal/pedal_diy.py --free-margin-kb 64 install <FILE.ZD2>
    .venv/bin/python3 tools-pedal/pedal_diy.py --skip-model-check install <FILE.ZD2>
    .venv/bin/python3 tools-pedal/pedal_diy.py install <FILE.ZD2> --expect-model MS-70CDR+
    .venv/bin/python3 tools-pedal/pedal_diy.py install <FILE.ZD2> --port "<exact port name>" --expect-model MS-70CDR+
  Windows (Git Bash): .venv/Scripts/python.exe tools-pedal/pedal_diy.py ...

Before an install, uninstall or writetest the tool asks the pedal which model
it is (its MIDI identity reply) and refuses when more than one MS Plus pedal
is connected, or when the device is not a known model. `--expect-model MODEL`
also refuses unless the pedal is that model: use it whenever you own more than
one, so a command meant for one pedal cannot land on another. With more than
one MS Plus pedal connected, `--port "<exact name>"` (install, uninstall and
writetest) opens exactly that MIDI port instead (the names are those
mido.get_input_names() prints); it is refused without `--expect-model`, and
when the name is not listed exactly once as an MS Plus input and output,
before any port opens. The model is then checked on that port before
anything else is sent. `rescue` takes no --port. `rescue` cannot
ask a wedged pedal for its identity, so it always refuses when more than one
MS Plus pedal is connected, and checks the model only when you name one with
`--expect-model`.

`--free-margin-kb N` (first, before the subcommand; install and writetest
only) sets how much free space must remain on the pedal after the upload,
in KB, instead of the default 100 (file_session.UPLOAD_MARGIN). It is never
below the floor of 32 KB (UPLOAD_MARGIN_FLOOR): a smaller N is refused
before any pedal contact. The override is printed and logged
(FREE-MARGIN-OVERRIDE).

`--skip-model-check` (the very first argument; install and writetest only)
is for installing on a model this tool has not been used on, at your own
risk. It turns the checks of the file's target @12 and of its group
against the connected model (7, 7b, 7c) into warnings; every other check
stays on, including the envelope's check that the group belongs to one of
the five known models. A group the connected model does not have stays
refused even with the flag (the effect list would get a new section for
it, and an uninstall leaves that section behind). Read SAFETY.md,
"Installing on an untested model", first. The override is printed and
logged (SKIP-MODEL-CHECK). Anywhere but first, it is refused.

`--dry-run` runs every safety check and prints exactly what it would do,
without touching the pedal (so an uninstall's dry run cannot read the
patches; it says the real run will). `classify` is dry-run's read-only core.
`writetest` is the effect-list-free write exercise: it uploads the DIY
binary, reads it back byte-compared, deletes it and verifies it gone - the
effect list is NEVER computed or written, and a name the list references is
refused. Run it as the first hardware exercise after any change to the
transfer tools, so the write machinery is validated with the boot-critical
file untouched by construction. `rescue` closes a wedged file session and
verifies the effect list is intact (and, if you pass a known-good
FLST_SEQ.ZT2 and confirm with --write-back, rewrites it) - use it if a
transfer failed and told you to. `--remove FILE.ZD2` additionally removes
that effect (and its companion .ZIC), but only if it is an orphan the
failed transfer left behind - not registered in the effect list, which
reads back valid first. A file the list still references is left alone;
use `uninstall` for that. Refuses up front unless FILE.ZD2 classifies as
one of your own DIY effects. Every real run appends a line to
tools-pedal/pedal_diy.log.

Exit codes: 0 = done; 1 = classify refused; 2 = refused before anything was
written (before any pedal contact, or after reads only); 3 = transfer failed but the pedal was verified SAFE (nothing changed;
fix the cause and retry); 4 = transfer failed AND the pedal's state could not
be verified (the TRANSFER UNRESOLVED banner was printed - run `rescue` before
anything else, power-cycling included).
"""

import contextlib
import datetime
import glob
import os
import struct
import sys
import time
import zlib

import stock_catalog

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "zoom-zt2"))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

STOCK_GLOB = os.path.join(REPO_ROOT, "effects", "Zoom-*", "*.ZD2")
STOCK_ZIC_GLOB = os.path.join(REPO_ROOT, "effects", "Zoom-*", "*.ZIC")
LOGFILE = os.path.join(REPO_ROOT, "tools-pedal", "pedal_diy.log")
# --free-margin-kb N: the free-space gate's margin override. A LEADING flag,
# parsed and floor-checked before anything else. The floor lives in
# file_session.UPLOAD_MARGIN_FLOOR and is checked before any pedal contact.
FREE_MARGIN_FLAG = "--free-margin-kb"
# The options that pick and check the pedal (a script driving this tool may
# read this line to know the tool takes them).
PIN_OPTIONS = ("--port", "--expect-model")
# --skip-model-check: turns the checks of the file's target @12 and of its
# group against the connected model into warnings (guarantees 7, 7b, 7c), for a developer installing on a model
# this tool has not been used on. A LEADING flag (the very first argument),
# refused anywhere else; every other check stays on, and a group the
# connected model does not have stays refused (_group_missing).
SKIP_MODEL_CHECK_FLAG = "--skip-model-check"
SKIP_MODEL_CHECK_DOC = 'SAFETY.md, section "Installing on an untested model"'

ID_OFF = 96            # uint32le effect id
NAME_OFF, NAME_LEN = 100, 11   # ASCII effect name, null-padded

# Exit codes (see the module docstring).
EXIT_OK = 0
EXIT_CLASSIFY_REFUSED = 1
EXIT_REFUSED = 2
EXIT_SAFE_ABORT = 3
EXIT_UNRESOLVED = 4


def die(msg, code=EXIT_REFUSED):
    sys.stderr.write("pedal_diy: REFUSED - %s\n" % msg)
    sys.exit(code)


def read_zd2(path):
    """Return (id:int, name:str) from a ZD2 file, or die (fail-closed)."""
    if not os.path.isfile(path):
        die("no such file: %s" % path)
    if os.path.splitext(path)[1].upper() != ".ZD2":
        die("not a .ZD2 file: %s" % path)
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < NAME_OFF + NAME_LEN or data[:4] != b"ZDLF":
        die("not a valid ZD2 container (bad magic/size): %s" % path)
    eid = struct.unpack_from("<I", data, ID_OFF)[0]
    raw = data[NAME_OFF:NAME_OFF + NAME_LEN]
    name = raw.split(b"\x00", 1)[0].decode("ascii", "replace")
    return eid, name


# The header target @12 is a bitfield. zoom-zt2's zoomzt2.py names bit
# 0x0080 "ms-50g+" and bit 0x0200 "ms-80ir+". In the stock files: every
# MS-50G+, MS-60B+ and MS-70CDR+ effect has 0x0080 set; every MS-80IR+
# effect has 0x0200 set, and 15 of its 40 have 0x0080 too; every MS-200D+
# effect has 0x0100 set, and none has 0x0080 or 0x0200. An upload must
# have the bit of the model it goes to. On an MS-80IR+, an effect with
# target 0x0090 installed and read back byte-equal, but in a patch it
# showed ON with every parameter at 0 and no name on the screen (one
# session, seen twice); the build that worked there changed the target
# and the effect's group name, so which of the two mattered is not known.
# A 0x0200-only file has not been tried on the other four models. A
# model with no row here is refused. This table lists the models whose
# stock files were surveyed; it does not say a model was tested.
TARGET_MODEL_BIT = {"MS-50G+": 0x0080, "MS-60B+": 0x0080,
                    "MS-70CDR+": 0x0080, "MS-80IR+": 0x0200,
                    "MS-200D+": 0x0100}
TARGET_ANY_MODEL_BIT = 0x0080 | 0x0200 | 0x0100


def check_target_for_model(data, model):
    """The per-model half of the target check: a list of violations for
    uploading this container to a pedal that says it is `model` (empty
    means allowed). check_envelope() checks only that 0x0080, 0x0200 or
    0x0100 is set, because it runs before the pedal is asked."""
    target = struct.unpack_from("<I", data, 12)[0]
    bit = {k.upper(): v for k, v in TARGET_MODEL_BIT.items()}.get(
        (model or "").upper())
    if bit is None:
        return ["this installer has not been used on a %s, so it has no "
                "target rule for one" % model]
    if not target & bit:
        return ["the file's target 0x%04x does not have bit 0x%04x set, "
                "which every stock %s effect has; the file was built for "
                "another model" % (target, bit, model)]
    return []


# The group byte @95 and the group name @111 (11 bytes, NUL-terminated) say
# which browser category an effect sits in, and each model numbers its
# categories its own way: group 9 is SFX on an MS-60B+ but REVERB on an
# MS-70CDR+, and group 6 is TOOL on an MS-80IR+ and an MS-200D+ but
# MODULATION on the other three. One file may serve several models when its group byte AND
# name agree on each of them; the target bits alone cannot say that. The
# table is MODEL_GROUP_NAMES in tools/model_groups.py, taken from the stock
# files of each model; the builder writes from the same table, so the
# builder and the installer can never disagree about it. That module is
# standard library only, so this check needs none of the builder's
# dependencies.
GROUP_OFF = 95
GROUP_NAME_OFF, GROUP_NAME_LEN = 111, 11


def check_group_for_model(data, model):
    """The group half of the per-model check: a list of violations for
    uploading this container to a pedal that says it is `model` (empty
    means allowed). Fails closed: no table for the model, or a table that
    cannot be loaded, is a violation."""
    try:
        import model_groups
        tables = model_groups.MODEL_GROUP_NAMES
    except Exception as e:
        return ["the group table (tools/model_groups.py) could not be "
                "loaded: %s" % e]
    table = tables.get((model or "").lower())
    if table is None:
        return ["this installer has no group table for a %s" % model]
    group = data[GROUP_OFF]
    raw = data[GROUP_NAME_OFF:GROUP_NAME_OFF + GROUP_NAME_LEN]
    got = raw.split(b"\x00", 1)[0].decode("ascii", "replace")
    want = table.get(group)
    if want is None:
        return ["the file's group %d is not a category on the %s (its "
                "groups are %s); the file was built for another model"
                % (group, model, sorted(table))]
    if got != want:
        return ["the file's group name %r is not the %s's name %r for "
                "group %d; the file was built for another model"
                % (got, model, want, group)]
    return []


def check_model_fit(data, model):
    """Everything the per-model gate checks: the target bit and the group.
    A list of violations; empty means the file fits the model."""
    return check_target_for_model(data, model) + check_group_for_model(
        data, model)


def _group_missing(data, model):
    """The one part of the per-model check --skip-model-check does not turn
    off: a header group byte @95 that is no group of the connected model,
    when this installer has a group table for that model. The effect list
    files an effect under that byte (with the group patch), so such an
    install would add a new section to the pedal's list after the model's
    own, and the uninstall takes the entry out but leaves the empty section
    behind. Returns a message, or None. A table that cannot be loaded
    returns None here: check_envelope() refuses that case on its own."""
    try:
        import model_groups
        table = model_groups.MODEL_GROUP_NAMES.get((model or "").lower())
    except Exception:
        return None
    if table is None or data[GROUP_OFF] in table:
        return None
    return ("its group %d is not a group of the %s (its groups are %s), so "
            "the install would add a section for group %d to the pedal's "
            "effect list, and an uninstall leaves that section behind, empty"
            % (data[GROUP_OFF], model, sorted(table), data[GROUP_OFF]))


def _skip_hint():
    return ("If you know what you are doing, %s turns this check off at "
            "your own risk; read %s first." % (SKIP_MODEL_CHECK_FLAG,
                                               SKIP_MODEL_CHECK_DOC))


def target_gate(path, skip=False):
    """The model check _autosave_off runs on an upload: exits 2 before any
    file is sent when the file's target or group does not fit the model the
    pedal says it is. With `skip` (--skip-model-check) it prints a warning
    instead. The file is read when the check runs."""
    def check(model):
        with open(path, "rb") as f:
            data = f.read()
        target = struct.unpack_from("<I", data, 12)[0]
        errs = check_model_fit(data, model)
        missing = _group_missing(data, model) if errs and skip else None
        if missing:
            die("refusing to upload %s to this %s even with %s: %s. The flag "
                "does not cover a group the model does not have; read %s."
                % (os.path.basename(path), model, SKIP_MODEL_CHECK_FLAG,
                   missing, SKIP_MODEL_CHECK_DOC), EXIT_REFUSED)
        if errs and skip:
            print("pedal_diy: WARNING - %s: %s. Going ahead because %s was "
                  "given. On a model this installer has not been used on, "
                  "its other checks (the load limit, the free-space margin) "
                  "rest on numbers measured on other models."
                  % (SKIP_MODEL_CHECK_FLAG, "; ".join(errs),
                     SKIP_MODEL_CHECK_FLAG))
            return
        if errs:
            die("refusing to upload %s to this %s: %s. %s"
                % (os.path.basename(path), model, "; ".join(errs),
                   _skip_hint()), EXIT_REFUSED)
        print("pedal_diy: target 0x%04x and group %d '%s' fit the %s"
              % (target, data[GROUP_OFF],
                 data[GROUP_NAME_OFF:GROUP_NAME_OFF + GROUP_NAME_LEN]
                 .split(b"\x00", 1)[0].decode("ascii", "replace"), model))
    return check


def check_envelope(data, check_target=True):
    """Container-envelope lint for a file about to be UPLOADED. Returns a
    list of violations; empty means clean.

    Every stock ZD2 across five pedal models satisfies the container
    invariants except one: the group check knows the groups of all five
    (tools/model_groups.py) but not group 29, so the six MS-200D+ CMNDRV
    files in group 29 fail it.
    Every build this project's tools produce passes them all. The container
    that preceded both 2026-07 pedal losses violated the first one: its
    header word at offset 4 carried a stale build size where every stock
    file carries the constant 120. Whether that byte caused the losses is
    unproven, but nothing with an out-of-invariant envelope may reach a
    pedal's storage again: uploads are refused unless every check passes.

    `check_target=False` (--skip-model-check) leaves out the one check on
    the target @12.
    """
    errs = []
    if len(data) < 144 or data[:4] != b"ZDLF":
        return ["not a ZD2 container (bad magic or shorter than "
                "header + trailer)"]
    hdr = struct.unpack_from("<I", data, 4)[0]
    if hdr != 120:
        errs.append("header @4 is %d; every stock ZD2 carries the constant "
                    "120 (a stale build size here is the signature of the "
                    "container uploaded in both 2026-07 pedal losses)" % hdr)
    stored = struct.unpack_from("<I", data, 8)[0]
    calc = zlib.crc32(data[12:len(data) - 16]) ^ 0xFFFFFFFF
    if stored != calc:
        errs.append("checksum @8 does not validate (stored 0x%08x, "
                    "computed 0x%08x)" % (stored, calc))
    target = struct.unpack_from("<I", data, 12)[0]
    if check_target and not target & TARGET_ANY_MODEL_BIT:
        errs.append("target 0x%04x has none of the bits 0x0080 (set in "
                    "every stock MS-50G+, MS-60B+ and MS-70CDR+ effect), "
                    "0x0200 (every stock MS-80IR+ effect) and 0x0100 (every "
                    "stock MS-200D+ effect)" % target)
    # The remaining header invariants hold in 633/633 stock files
    # (verified across the stock corpus) and in every build these tools
    # produce; a violation means a malformed or corrupted container.
    if data[93:95] != b"\x00\x00":
        errs.append("bytes @93..94 are not zero")
    if data[125:128] != b"\x00\x00\x00":
        errs.append("bytes @125..127 are not zero")
    # The group byte @95 need not equal the id's top byte: the group is the
    # browser category on the target model, the id is the effect's own.
    # Refused here, before the pedal is known: a group byte that is a group
    # of NO model in the table (a malformed header). Whether THIS pedal's
    # model has it is check_group_for_model()'s question, asked by
    # target_gate(). Fails closed when the table cannot be loaded.
    try:
        import model_groups
        known = set(g for table in model_groups.MODEL_GROUP_NAMES.values()
                    for g in table)
    except Exception as e:
        known = None
        errs.append("the group table (tools/model_groups.py) could not be "
                    "loaded: %s" % e)
    if known is not None and data[GROUP_OFF] not in known:
        errs.append("group byte @95 (%d) is a group of no MS Plus model "
                    "this installer knows (%s)"
                    % (data[GROUP_OFF],
                       ", ".join(str(g) for g in sorted(known))))
    nm = data[NAME_OFF:NAME_OFF + NAME_LEN]
    if nm[0] == 0 or not all(0x20 <= b < 0x7F
                             for b in nm.split(b"\x00", 1)[0]):
        errs.append("effect name is empty or not printable ASCII")
    if not all(0x20 <= b < 0x7F for b in data[89:93]):
        errs.append("version @89 is not 4 printable ASCII bytes")
    off = 128
    while off + 8 <= len(data) - 16:
        tag = data[off:off + 4]
        if not tag.isalnum():
            errs.append("section walk hit a non-tag at offset %d" % off)
            break
        off += 8 + struct.unpack_from("<I", data, off + 4)[0]
    else:
        if off != len(data) - 16:
            errs.append("sections end at offset %d but the 16-byte trailer "
                        "starts at %d; the container does not tile the "
                        "file" % (off, len(data) - 16))
    return errs


def check_zic(data):
    """Structural lint for a companion .ZIC icon about to be uploaded.
    Returns a list of violations; empty means clean.

    The icon is a file the pedal parses too (browser rendering, and
    whatever the boot-time scan does with it), so it gets the same
    out-of-distribution refusal as the effect container. Invariants hold
    in 636/636 stock icons (verified across the stock corpus): ZBMP
    magic, a sane descriptor block, at least one leading frame with sane
    dimensions, and bitmaps that tile the file exactly. The slot after
    the real frames is unconstrained (stock files carry a flag byte
    there)."""
    if len(data) < 12 or data[:4] != b"ZBMP":
        return ["not a ZIC icon (bad magic or truncated)"]
    dlen = struct.unpack_from("<I", data, 4)[0]
    if dlen % 4 != 0 or not 8 <= dlen <= 64:
        return ["descriptor block length %d is out of range" % dlen]
    if len(data) < 8 + dlen:
        return ["file shorter than its descriptor block"]
    frames = []
    for i in range(dlen // 4):
        w, h = struct.unpack_from("<HH", data, 8 + 4 * i)
        if w == 0 or h == 0:
            break
        frames.append((w, h))
    errs = []
    if not frames:
        errs.append("no icon frames in the descriptor")
    if any(w > 256 or h > 256 for w, h in frames):
        errs.append("a frame dimension is out of range")
    total = 8 + dlen + sum(w * (((h - 1) >> 3) + 1) for w, h in frames)
    if not errs and total != len(data):
        errs.append("bitmaps end at %d but the file is %d bytes; the icon "
                    "does not tile" % (total, len(data)))
    return errs


def require_clean_envelope(path, skip_model_check=False):
    """Die (fail-closed) if the file's container envelope is out of
    invariant. Called on every path that UPLOADS the file's bytes (install,
    writetest); uninstall deletes by name and is exempt so a bad file can
    always be removed. `skip_model_check` leaves out the target check
    only."""
    with open(path, "rb") as f:
        data = f.read()
    errs = check_envelope(data, check_target=not skip_model_check)
    if errs:
        hint = ""
        if len(errs) == 1 and errs[0].startswith("target "):
            hint = " " + _skip_hint()
        die("container envelope out of invariant, refusing to upload %s: %s.%s"
            % (os.path.basename(path), "; ".join(errs), hint), EXIT_REFUSED)


def require_group_patch_if_needed(path, eid):
    """Die (fail-closed) when the file's header group byte differs from its
    id's top byte and this zoom-zt2 clone does not have the group patch:
    the clone would file the new effect-list entry by the id's top byte, in
    the wrong section. Returns the header group byte. Called by main()
    before any pedal contact (so a dry run gives the same verdict) and again
    where the new list is computed."""
    import flst_check
    with open(path, "rb") as f:
        hdr_group = f.read(GROUP_OFF + 1)[GROUP_OFF]
    if (hdr_group != (eid >> 24) & 0xFF
            and not flst_check.grammar_has_group_patch()):
        die("%s has group byte %d and id 0x%08x (top byte %d): this "
            "zoom-zt2 clone files a new effect-list entry by the id's "
            "top byte, which would put it in the wrong section. Apply "
            "tools-pedal/patches/zoom-zt2-group.patch (see "
            "tools-pedal/README.md) and run tools-pedal/zoomzt2_check.py "
            "first - refusing to write"
            % (os.path.basename(path), hdr_group, eid, (eid >> 24) & 0xFF),
            EXIT_REFUSED)
    return hdr_group


def require_clean_zic(zic_path):
    """Die (fail-closed) if the companion icon is missing or structurally
    out of invariant. Called on the install path only (install is the one
    operation that uploads the icon)."""
    if not os.path.isfile(zic_path):
        die("companion icon missing: %s" % os.path.basename(zic_path),
            EXIT_REFUSED)
    with open(zic_path, "rb") as f:
        data = f.read()
    errs = check_zic(data)
    if errs:
        die("icon structure out of invariant, refusing to upload %s: %s"
            % (os.path.basename(zic_path), "; ".join(errs)), EXIT_REFUSED)


def require_load_limit(path, op, eid, name, announce=False):
    """The load-limit gate: die (fail-closed) unless the file's LOADED image
    is within tools/load_limit.py's LOAD_LIMIT_BYTES. Called on every path
    that UPLOADS the file (install, writetest): from main() before the pedal
    is contacted (announce=True prints the verdict), and again by the upload
    paths themselves before any pedal traffic. Uninstall is exempt, so an
    over-limit file can always be removed. Reads only the local file."""
    base = os.path.basename(path)
    try:
        import load_limit
        with open(path, "rb") as f:
            secs = load_limit.zd2_alloc_sections(f.read())
    except Exception as e:
        log(op, path, eid, name, "REFUSED-LOAD-UNMEASURABLE")
        die("cannot measure the LOADED image of %s (%s: %s). Refusing to "
            "upload it: the per-effect load limit cannot be checked, and an "
            "image over it freezes the pedal when a patch loads it."
            % (base, type(e).__name__, e), EXIT_REFUSED)
    try:
        line = load_limit.check(secs, where=base)
    except load_limit.LoadLimitError as e:
        log(op, path, eid, name, "REFUSED-LOAD-LIMIT")
        die("%s Saved into a boot patch it would freeze the pedal at every "
            "boot. Refusing to upload it." % e, EXIT_REFUSED)
    if announce:
        print("pedal_diy: %s - %s" % (base, line))


def is_diy_id(eid):
    """True iff eid is a DIY id this tool recognizes (never a stock id).

    The wrapper only ever installs or uninstalls effects whose id falls in a
    DIY range, so it can never touch a stock effect by accident. The whole
    scheme keeps byte98 (id bits 16..23) at 0; a nonzero byte98 is not
    recognized here. Given byte98 == 0 and a category group byte
    (0x01..0x1d), the DIY bands by low16 are:
      - legacy DIY page   0x0f00..0x0fff  (older DIY builds, group 7 only)
      - playground        0x1000..0x13ff  (own-pedal only, never distributed)
      - reserved          0x1400..0x1fff  (the build tool refuses it; it is
                                           never stock, so it counts as DIY
                                           here and stays removable)
      - author ranges     0x2000..0xffff  (one per author; see
                                           docs/id-scheme.md)
    The legacy page is matched as its full 0x07000f00..0x07000fff id.

    Zoom occupies two ids inside the legacy page (LINE SEL at 0x07000f00 and
    the pedal-resident BPM module at 0x07000ff0). This range check alone
    does not exclude them; the stock-catalog check in classify() is what
    refuses them. That stock-collision check, not this coarse range, is the
    real backstop against ever treating a stock id as DIY.
    """
    if 0x07000F00 <= eid <= 0x07000FFF:
        return True
    group = (eid >> 24) & 0xFF
    byte98 = (eid >> 16) & 0xFF
    low16 = eid & 0xFFFF
    if byte98 == 0 and 0x01 <= group <= 0x1D and 0x1000 <= low16 <= 0xFFFF:
        return True
    return False


def stock_zic_bases():
    """Basenames of every STOCK .ZIC icon: the built-in catalog, plus any
    stock files present locally. A DIY install/uninstall carries the
    companion .ZIC (--include-zic), so the icon must be checked against stock
    too: only ever touch your own .ZIC files, never a stock one."""
    bases = set(stock_catalog.STOCK_ZICS)
    bases.update(os.path.basename(p).upper()
                 for p in glob.glob(STOCK_ZIC_GLOB))
    return bases


def stock_index():
    """Stock identities to refuse: (ids, names, filenames).

    The built-in catalog (stock_catalog.py, the whole MS Plus series) is the
    baseline; any stock files present locally are scanned on top of it, so a
    newer effect not yet in the catalog is still refused if its file is
    around."""
    ids = set(stock_catalog.STOCK_IDS)
    names = set(stock_catalog.STOCK_NAMES)
    bases = set(stock_catalog.STOCK_FILENAMES)
    for p in glob.glob(STOCK_GLOB):
        bases.add(os.path.basename(p).upper())
        try:
            with open(p, "rb") as f:
                d = f.read(NAME_OFF + NAME_LEN)
            if d[:4] != b"ZDLF" or len(d) < NAME_OFF + NAME_LEN:
                continue
            ids.add(struct.unpack_from("<I", d, ID_OFF)[0])
            names.add(d[NAME_OFF:NAME_OFF + NAME_LEN].split(b"\x00", 1)[0].decode("ascii", "replace"))
        except OSError:
            continue
    return ids, names, bases


def classify(path):
    """Return (allow:bool, eid, name, reasons:list[str]). Never touches the pedal."""
    eid, name = read_zd2(path)
    base = os.path.basename(path).upper()
    stock_ids, stock_names, stock_bases = stock_index()

    reasons = []
    diy = is_diy_id(eid)
    if not diy:
        reasons.append("id 0x%08x is NOT in your DIY id space" % eid)
    if eid in stock_ids:
        reasons.append("id 0x%08x collides with a STOCK effect" % eid)
    if name in stock_names:
        reasons.append("name '%s' is a STOCK effect name" % name)
    if base in stock_bases:
        reasons.append("filename '%s' matches a STOCK corpus file" % base)

    # The install/uninstall carries the companion .ZIC (--include-zic), whose
    # name the pedal derives from the .ZD2 stem. Vet it against the stock icons
    # too: only ever touch YOUR OWN .ZIC, never a stock one. (In practice
    # a non-stock .ZD2 stem implies a non-stock .ZIC stem, but check it
    # explicitly rather than rely on that: fail-closed beats inference.)
    zic_base = os.path.splitext(base)[0] + ".ZIC"
    if zic_base in stock_zic_bases():
        reasons.append("companion icon '%s' matches a STOCK .ZIC" % zic_base)

    allow = (diy and (eid not in stock_ids) and (name not in stock_names)
             and (base not in stock_bases) and (zic_base not in stock_zic_bases()))
    return allow, eid, name, reasons


def check_resident_collisions(entries, base, eid):
    """The DIY-versus-DIY install collision gate.

    classify() vets the incoming effect against the STOCK catalog only;
    this checks it against the pedal's OWN resident effect list (the FLST
    the install just downloaded), because two DIY effects can collide with
    each other in namespaces the stock checks never see. The pedal stores
    effects by their 8-character flash filename, and an install over an
    existing same-name file SILENTLY keeps the old file (SAFETY.md); the
    transfer engine's readback-compare would catch that only late, as a
    failed transfer. This refuses it up front, before any upload.
    `entries` are flst_check.validate_flst() entries
    (group, filename, version, id, installed); `base` and `eid` are the
    incoming file's basename and id.

    Returns a list of collision reasons; empty means clean. Fail-closed is
    the CALLER's job (install dies on any reason). This gate is ADDITIVE:
    it never relaxes any existing check. The companion icon needs no
    separate check here: a resident effect's .ZIC name is derived from its
    .ZD2 stem, so an icon collision implies the filename collision this
    already refuses. Replacing your own effect stays possible via the
    documented uninstall-first flow (uninstall removes the entry AND the
    file, so the re-install then finds no collision)."""
    reasons = []
    for _group, fname, _ver, res_id, _inst in entries:
        if fname.upper() == base.upper():
            if res_id == eid:
                reasons.append(
                    "'%s' is already installed (same id 0x%08x); "
                    "UNINSTALL FIRST to replace it (SAFETY.md): the "
                    "pedal silently keeps the resident file on a "
                    "same-name install" % (fname, eid))
            else:
                reasons.append(
                    "filename '%s' collides with a DIFFERENT resident "
                    "effect (resident id 0x%08x, incoming id 0x%08x); the "
                    "pedal would silently keep the resident file. Rename "
                    "the new effect (author-prefix convention, "
                    "docs/id-scheme.md) or uninstall the resident effect "
                    "first if you really mean to replace it"
                    % (fname, res_id, eid))
        elif res_id == eid:
            reasons.append(
                "id 0x%08x collides with resident effect '%s'; two "
                "effects must never share an id (docs/id-scheme.md). "
                "Give the new effect its own id" % (eid, fname))
    return reasons


def log(op, path, eid, name, decision):
    try:
        with open(LOGFILE, "a") as f:
            f.write("%s\t%s\t%s\tid=0x%08x\tname=%s\t%s\n" % (
                datetime.datetime.now().isoformat(timespec="seconds"),
                op, path, eid, name, decision))
    except OSError:
        pass  # logging must never block a safety decision


# ----------------------------------------------------------- the patch scan
#
# Before an uninstall, the patches are READ (never written) to find the ones
# that use the effect. Three read requests, fixed bytes; the slot read
# appends the bank and program:
#   52 00 6E 44                    patch info   -> 52 00 6E 43 ...
#   52 00 6E 46 00 00 <bank><prog> one patch    -> 52 00 6E 45 00 00 ...
#   52 00 6E 64 13                 current one  -> 52 00 6E 64 12 ...
# The pedal's own patch-info reply gives the patch count and bank size, so
# no per-model table is needed.

PATCH_INFO_REQ = [0x52, 0x00, 0x6E, 0x44]
SLOT_READ_REQ = [0x52, 0x00, 0x6E, 0x46, 0x00, 0x00]
CURRENT_PATCH_REQ = [0x52, 0x00, 0x6E, 0x64, 0x13]
PATCH_REPLY_TIMEOUT = 3.0      # seconds per read
MAX_PATCHES = 500              # a patch-info reply above this is garbage
EDTB_ENTRY = 24                # one effect record in a patch
RECORD_ID_MASK = 0x1FFFFFFF    # a record stores 29 bits of the id


def _unpack_reply(packet, start, length):
    """The `length` data bytes packed from packet[start:], or None if the
    packet is short or its CRC tail does not match."""
    import binascii
    import file_session as fs
    packed = length + (length + 6) // 7      # 7 data bytes ride in 8
    if len(packet) < start + packed + 5:
        return None
    data = bytes(fs.unpack7(list(packet[start:start + packed])))[:length]
    if len(data) != length:
        return None
    if (fs.tail_to_int(list(packet[-5:])) ^ 0xFFFFFFFF) \
            != binascii.crc32(data):
        return None
    return data


def parse_patch_info(packet):
    """(patch count, bank size) from a `43` reply, or None."""
    p = list(packet)
    if len(p) < 12 or p[:4] != [0x52, 0x00, 0x6E, 0x43]:
        return None
    return p[4] | (p[5] << 7), p[10] | (p[11] << 7)


def parse_slot_reply(packet, bank, program):
    """The patch bytes of a `45 00 00` reply for exactly this bank and
    program, or None. A reply with no data is None too: no pedal has been
    seen to send one, so it is not taken for an empty slot."""
    p = list(packet)
    if len(p) < 12 or p[:6] != [0x52, 0x00, 0x6E, 0x45, 0x00, 0x00]:
        return None
    if (p[6] | (p[7] << 7)) != bank or (p[8] | (p[9] << 7)) != program:
        return None
    length = p[10] | (p[11] << 7)
    if length == 0:
        return None
    return _unpack_reply(p, 12, length)


def parse_current_reply(packet):
    """The patch bytes of a `64 12` reply, or None."""
    p = list(packet)
    if len(p) < 8 or p[:5] != [0x52, 0x00, 0x6E, 0x64, 0x12]:
        return None
    length = p[6] | (p[7] << 7)
    if length == 0:
        return None
    return _unpack_reply(p, 8, length)


def patch_effect_ids(data):
    """(name, header ids, record ids) of one patch, or None if the bytes do
    not decode. A patch starts "PTCF", its length, a version, the effect
    count and more header fields, then one 32-bit id per effect from offset
    36, then tagged chunks ("EDTB" holds one 24-byte record per effect, its
    id in bits 1..29 of the little-endian record; "NAME" holds the name)."""
    data = bytes(data)
    if len(data) < 36 or data[:4] != b"PTCF":
        return None
    total = int.from_bytes(data[4:8], "little")
    count = int.from_bytes(data[12:16], "little")
    off = 36 + 4 * count
    if total > len(data) or count > 16 or off > total:
        return None
    header = [int.from_bytes(data[36 + 4 * i:40 + 4 * i], "little")
              for i in range(count)]
    records = []
    name = data[26:36]
    while off < total:
        if off + 8 > total:
            return None
        tag = data[off:off + 4]
        size = int.from_bytes(data[off + 4:off + 8], "little")
        body = data[off + 8:off + 8 + size]
        if off + 8 + size > total:
            return None
        if tag == b"EDTB":
            if size % EDTB_ENTRY:
                return None
            for i in range(0, size, EDTB_ENTRY):
                v = int.from_bytes(body[i:i + EDTB_ENTRY], "little")
                records.append((v >> 1) & RECORD_ID_MASK)
        elif tag == b"NAME":
            name = body
        off += 8 + size
    name = name.split(b"\x00")[0].decode("ascii", "replace").strip()
    return name, header, records


def patch_uses(parsed, eid):
    """True if a decoded patch names the effect id anywhere."""
    _name, header, records = parsed
    return eid in header or (eid & RECORD_ID_MASK) in records


def _ask(transport, request, parse, timeout=PATCH_REPLY_TIMEOUT):
    """Send one read request; return the first reply `parse` accepts, or
    None at the deadline. Every receive is bounded."""
    while transport.recv(0.01) is not None:
        pass                    # drop stale traffic first
    transport.send(request)
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        packet = transport.recv(left)
        if packet is None:
            return None
        got = parse(packet)
        if got is not None:
            return got


def check_patches(transport, eid, name):
    """The uninstall's patch scan: read every saved patch and the current
    patch (reads only), list the saved ones that use the effect, and REFUSE
    (exit 2, nothing written) if the current patch uses it or any read
    fails. Returns the list of (patch number, patch name). This is the
    testable core - it takes a transport, so install_selftest.py drives it
    against the mock pedal."""
    info = _ask(transport, PATCH_INFO_REQ, parse_patch_info)
    if info is None:
        die("the pedal did not answer the patch-info read, so the patches "
            "cannot be checked for '%s'. Nothing was changed." % name)
    count, bank_size = info
    if not (1 <= count <= MAX_PATCHES and 1 <= bank_size <= count):
        die("the pedal reports %d patches in banks of %d, which this tool "
            "does not trust. Nothing was changed." % (count, bank_size))
    saved = []
    for number in range(1, count + 1):
        bank, program = divmod(number - 1, bank_size)
        request = SLOT_READ_REQ + [bank & 0x7F, bank >> 7,
                                   program & 0x7F, program >> 7]
        data = _ask(transport, request,
                    lambda p: parse_slot_reply(p, bank, program))
        if data is None:
            die("no valid read of patch %d, so the patches cannot be checked "
                "for '%s'. Nothing was changed; retry." % (number, name))
        parsed = patch_effect_ids(data)
        if parsed is None:
            die("patch %d does not decode as a patch. Nothing was changed."
                % number)
        if patch_uses(parsed, eid):
            saved.append((number, parsed[0]))
    current = _ask(transport, CURRENT_PATCH_REQ, parse_current_reply)
    parsed = None if current is None else patch_effect_ids(current)
    if parsed is None:
        die("no valid read of the current patch, so this tool cannot tell "
            "whether '%s' is loaded right now. Nothing was changed; retry."
            % name)
    print("pedal_diy: read %d saved patches and the current patch "
          "(reads only)" % count)
    if saved:
        print("pedal_diy: %d saved patch%s use%s '%s': %s"
              % (len(saved), "" if len(saved) == 1 else "es",
                 "s" if len(saved) == 1 else "",
                 name, ", ".join("%d '%s'" % s for s in saved)))
        print("  After the uninstall they still name the effect. What the "
              "pedal does with a patch whose effect is missing has not been "
              "tested here: reinstall the effect before you select one of "
              "them.")
    else:
        print("pedal_diy: no saved patch uses '%s'" % name)
    if patch_uses(parsed, eid):
        die("the CURRENT patch ('%s') uses '%s', so its code may be running "
            "right now. Select a patch without it first, then retry. "
            "Nothing was changed." % (parsed[0], name))
    return saved


# --------------------------------------------------------------- the transfer

def _connect(port=None, expect_model=None):
    """Open ONE connection this process owns end to end. Returns the zoomzt2
    pedal object (for its port pair and grammar helpers). Without `port`
    (--port) more than one MS Plus port is refused before anything opens and
    the one port is opened; with it, exactly the pinned port is opened, or
    the pin refuses (pedal_common.connect_pedal). Refusals exit 2."""
    import zoomzt2
    import pedal_common
    pedal = zoomzt2.zoomzt2()
    with _guard_refusals():
        # the only line that opens a port
        pedal_common.connect_pedal(pedal, port, expect_model)
    return pedal


@contextlib.contextmanager
def _guard_refusals():
    """pedal_common's guards (the which-pedal and autosave checks) refuse
    with sys.exit(<message>), which exits 1; this tool's refusals before
    any write exit EXIT_REFUSED (2). Print the message and exit 2 instead.
    A numeric exit (a die() from inside the block) passes through."""
    try:
        yield
    except SystemExit as e:
        if isinstance(e.code, str):
            sys.stderr.write(e.code.rstrip("\n") + "\n")
            sys.exit(EXIT_REFUSED)
        raise


def _autosave_off(pedal, expect_model=None, patch_scan=None,
                  model_check=None, port=None):
    """Identify the pedal, then force autosave OFF and require the pedal's ACK
    (both fail-closed). A binary install itself never writes a patch, but the
    audition that follows can if autosave silently saves it; enforcing it here
    means even a session that skipped safe_connect.py has the invariant
    confirmed before any write.

    The identity check inside assert_autosave_off also refuses when more than
    one MS Plus pedal is connected: every message is addressed to the family
    byte 0x6E with no model byte, so with two pedals an install aimed at one
    can land on the other. `expect_model` (--expect-model) pins the model;
    with `port` (--port) the check runs on that pinned port instead, and the
    identity request is the first message sent on it.

    `patch_scan` (uninstall only) runs while editor mode is still on, before
    PC mode: the patch reads are made in the same state as the autosave
    check. Editor mode is left whether the scan passes or refuses.

    `model_check` (target_gate(), uploads only) is called with the model
    name the pedal gave, before PC mode and before any file is sent."""
    import pedal_common
    # exits 2 unless the pedal is a KNOWN (and, with --expect-model, the
    # EXPECTED) model AND ACKs autosave = 0
    with _guard_refusals():
        info = pedal_common.assert_autosave_off(pedal,
                                                expect_model=expect_model,
                                                port=port)
    print("pedal_diy: autosave OFF, confirmed by the pedal's own ACK")
    if isinstance(info, dict) and \
            (info.get("name") or "").upper() == "MS-200D+":
        # On this model the menu followed this message once (SAFETY.md,
        # "Before anything else"); the menu is the check that counts.
        print("pedal_diy: on an MS-200D+ the menu's AUTO SAVE has followed "
              "this message only once. Check that AUTO SAVE is OFF in the "
              "pedal's menu before you put an effect in a patch.")
    try:
        if model_check is not None:
            model_check(info["name"])
        if patch_scan is not None:
            patch_scan()
    finally:
        pedal_common.editor_off(pedal)
    return info.get("name") if isinstance(info, dict) else None


def _leave_pcmode(sess, why):
    """Exit PC mode after a refusal or a verified-safe abort: the pedal is
    unchanged, so leaving is unconditionally safe. If even this fails, say
    what the USB-icon-only screen means and name the cure."""
    try:
        sess.pcmode_off()
        print("pedal_diy: PC mode exited on the %s path - the pedal is back "
              "on its own screen." % why)
    except Exception:
        print("pedal_diy: WARNING - could not exit PC mode after the %s. If "
              "the pedal shows only the USB icon, run `pedal_diy.py rescue`."
              % why)


@contextlib.contextmanager
def _refusals_leave_pcmode(sess):
    """Every refusal (a SystemExit from die()) raised inside this block,
    after pcmode_on() and BEFORE the first write, leaves PC mode before it
    propagates, exit code unchanged. A refusal has changed nothing, and a
    pedal left in PC mode makes the next tool's autosave check refuse (in PC
    mode the pedal never answers it). Never wrap a write in this: a
    transfer that fails mid-way must NOT be followed by PC-mode-off."""
    try:
        yield
    except SystemExit:
        _leave_pcmode(sess, "refusal")
        raise


def _compute_flst(pedal, sess, op, path, eid, name):
    """Download the current effect list, compute the new one offline, and
    VALIDATE it before anything is written. Returns (flst_old, flst_new,
    files) or dies fail-closed. `files` is [(pedal-name, bytes)] to upload,
    icon first (install only). The caller wraps it in
    _refusals_leave_pcmode, so a refusal here leaves PC mode."""
    import file_session as fs
    import flst_check
    import zoomzt2

    flst_old = sess.download(fs.FLST_NAME)
    sess.close()

    ok, problems, entries = flst_check.validate_flst(flst_old)
    if not ok:
        die("the effect list currently ON THE PEDAL does not validate - "
            "refusing to edit it (%s). Back up and investigate before any "
            "write." % "; ".join(problems), EXIT_REFUSED)

    base = os.path.basename(path)
    # DIY-versus-DIY collision gate (install only; ADDITIVE, fail-closed).
    # Uninstall is exempt by design: a colliding effect must always be
    # REMOVABLE, exactly like the envelope gate's uninstall exemption.
    if op == "install":
        collisions = check_resident_collisions(entries, base, eid)
        if collisions:
            log(op, path, eid, name, "REFUSED-COLLISION")
            die("refusing to install %s over the pedal's resident effects: "
                "%s" % (base, "; ".join(collisions)), EXIT_REFUSED)
    # Grammar edits run on the canonical first 8502 bytes; the result is
    # padded back to the length of the list the pedal actually holds
    # (pad_to_native). A factory-fresh pedal's list is LARGER than the
    # grammar's fixed 8502 (12324 B on the MS-70CDR+, all zero past the real
    # catalogue), so without the pad an install there would silently shrink
    # the file - preserve the native size instead, never truncate.
    canon = bytes(flst_old[:flst_check.FLST_SIZE])
    if op == "install":
        # The new entry goes into the section of the file's HEADER group
        # byte, whatever the id's top byte. zoomzt2's own list grammar files
        # by the id's top byte; only with the group patch
        # (tools-pedal/patches/zoom-zt2-group.patch) does it file by the
        # header. So a file whose two bytes differ is refused on an
        # unpatched clone, and in every case the computed list must hold
        # the new entry in the header's section.
        hdr_group = require_group_patch_if_needed(path, eid)
        flst_new = flst_check.pad_to_native(
            pedal.add_effect_from_filename(canon, path), len(flst_old))
        good, problems = flst_check.expect_single_add(flst_old, flst_new, base)
        if good:
            added, _removed = flst_check.diff_entries(flst_old, flst_new)
            if added[0][0] != hdr_group:
                good, problems = False, [
                    "the new entry sits in section %d, the file's group "
                    "byte is %d" % (added[0][0], hdr_group)]
    else:
        flst_new = flst_check.pad_to_native(
            zoomzt2.zoomzt2().remove_effect(canon, base), len(flst_old))
        good, problems = flst_check.expect_single_remove(flst_old, flst_new, base)
    if not good:
        die("the computed new effect list is not a clean single-entry %s "
            "(%s) - refusing to write it" % (op, "; ".join(problems)),
            EXIT_REFUSED)

    files = []
    if op == "install":
        with open(path, "rb") as f:
            zd2 = f.read()
        zic_path = os.path.splitext(path)[0] + ".ZIC"
        with open(zic_path, "rb") as f:
            zic = f.read()
        # icon first, effect second (files-then-list order in the engine)
        files = [(os.path.basename(zic_path), zic), (base, zd2)]
    return flst_old, flst_new, files


def _execute(pedal, sess, op, path, eid, name, margin=None,
             skip_model_check=False, model=None):
    """Compute+validate the effect list, run the transfer, report. Assumes
    `sess` is already in PC mode. `pedal` is only used for its ZT2 grammar
    helpers (add_effect_from_filename). Returns an exit code. This is the
    testable core - it opens no port, so install_selftest.py drives it
    against the mock pedal end to end."""
    import file_session as fs

    # every refusal before the first write leaves PC mode (the pedal is
    # unchanged), so the next tool's pre-flight is not stranded
    with _refusals_leave_pcmode(sess):
        if op == "install":
            require_clean_envelope(path, skip_model_check)
            require_clean_zic(os.path.splitext(path)[0] + ".ZIC")
            require_load_limit(path, op, eid, name)
        flst_old, flst_new, files = _compute_flst(pedal, sess, op, path,
                                                  eid, name)

    # uninstall needs the pedal filenames (effect + its icon)
    base = os.path.basename(path)
    zic_base = os.path.splitext(base)[0] + ".ZIC"

    log(op, path, eid, name, "RUN")
    print("pedal_diy: %s %s (id 0x%08x, name '%s') - verified DIY, "
          "one connection, timeout-guarded" % (op, base, eid, name))

    try:
        if op == "install":
            result = fs.install_effect(sess, files, flst_old, flst_new,
                                       margin=margin)
        else:
            result = fs.uninstall_effect(sess, [base, zic_base],
                                         flst_old, flst_new)
    except fs.RefusedBeforeWrite as e:
        sys.stderr.write("pedal_diy: REFUSED - %s\n" % e)
        log(op, path, eid, name, "REFUSED")
        _leave_pcmode(sess, "refusal")
        return EXIT_REFUSED
    except fs.TransferAborted as e:
        print("pedal_diy: transfer did NOT complete, but the pedal was "
              "verified SAFE - nothing was changed.")
        print("  reason: %s" % e)
        log(op, path, eid, name, "SAFE-ABORT")
        # verified safe and unchanged, so leave PC mode too
        _leave_pcmode(sess, "safe abort")
        return EXIT_SAFE_ABORT
    except fs.PedalUnresolved as e:
        # The TRANSFER UNRESOLVED banner has already been printed by the
        # engine. Do NOT disconnect abruptly or advise a reboot.
        log(op, path, eid, name, "UNRESOLVED")
        print("pedal_diy: run `pedal_diy.py rescue` now, before anything "
              "else (a power-cycle ends that attempt). Details: %s" % e)
        return EXIT_UNRESOLVED

    sess.pcmode_off()
    if op == "install":
        print("pedal_diy: installed and read-back-verified (%d effect-list "
              "retr%s). Now, in order (SAFETY.md):"
              % (result["flst_retries"],
                 "y" if result["flst_retries"] == 1 else "ies"))
        if (model or "").upper() == "MS-200D+":
            print("  0. On an MS-200D+: check that AUTO SAVE is OFF in the "
                  "pedal's menu before you put the effect in a patch.")
        print("  1. A build you are still testing: audition it in a scratch "
              "patch and NEVER save the patch.")
        print("  2. A released effect you trust may be saved into patches, "
              "but keep the boot patch (the one the pedal starts on) "
              "stock-only until you have played the effect through.")
        print("  3. Replacing it later? UNINSTALL FIRST (or the new upload "
              "is refused because the name already exists).")
        print("  4. Uninstall test builds at the end of the session; leave "
              "only effects you trust.")
    else:
        print("pedal_diy: uninstalled and effect-list-verified. Confirm it "
              "is gone: tools-pedal/readback.py %s <out> reports ABSENT."
              % base)
    log(op, path, eid, name, "DONE")
    return EXIT_OK


def _session_log(line):
    """The transfer engine's log lines that a user should see. The engine
    logs every message it sends and receives; only the free-space gate's
    verdict is worth printing on a normal run, because it shows that the
    gate read the pedal's free space."""
    if line.startswith("free space OK"):
        print("pedal_diy: " + line)


def _run_transfer(op, path, eid, name, margin=None, expect_model=None,
                  skip_model_check=False, port=None):
    """The single-connection transfer. Returns an exit code. `margin` is
    the free-space override in bytes (None = the default), floor-checked
    by main() and again by the engine. `expect_model` is --expect-model,
    `port` is --port. `skip_model_check` is --skip-model-check: the target
    checks warn instead of refusing."""
    import file_session as fs

    pedal = _connect(port, expect_model)
    transport = fs.MidoTransport(pedal.inport, pedal.outport)
    sess = fs.FileSession(transport, log=_session_log)
    scan = None
    if op == "uninstall":
        def scan():
            try:
                check_patches(transport, eid, name)
            except SystemExit:
                log(op, path, eid, name, "REFUSED-PATCH-SCAN")
                raise
    gate = (target_gate(path, skip=skip_model_check)
            if op != "uninstall" else None)
    try:
        model = _autosave_off(pedal, expect_model, patch_scan=scan,
                              model_check=gate, port=port)
        sess.pcmode_on()
        if op == "writetest":
            return _writetest(sess, path, eid, name, margin=margin,
                              skip_model_check=skip_model_check)
        return _execute(pedal, sess, op, path, eid, name, margin=margin,
                        skip_model_check=skip_model_check, model=model)
    finally:
        if pedal.is_connected():
            pedal.disconnect()


def _writetest(sess, path, eid, name, margin=None, skip_model_check=False):
    """The effect-list-free write exercise: upload + readback-verify + delete
    a DIY binary WITHOUT ever computing or writing the effect list; the list
    is read back before and after only to PROVE it never changed. This is
    the testable core - it opens no port, so install_selftest.py drives it
    against the mock pedal end to end."""
    import file_session as fs
    import flst_check

    base = os.path.basename(path)
    # every refusal before the first write leaves PC mode
    with _refusals_leave_pcmode(sess):
        require_clean_envelope(path, skip_model_check)
        require_load_limit(path, "writetest", eid, name)
        flst_old = sess.download(fs.FLST_NAME)
        sess.close()
        ok, problems, entries = flst_check.validate_flst(flst_old)
        if not ok:
            die("the effect list currently ON THE PEDAL does not validate - "
                "refusing any write while it reads back broken (%s)"
                % "; ".join(problems), EXIT_REFUSED)
        if any(e[1] == base for e in entries):
            die("'%s' is REFERENCED by the pedal's effect list - the write "
                "test deletes its file at the end, which would strand that "
                "entry. Use a DIY effect the pedal's list does not know."
                % base, EXIT_REFUSED)

    with open(path, "rb") as f:
        data = f.read()

    log("writetest", path, eid, name, "RUN")
    print("pedal_diy: writetest %s (id 0x%08x, name '%s') - upload, "
          "readback-verify, delete; the effect list is never written"
          % (base, eid, name))
    try:
        fs.writetest_effect(sess, base, data, flst_old, margin=margin)
    except fs.RefusedBeforeWrite as e:
        sys.stderr.write("pedal_diy: REFUSED - %s\n" % e)
        log("writetest", path, eid, name, "REFUSED")
        _leave_pcmode(sess, "refusal")
        return EXIT_REFUSED
    except fs.TransferAborted as e:
        print("pedal_diy: write test did NOT complete, but the pedal was "
              "verified SAFE - nothing was changed.")
        print("  reason: %s" % e)
        log("writetest", path, eid, name, "SAFE-ABORT")
        _leave_pcmode(sess, "safe abort")
        return EXIT_SAFE_ABORT
    except fs.PedalUnresolved as e:
        # The TRANSFER UNRESOLVED banner has already been printed by the
        # engine.
        log("writetest", path, eid, name, "UNRESOLVED")
        print("pedal_diy: run `pedal_diy.py rescue` now, before anything "
              "else (a power-cycle ends that attempt). Details: %s" % e)
        return EXIT_UNRESOLVED

    sess.pcmode_off()
    print("pedal_diy: write test PASSED - %d bytes uploaded, read back "
          "byte-identical, deleted, verified absent; the effect list read "
          "back byte-identical throughout." % len(data))
    log("writetest", path, eid, name, "DONE")
    return EXIT_OK


def _rescue(argv):
    """Close a wedged file session and verify the effect list is intact.

    This is the tool to run after a transfer failed and told you to. It sends
    the file-session close sequence (unwedging a mid-transfer pedal), then
    reads the effect list back and validates it. If you pass a known-good
    FLST_SEQ.ZT2 AND the on-pedal list is invalid or differs, it offers to
    rewrite it through the same guarded, retrying path an install uses.

    --remove FILE.ZD2 additionally removes that effect (and its companion
    .ZIC) from the pedal, but only once the effect list reads back valid AND
    only if FILE.ZD2's basename is not one of its entries - i.e. it is an
    orphan the failed transfer left behind, never a file the list still
    references (use `uninstall` for that). Refuses up front unless FILE.ZD2
    classifies as one of your own DIY effects, the same gate every other
    upload/delete path here uses.
    """
    import file_session as fs
    import flst_check

    good_path = None
    remove_path = None
    expect_model = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--remove":
            i += 1
            if i >= len(argv):
                die("--remove needs a path", EXIT_REFUSED)
            remove_path = argv[i]
        elif a == "--expect-model":
            i += 1
            if i >= len(argv):
                die("--expect-model needs a value", EXIT_REFUSED)
            expect_model = argv[i]
        elif a == "--write-back":
            pass
        elif a.startswith("--"):
            die("rescue: unknown flag %r (known: --remove FILE, "
                "--write-back, --expect-model MODEL)" % a, EXIT_REFUSED)
        elif good_path is None:
            good_path = a
        i += 1
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import pedal_common
    if expect_model is not None:
        known = pedal_common.known_model_names()
        if expect_model.upper() not in {k.upper() for k in known}:
            die("--expect-model %r is not a known model. Known: %s"
                % (expect_model, ", ".join(known)), EXIT_REFUSED)
    good = None
    if good_path:
        with open(good_path, "rb") as f:
            good = f.read()
        ok, problems, _ = flst_check.validate_flst(good)
        if not ok:
            die("the known-good FLST you passed does not itself validate "
                "(%s)" % "; ".join(problems), EXIT_REFUSED)

    remove_names = None
    if remove_path:
        allow, eid, name, reasons = classify(remove_path)
        if not allow:
            die("--remove target '%s' is not a removable DIY effect (%s) - "
                "refusing; rescue never touches anything that could be a "
                "stock effect" % (os.path.basename(remove_path),
                                  "; ".join(reasons)), EXIT_REFUSED)
        base = os.path.basename(remove_path)
        remove_names = [os.path.splitext(base)[0] + ".ZIC", base]

    # Rescue runs WITHOUT the autosave pre-flight (a wedged pedal cannot
    # answer it), yet it can rewrite the effect list and delete files. So
    # the port-count check, which needs no answer from the pedal, always
    # runs: with two MS Plus pedals connected a rescue could land on the
    # wrong one. The identity check runs only when a model was named,
    # because a pedal stuck in PC mode cannot answer it.
    with _guard_refusals():
        pedal_common.assert_single_pedal_port()
    pedal = _connect()
    if expect_model is not None:
        with _guard_refusals():
            pedal_common.assert_pedal_identity(pedal,
                                               expect_model=expect_model)
    sess = fs.FileSession(fs.MidoTransport(pedal.inport, pedal.outport),
                          log=lambda line: print("  " + line))
    try:
        return _rescue_session(sess, good, good_path, remove_names,
                               "--write-back" in argv)
    finally:
        if pedal.is_connected():
            pedal.disconnect()


def _rescue_session(sess, good, good_path, remove_names, write_back):
    """The connection-free core of rescue, so install_selftest can drive it
    against the mock pedal (as it drives _execute). Operates on an
    already-open session: unwedge, read the effect list back, validate it,
    optionally remove a named orphan, optionally rewrite from a known-good
    copy. Returns an exit code."""
    import file_session as fs
    import flst_check

    try:
        sess.pcmode_on()
    except fs.TransferTimeout:
        # A pedal WEDGED mid-file-session does not answer a new PC-mode
        # command until its open session is closed. Do NOT give up here: the
        # close sequence below is exactly what clears that wedge, and it is
        # unreachable if pcmode_on hard-fails first. (pedal #1, 2026-07-18:
        # rescue died at this line and could not recover a real wedge.) A
        # prior transfer already left the pedal in PC mode, so the close
        # still lands.
        print("  PC-mode not acknowledged; the pedal may be wedged "
              "mid-session - sending the close sequence anyway")
    print("pedal_diy rescue: closing any open file session...")
    acked = sess.abort()
    print("  close sequence %s"
          % ("ACKNOWLEDGED" if acked else "SENT (no ack)"))
    try:
        on_pedal = sess.download(fs.FLST_NAME)
        sess.close()
    except fs.TransferError as e:
        print("pedal_diy rescue: could not read the effect list back "
              "(%s); the file API is still not responding. There is no "
              "known next step: nothing says a power-cycle is safe, and "
              "nothing says waiting helps. Write down the state (SAFETY.md, "
              "'If the pedal misbehaves')." % e)
        return EXIT_UNRESOLVED
    ok, problems, entries = flst_check.validate_flst(on_pedal)
    if ok:
        print("pedal_diy rescue: effect list reads back VALID (%d entries)."
              % len(entries))
        if good is not None and on_pedal != good:
            print("  (it differs from the known-good file you passed, but "
                  "it is structurally valid; not rewriting.)")
        if remove_names is not None:
            registered = {e[1] for e in entries}
            if remove_names[1] in registered:
                print("pedal_diy rescue: --remove target '%s' IS "
                      "registered in the valid effect list - this is NOT "
                      "an orphan. Not touching it; run "
                      "'pedal_diy.py uninstall' instead if you mean to "
                      "remove it." % remove_names[1])
            else:
                for nm in remove_names:
                    if sess.file_check(nm):
                        sess.delete(nm)
                        sess.close()
                        still_present = sess.file_check(nm)
                        sess.close()
                        if still_present:
                            print("pedal_diy rescue: '%s' still present "
                                  "after a delete attempt. The effect "
                                  "list reads back valid, but this file's "
                                  "state is unknown; write down the state "
                                  "before any power-cycle." % nm)
                            return EXIT_UNRESOLVED
                        print("pedal_diy rescue: removed orphan file "
                              "'%s'." % nm)
                    else:
                        sess.close()   # every file_check gets its file_close
                        print("pedal_diy rescue: '%s' was not on the "
                              "pedal (nothing to remove)." % nm)
        print("pedal_diy rescue: the pedal is safe to power-cycle.")
        # Leave PC mode symmetrically. Found on hardware: without this,
        # rescue leaves the pedal in PC mode, PC mode mutes the pedal's
        # parameter ACKs, and the NEXT tool's autosave pre-flight
        # refuses (fail-closed, but a needless stop). zoomzt2's
        # disconnect() cannot cover it because PC mode was entered
        # through the session, so zoomzt2's own flag was never set.
        sess.pcmode_off()
        return EXIT_OK

    print("pedal_diy rescue: the effect list on the pedal is NOT valid:")
    for p in problems:
        print("    - %s" % p)
    if good is None:
        print("  Before any power-cycle, re-run rescue with a known-good "
              "FLST_SEQ.ZT2 (e.g. from your backup) to rewrite it.")
        return EXIT_UNRESOLVED

    # Write-back is a real mutation; require explicit confirmation.
    if not write_back:
        print("  A known-good FLST was supplied. To rewrite the effect "
              "list from it, re-run with --write-back, before any "
              "power-cycle. The write is timeout-guarded and retried, and "
              "verified by readback.")
        return EXIT_UNRESOLVED
    print("pedal_diy rescue: rewriting the effect list from %s ..."
          % os.path.basename(good_path))
    try:
        fs.replace_flst(sess, on_pedal, good)
    except (fs.PedalUnresolved, fs.TransferError) as e:
        # PedalUnresolved: the write window failed (banner already shown).
        # TransferError: a read-only pre-window check failed (link, space,
        # or the list changed under us) - no write happened.
        print("pedal_diy rescue: rewrite did not complete (%s). Write down "
              "the state before anything else; nothing says a power-cycle "
              "is safe now." % e)
        return EXIT_UNRESOLVED
    sess.pcmode_off()
    print("pedal_diy rescue: effect list rewritten and verified. Safe to "
          "power-cycle now.")
    return EXIT_OK


def main(argv):
    # --skip-model-check, LEADING (before --free-margin-kb when both are
    # given). Anywhere else it is refused, so it is always a deliberate,
    # visible choice at the start of the command.
    skip_model_check = bool(argv) and argv[0] == SKIP_MODEL_CHECK_FLAG
    if skip_model_check:
        argv = argv[1:]
        after = argv[2:] if argv[:1] == [FREE_MARGIN_FLAG] else argv
        if after[:1] not in (["install"], ["writetest"]):
            die("%s applies only to install and writetest"
                % SKIP_MODEL_CHECK_FLAG, EXIT_REFUSED)
    if SKIP_MODEL_CHECK_FLAG in argv:
        die("%s must be the FIRST argument (e.g. %s install FILE.ZD2); "
            "nothing was sent to the pedal"
            % (SKIP_MODEL_CHECK_FLAG, SKIP_MODEL_CHECK_FLAG), EXIT_REFUSED)
    # --free-margin-kb N, LEADING: the free-space margin override. Parsed
    # and floor-checked before anything else, so a too-low value is refused
    # with no pedal contact at all (file_session.UPLOAD_MARGIN_FLOOR).
    margin = None
    margin_kb = None
    default_kb = floor_kb = None
    if argv and argv[0] == FREE_MARGIN_FLAG:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import file_session as fs
        # read from the constants, never written out again below, so the
        # messages can never drift from what the gate actually enforces
        floor_kb = fs.UPLOAD_MARGIN_FLOOR // 1024
        default_kb = fs.UPLOAD_MARGIN // 1024
        # every refusal here is a pre-contact refusal: die() with
        # EXIT_REFUSED (2), as the module docstring promises to scripts
        if len(argv) < 2 or not argv[1].isdigit():
            die("%s needs a whole number of KB (floor %d KB, default "
                "%d KB), e.g. %s 64 install FILE.ZD2"
                % (FREE_MARGIN_FLAG, floor_kb, default_kb, FREE_MARGIN_FLAG),
                EXIT_REFUSED)
        margin_kb = int(argv[1])
        if margin_kb * 1024 < fs.UPLOAD_MARGIN_FLOOR:
            die("%s %d is below the floor of %d KB. The margin covers the "
                "effect list an install rewrites (up to 12,324 bytes), so "
                "it is never set lower. Nothing was sent to the pedal."
                % (FREE_MARGIN_FLAG, margin_kb, floor_kb), EXIT_REFUSED)
        margin = margin_kb * 1024
        argv = argv[2:]
        if not argv or argv[0] not in ("install", "writetest"):
            die("%s applies only to install and writetest"
                % FREE_MARGIN_FLAG, EXIT_REFUSED)
    if not argv or argv[0] not in ("install", "uninstall", "writetest",
                                   "classify", "rescue"):
        sys.exit(__doc__)
    op = argv[0]

    if op == "rescue":
        return _rescue(argv[1:])

    if len(argv) < 2:
        sys.exit(__doc__)
    path = argv[1]
    rest = argv[2:]
    dry = "--dry-run" in rest
    # --expect-model MODEL: refuse unless the connected pedal is that model.
    # Validated against the known-model table here, so a typo fails before
    # any pedal contact instead of silently disabling the check.
    expect_model = None
    if "--expect-model" in rest:
        i = rest.index("--expect-model")
        if i + 1 >= len(rest):
            die("--expect-model needs a MODEL (e.g. MS-70CDR+, MS-50G+, "
                "MS-80IR+, MS-60B+, MS-200D+)", EXIT_REFUSED)
        expect_model = rest[i + 1]
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pedal_common
        known = pedal_common.known_model_names()
        if expect_model.upper() not in {k.upper() for k in known}:
            die("--expect-model %r is not a known model. Known: %s"
                % (expect_model, ", ".join(known)), EXIT_REFUSED)
    # --port "<exact name>": open exactly that MIDI port (for a computer
    # with more than one MS Plus pedal). Only with --expect-model, which is
    # then checked on that port; refused here, before any pedal contact,
    # when either is missing, given twice or empty. Whether the name is
    # listed is decided by pedal_common.connect_pedal before anything opens.
    port = None
    if rest.count("--port") > 1 or rest.count("--expect-model") > 1:
        die("--port and --expect-model may each be given once",
            EXIT_REFUSED)
    if "--port" in rest:
        i = rest.index("--port")
        if i + 1 >= len(rest) or not rest[i + 1] \
                or rest[i + 1].startswith("-"):
            die("--port needs the exact port name, in quotes",
                EXIT_REFUSED)
        port = rest[i + 1]
        if expect_model is None:
            die("--port needs --expect-model too; nothing was sent to the "
                "pedal", EXIT_REFUSED)

    allow, eid, name, reasons = classify(path)

    if op == "classify":
        verdict = "DIY-OK (would be allowed)" if allow else "REFUSED"
        print("%s: id=0x%08x name=%s -> %s" % (os.path.basename(path), eid, name, verdict))
        for r in reasons:
            print("  - %s" % r)
        return EXIT_OK if allow else EXIT_CLASSIFY_REFUSED

    if not allow:
        for r in reasons:
            sys.stderr.write("pedal_diy:   %s\n" % r)
        log(op, path, eid, name, "REFUSED")
        die("'%s' (id 0x%08x, name '%s') is not a removable/installable DIY "
            "effect. Use zoomzt2 directly, confirming each command yourself."
            % (os.path.basename(path), eid, name))

    # --include-zic is MANDATORY (SAFETY.md): without it an install leaves a
    # BLANK tile in the effect browser (the browser renders icons, not names)
    # and an uninstall ORPHANS the .ZIC on the pedal, so the file census would
    # not return to the opening baseline. On INSTALL the icon must exist to be
    # uploaded.
    if op == "install":
        zic_path = os.path.splitext(path)[0] + ".ZIC"
        if not os.path.isfile(zic_path):
            log(op, path, eid, name, "REFUSED-NO-ZIC")
            die("no companion icon next to the effect: %s. An install without "
                "it leaves a BLANK, unidentifiable tile in the effect browser "
                "(SAFETY.md). Rebuild the effect to generate the .ZIC."
                % os.path.basename(zic_path))

    # The upload paths (_execute install, _writetest) re-check this before
    # sending bytes; checking here too means a dry run gives the verdict
    # and a real run refuses before any pedal contact.
    if op in ("install", "writetest"):
        require_clean_envelope(path, skip_model_check)
        require_load_limit(path, op, eid, name, announce=True)
    if op == "install":
        require_clean_zic(os.path.splitext(path)[0] + ".ZIC")
        require_group_patch_if_needed(path, eid)
    if margin is not None:
        # the override is a deliberate act: say it and log it
        print("pedal_diy: free-space margin OVERRIDDEN to %d KB (default %d "
              "KB, floor %d KB)" % (margin_kb, default_kb, floor_kb))
        log(op, path, eid, name, "FREE-MARGIN-OVERRIDE %d KB" % margin_kb)
    if skip_model_check:
        # the override is a deliberate act: say it and log it
        print("pedal_diy: %s given - the target and group checks only warn; every "
              "other check stays on (%s)" % (SKIP_MODEL_CHECK_FLAG,
                                             SKIP_MODEL_CHECK_DOC))
        log(op, path, eid, name, "SKIP-MODEL-CHECK")

    if dry:
        if op != "uninstall" and expect_model:
            # the per-model target check needs the pedal's model; with
            # --expect-model a dry run can give its verdict too
            target_gate(path, skip=skip_model_check)(expect_model)
        print("pedal_diy: DRY-RUN - checks PASSED for %s (id 0x%08x, name '%s')"
              % (os.path.basename(path), eid, name))
        if op == "writetest":
            print("pedal_diy: would upload, readback-verify and delete over "
                  "one timeout-guarded connection; the effect list is never "
                  "written.")
        else:
            print("pedal_diy: would %s over one timeout-guarded connection, "
                  "validating the new effect list offline before any write."
                  % op)
        if op == "uninstall":
            # the dry run never touches the pedal, so it cannot read the
            # patches; it says what the real run will do with them
            print("pedal_diy: the real uninstall first reads every saved "
                  "patch and the current patch (reads only), lists the saved "
                  "patches that use this effect, and refuses if the current "
                  "patch uses it.")
        log(op, path, eid, name, "DRY-RUN-OK")
        return EXIT_OK

    return _run_transfer(op, path, eid, name, margin=margin,
                         expect_model=expect_model,
                         skip_model_check=skip_model_check, port=port)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
