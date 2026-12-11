#!/usr/bin/env python3
"""Full MS Plus backup: download every file and patch memory off the pedal.

Downloads, into <output-dir>:
  - every file on the pedal (effects .ZD2/.ZIC/.ZIR, FLST_SEQ.ZT2, ...)
    into <output-dir>/files/
  - every patch memory slot as PATCH_NNN.ZPTC
  - disk usage figure into disk-usage.txt
  - the raw wire log of the enumeration walk into walk-wire.log

Read-only towards the pedal apart from the pcmode enter/leave handshake
and, with `--expect-model`, the MIDI identity request.
This can take many minutes (150+ files over 512-byte SysEx blocks).

COMPLETENESS GATE: the wildcard directory listing can end early. It
happened on my pedal: a walk once returned only the first six entries (the
system files), reported end-of-listing right before the first effect file,
and a plain re-run listed everything. The cause is unknown and transient,
so the protection cannot depend on knowing it: after the walk, this tool
downloads FLST_SEQ.ZT2 (the pedal's own effect list) and requires every
registered effect's .ZD2 and .ZIC to appear in the walk result. A short
walk is retried once after a file-session close (the zoom-zt2 GUI closes
around its walk the same way); if it is still short, the tool FAILS LOUDLY
and never prints "Backup complete." A backup cannot look complete without
being complete. One known exception, exact-named (RESIDENT_NO_FILE below):
BPM_MDL.ZD2 is registered in the effect list but built into the pedal with
no file of its own (docs/effect-ids.md), so its absence from the walk is
expected. Every other missing .ZD2, and a missing effect list, is a hard
failure.

A missing icon (.ZIC) is not, when the pedal confirms it: a pedal can lack
an icon file for a registered effect, and the backup should still be taken.
The walk is retried once; each icon still absent after that is asked for
by name (file_check, read-only). If the pedal has it, the walk was short
and the backup FAILS. If not, it is named in a warning and in
icons-absent.txt in the output dir, and the backup completes. A run that
finds no icon absent removes an icons-absent.txt left in a resumed folder.

Resumable: files that already exist (non-empty) in the output dir are
skipped, so a killed run can simply be restarted.

IMPORTANT: leave the pedal alone while this runs. The transfer library
blocks forever on a lost connection, so rebooting or unplugging the pedal
hangs the backup (kill it and restart; resume makes that cheap).

WHICH PEDAL: the tool refuses before it opens any port when more than one
MS Plus pedal is connected, because it connects to the first port with a
Zoom name and could back up the wrong pedal. Unplug the others, or name
the pedal's port with `--port "<exact name>"`: then exactly that port is
opened, and `--expect-model` is required with it. With `--expect-model
MODEL` it also asks the pedal which model it is and refuses unless it is
that model; use it whenever you own more than one. `--port` is refused
without `--expect-model`, and when the name is not listed exactly once as
an MS Plus input and output (the names are those mido.get_input_names()
prints).

Usage:
  .venv/bin/python3 tools-pedal/backup_pedal.py <output-dir>
  .venv/bin/python3 tools-pedal/backup_pedal.py <output-dir> --expect-model MS-70CDR+
  .venv/bin/python3 tools-pedal/backup_pedal.py <output-dir> --port "<exact port name>" --expect-model MS-70CDR+
  .venv/bin/python3 tools-pedal/backup_pedal.py --selftest   # gate logic only,
                                                             # never touches a pedal

Pedal-touching: read-only apart from the pcmode enter/leave handshake
and, with `--expect-model`, the MIDI identity request.

Exit codes: 0 = backup complete; 2 = refused before any pedal contact or
by the which-pedal check (more than one MS Plus pedal without `--port`, a
`--port` the pin refuses, an unknown device, another model than
`--expect-model`), nothing read; any other non-zero =
the backup failed or is incomplete.
"""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "zoom-zt2"))
sys.path.insert(0, str(ROOT / "tools"))

import zoomzt2  # noqa: E402
import pedal_common  # noqa: E402

USAGE_ERROR = "usage"

# The options that pick and check the pedal (a script driving this tool may
# read this line to know the tool takes them).
PIN_OPTIONS = ("--port", "--expect-model")

# Registered in the effect list but built into the pedal: no .ZD2 file
# exists for it on the MS-70CDR+ or MS-50G+ (docs/effect-ids.md). Its .ZIC
# file does exist and is still required. If a firmware update ever adds
# another built-in entry, the gate fails loudly on it and this tuple gets
# extended deliberately.
RESIDENT_NO_FILE = ("BPM_MDL.ZD2",)

WALK_ATTEMPTS = 2

ICONS_ABSENT_FILE = "icons-absent.txt"


def walk_is_complete(names, flst_data):
    """The completeness gate, as a pure function.

    names: the filenames the wildcard walk returned.
    flst_data: raw FLST_SEQ.ZT2 bytes downloaded from the pedal.
    Returns (ok:bool, missing:list[str], n_entries:int). `missing` holds the
    effect files (.ZD2) and the effect list the walk lacks; icons are not
    counted here (icons_absent). Fail-closed: an effect list that does not
    validate returns ok=False with the problem text.
    """
    import flst_check

    ok, problems, entries = flst_check.validate_flst(flst_data)
    if not ok:
        return False, ["the effect list itself does not validate: "
                       + "; ".join(problems)], 0

    have = {n.upper() for n in names}
    missing = []
    if "FLST_SEQ.ZT2" not in have:
        missing.append("FLST_SEQ.ZT2")
    for _group, fname, _ver, _eid, _inst in entries:
        fname = fname.upper()
        stem = fname[:-4] if fname.endswith(".ZD2") else fname
        if fname not in have and fname not in RESIDENT_NO_FILE:
            missing.append(fname)
    return not missing, missing, len(entries)


def icons_absent(names, flst_data):
    """The icons (.ZIC) of registered effects that the walk lacks, as a
    sorted list. A pure function; an effect list that does not validate
    gives [] (walk_is_complete refuses it)."""
    import flst_check

    ok, _problems, entries = flst_check.validate_flst(flst_data)
    if not ok:
        return []
    have = {n.upper() for n in names}
    absent = set()
    for _group, fname, _ver, _eid, _inst in entries:
        fname = fname.upper()
        stem = fname[:-4] if fname.endswith(".ZD2") else fname
        if stem + ".ZIC" not in have:
            absent.add(stem + ".ZIC")
    return sorted(absent)


def confirm_icons_absent(absent, exists):
    """Split the icons the walk lacked by asking the pedal for each by name.
    `exists(name)` is True when the pedal has the file. Returns (confirmed
    absent, present on the pedal); any of the second kind means the walk was
    short. A pure function apart from `exists`."""
    confirmed, on_pedal = [], []
    for name in absent:
        (on_pedal if exists(name) else confirmed).append(name)
    return confirmed, on_pedal


def _file_present(pedal, name):
    """Does the pedal have this file? Read-only: file_check, then a
    file-session close (harmless when nothing is open)."""
    try:
        return bool(pedal.file_check(name))
    finally:
        pedal.file_close()


def record_icons_absent(outdir, confirmed):
    """Write icons-absent.txt with the confirmed names, one per line; with
    none, REMOVE a file left by an earlier run into the same (resumed)
    output dir, so the folder never claims an icon is absent that is not."""
    path = Path(outdir) / ICONS_ABSENT_FILE
    if confirmed:
        path.write_text("".join(a + "\n" for a in confirmed))
    elif path.exists():
        path.unlink()


class _LogPort:
    """Transparent wrapper around a mido port that appends hex lines to a
    log file. Changes nothing on the wire; used only around the walk so a
    future truncation leaves its terminating reply's bytes on disk."""

    def __init__(self, port, logfile, tag):
        self._port = port
        self._logfile = logfile
        self._tag = tag

    def _log(self, direction, msg):
        # A message that is not SysEx (the pedal sends one now and then in
        # the middle of a file check) has no .data; log it as mido prints
        # it, so the patched receive_sysex() gets to skip it instead of the
        # walk dying here with the file session open.
        data = getattr(msg, "data", None)
        text = bytes(data).hex() if data is not None else "non-sysex " + str(msg)
        try:
            with open(self._logfile, "a") as f:
                f.write("%s %s %s\n" % (self._tag, direction, text))
        except OSError:
            pass  # logging must never break the walk

    def send(self, msg):
        self._log("TX", msg)
        return self._port.send(msg)

    def receive(self):
        msg = self._port.receive()
        self._log("RX", msg)
        return msg

    def __getattr__(self, name):
        return getattr(self._port, name)


def enumerate_files(pedal, outdir, files_dir):
    """The gated enumeration: hygiene close, wire-logged walk, effect-list
    download, completeness gate, one retry. Returns the verified name
    list, or exits loudly without ever claiming success."""
    wire_log = outdir / "walk-wire.log"
    for attempt in range(1, WALK_ATTEMPTS + 1):
        # Close any file session before and after the walk. Harmless when
        # nothing is open, and the zoom-zt2 GUI does the same around its
        # own walk.
        pedal.file_close()

        print(f"Enumerating pedal files (attempt {attempt}) ...", flush=True)
        with open(wire_log, "a") as f:
            f.write(f"# walk attempt {attempt}\n")
        real_in, real_out = pedal.inport, pedal.outport
        pedal.inport = _LogPort(real_in, wire_log, "walk")
        pedal.outport = _LogPort(real_out, wire_log, "walk")
        try:
            names = []
            name = pedal.file_wild(True)
            while name:
                names.append(name)
                name = pedal.file_wild(False)
        finally:
            pedal.inport, pedal.outport = real_in, real_out

        pedal.file_close()
        print(f"{len(names)} files in the walk.", flush=True)

        flst_dest = files_dir / "FLST_SEQ.ZT2"
        if flst_dest.exists() and flst_dest.stat().st_size > 0:
            flst_data = flst_dest.read_bytes()
        else:
            flst_data = zoomzt2.download_and_save_file(
                pedal, "FLST_SEQ.ZT2", str(flst_dest))
        if not flst_data:
            sys.exit("FAIL: could not download FLST_SEQ.ZT2, so the "
                     "enumeration cannot be verified. Refusing to write a "
                     "backup that may be incomplete.")

        ok, missing, n_entries = walk_is_complete(names, flst_data)
        if ok:
            absent = icons_absent(names, flst_data)
            if absent and attempt < WALK_ATTEMPTS:
                print(f"{len(absent)} icon(s) not in the walk: "
                      f"{', '.join(absent[:10])}. Retrying the walk once "
                      f"to rule out a short read ...", flush=True)
                time.sleep(0.5)
                continue
            # Ask the pedal for each absent icon by name (file_check, the
            # read-only call readback.py uses): one it HAS means the walk
            # was short, and that fails like any other short walk.
            pedal.file_close()
            confirmed, on_pedal = confirm_icons_absent(
                absent, lambda n: _file_present(pedal, n))
            if on_pedal:
                sys.exit("FAIL: the walk was short: the pedal has %s, which "
                         "the walk did not list. BACKUP INCOMPLETE. Do NOT "
                         "use this directory as a recovery baseline. The "
                         "walk's raw replies are in %s."
                         % (", ".join(on_pedal), wire_log))
            print(f"Enumeration verified against the effect list "
                  f"({n_entries} registered effects).", flush=True)
            if confirmed:
                print(f"WARNING: {len(confirmed)} registered effect(s) have "
                      f"no icon file on the pedal (checked by name): "
                      f"{', '.join(confirmed)}. The backup goes on without "
                      f"them; the names are in {ICONS_ABSENT_FILE}.",
                      flush=True)
            record_icons_absent(outdir, confirmed)
            return names
        shown = ", ".join(missing[:10])
        more = "" if len(missing) <= 10 else f" (+{len(missing) - 10} more)"
        print(f"Walk is INCOMPLETE: {len(missing)} registered file(s) "
              f"missing: {shown}{more}", flush=True)
        if attempt < WALK_ATTEMPTS:
            print("Retrying the walk once after a session close ...",
                  flush=True)
            time.sleep(0.5)

    sys.exit("FAIL: enumeration still incomplete after %d attempts. "
             "BACKUP INCOMPLETE. Do NOT use this directory as a recovery "
             "baseline. The walk's raw replies are in %s; the terminating "
             "reply's bytes are the diagnosis." % (WALK_ATTEMPTS, wire_log))


def selftest():
    """Prove the gate logic against a synthesized effect list. Pedal-free:
    nothing here opens a MIDI port."""
    entries = [("DELAY.ZD2", "1.00", 0x08000010),
               ("CHORUS.ZD2", "1.00", 0x06000020),
               ("B_DETUNE.ZD2", "1.00", 0x06000030),
               ("BPM_MDL.ZD2", "1.00", 0x07000FF0)]
    groups = {}
    for name, ver, eid in entries:
        groups.setdefault((eid >> 24) & 0xFF, []).append(
            dict(effect=name, version=ver, id=eid, installed=1))
    flst = zoomzt2.ZT2.build(
        [dict(name="FLST_SEQ"),
         [dict(group=g, groupname=g, effects=effs)
          for g, effs in sorted(groups.items())]])

    # What a complete walk returns for that list: both files per effect,
    # the list itself, and no BPM_MDL.ZD2 (built into the pedal, no file).
    full = ["FLST_SEQ.ZT2", "DELAY.ZD2", "DELAY.ZIC", "CHORUS.ZD2",
            "CHORUS.ZIC", "B_DETUNE.ZD2", "B_DETUNE.ZIC", "BPM_MDL.ZIC"]
    failures = []

    ok, missing, n = walk_is_complete(full, flst)
    good = ok and icons_absent(full, flst) == []
    print(f"complete walk ({len(full)} names, {n} entries), no icon absent: "
          f"{'PASS' if good else 'FAIL ' + str(missing)}")
    if not good:
        failures.append("a complete walk must pass with no icon absent")

    # Any icon may be absent: the gate passes and the icon is named.
    for icon in ("B_DETUNE.ZIC", "CHORUS.ZIC", "BPM_MDL.ZIC"):
        names = [n2 for n2 in full if n2 != icon]
        ok, missing, _ = walk_is_complete(names, flst)
        good = ok and icons_absent(names, flst) == [icon]
        print(f"absent {icon} passes the gate and is named: "
              f"{'PASS' if good else 'FAIL ' + str(missing)}")
        if not good:
            failures.append("an absent icon must pass and be named: " + icon)

    # Two absent icons are both named, sorted.
    names = [n2 for n2 in full if n2 not in ("DELAY.ZIC", "CHORUS.ZIC")]
    good = (walk_is_complete(names, flst)[0]
            and icons_absent(names, flst) == ["CHORUS.ZIC", "DELAY.ZIC"])
    print(f"two absent icons are both named: {'PASS' if good else 'FAIL'}")
    if not good:
        failures.append("every absent icon must be named")

    # Asked by name: an icon the pedal HAS means a short walk; one it does
    # not have is confirmed absent.
    confirmed, on_pedal = confirm_icons_absent(
        ["B_DETUNE.ZIC", "CHORUS.ZIC"], lambda n: n == "CHORUS.ZIC")
    good = confirmed == ["B_DETUNE.ZIC"] and on_pedal == ["CHORUS.ZIC"]
    print(f"an icon the pedal has is caught as a short walk: "
          f"{'PASS' if good else 'FAIL'}")
    if not good:
        failures.append("an icon present on the pedal must be caught")
    good = confirm_icons_absent([], lambda n: True) == ([], [])
    print(f"nothing absent asks nothing: {'PASS' if good else 'FAIL'}")
    if not good:
        failures.append("an empty list must ask the pedal nothing")

    # icons-absent.txt: written with the names, removed by a later run
    # into the same folder that finds none absent.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        rec = Path(tmp) / ICONS_ABSENT_FILE
        record_icons_absent(tmp, ["B_DETUNE.ZIC"])
        good = rec.read_text() == "B_DETUNE.ZIC\n"
        record_icons_absent(tmp, [])
        good = good and not rec.exists()
        record_icons_absent(tmp, [])
        good = good and not rec.exists()
    print(f"icons-absent.txt written, then removed by a clean rerun: "
          f"{'PASS' if good else 'FAIL'}")
    if not good:
        failures.append("a stale icons-absent.txt must be removed")

    # An icon's absence never excuses its effect file.
    for zd2 in ("B_DETUNE.ZD2", "DELAY.ZD2"):
        ok, missing, _ = walk_is_complete(
            [n2 for n2 in full if n2 not in (zd2, zd2[:-4] + ".ZIC")], flst)
        good = (not ok) and (zd2 in missing)
        print(f"missing {zd2} fails the gate: {'PASS' if good else 'FAIL'}")
        if not good:
            failures.append("a missing .ZD2 must fail the gate: " + zd2)

    names = full

    # A list entry whose id's top byte differs from its section (the id's
    # top byte of DELAY.ZD2 changed from 8 to 4, in the raw bytes). With
    # the zoom-zt2 group patch the list validates and the walk is complete;
    # without it the list is refused and the message names the patch.
    import flst_check
    at = flst.index(b"DELAY.ZD2\x00") + 22
    odd = flst[:at] + b"\x04" + flst[at + 1:]
    ok, missing, _ = walk_is_complete(full, odd)
    if flst_check.grammar_has_group_patch():
        good = ok and not missing
        what = "passes the gate (group patch applied)"
    else:
        good = (not ok) and "zoom-zt2-group.patch" in " ".join(missing)
        what = "is refused and the patch is named (group patch not applied)"
    print(f"an id whose top byte differs from its section {what}: "
          f"{'PASS' if good else 'FAIL ' + str(missing)}")
    if not good:
        failures.append("a list with an id whose top byte differs from its "
                        "section must validate with the group patch and be "
                        "refused without it")

    ok, missing, _ = walk_is_complete(
        [n2 for n2 in names if n2 != "FLST_SEQ.ZT2"], flst)
    good = (not ok) and ("FLST_SEQ.ZT2" in missing)
    print(f"missing effect list in walk detected: {'PASS' if good else 'FAIL'}")
    if not good:
        failures.append("a walk without FLST_SEQ.ZT2 must fail the gate")

    # The truncation that motivated the gate: a walk that returns only a
    # head fragment must fail loudly, never look complete.
    ok, missing, _ = walk_is_complete(["FLST_SEQ.ZT2"], flst)
    good = (not ok) and set(missing) >= {"DELAY.ZD2", "CHORUS.ZD2",
                                         "B_DETUNE.ZD2"}
    print(f"a truncated walk fails loudly: "
          f"{'PASS' if good else 'FAIL'} ({len(missing)} missing)")
    if not good:
        failures.append("a truncated walk must fail the gate")

    # The walk's wire log must pass a message that is not SysEx through to
    # the caller (the patched receive_sysex() skips it) instead of crashing
    # on its missing .data.
    import os
    import tempfile
    import mido

    class _OnePort:
        def __init__(self, msgs):
            self.msgs = list(msgs)

        def receive(self):
            return self.msgs.pop(0)

    junk = mido.Message("program_change", program=1)
    reply = mido.Message("sysex", data=[0x52, 0x00, 0x6E, 0x60, 0x27])
    with tempfile.TemporaryDirectory() as d:
        logfile = os.path.join(d, "wire.log")
        port = _LogPort(_OnePort([junk, reply]), logfile, "walk")
        try:
            got = [port.receive(), port.receive()]
            with open(logfile) as f:
                logged = f.read().splitlines()
            good = (got == [junk, reply] and len(logged) == 2
                    and "non-sysex" in logged[0]
                    and logged[1].endswith("52006e6027"))
        except Exception as e:
            good, logged = False, [repr(e)]
    print(f"the wire log passes a non-SysEx message through: "
          f"{'PASS' if good else 'FAIL ' + str(logged)}")
    if not good:
        failures.append("the wire log must not crash on a non-SysEx message")

    # The arguments: an output dir, optionally --expect-model with a known
    # model and --port with it; a flag is never taken as the output dir.
    P = "ZOOM MS Plus Series A"
    cases = [
        (["out"], (Path("out"), None, None, None)),
        (["out", "--expect-model", "MS-70CDR+"],
         (Path("out"), "MS-70CDR+", None, None)),
        (["--expect-model", "ms-50g+", "out"],
         (Path("out"), "ms-50g+", None, None)),
        (["out", "--port", P, "--expect-model", "MS-70CDR+"],
         (Path("out"), "MS-70CDR+", P, None)),
        ([], (None, None, None, USAGE_ERROR)),
        (["--help"], (None, None, None, USAGE_ERROR)),
        (["a", "b"], (None, None, None, USAGE_ERROR)),
        (["out", "--other", "x"], (None, None, None, USAGE_ERROR)),
    ]
    for argv, want in cases:
        got = parse_args(argv)
        good = got == want
        print(f"arguments {argv}: {'PASS' if good else 'FAIL ' + repr(got)}")
        if not good:
            failures.append("arguments %r" % (argv,))
    for argv in (["out", "--expect-model"], ["out", "--expect-model", "MS-1"],
                 ["out", "--port", P],
                 ["out", "--port", "--expect-model", "MS-70CDR+"],
                 ["out", "--port", P, "--port", P,
                  "--expect-model", "MS-70CDR+"]):
        got = parse_args(argv)
        good = got[0] is None and got[3] not in (None, USAGE_ERROR)
        print(f"arguments {argv} refused: "
              f"{'PASS' if good else 'FAIL ' + repr(got)}")
        if not good:
            failures.append("arguments %r must be refused" % (argv,))

    # The which-pedal refusal: two MS Plus ports refuse before any port
    # opens; one passes. The port list is faked, no pedal is touched.
    real_names = pedal_common.mido.get_input_names
    try:
        pedal_common.mido.get_input_names = lambda: [
            "ZOOM MS Plus Series MIDI 1", "ZOOM MS Plus Series MIDI 2"]
        try:
            pedal_common.assert_single_pedal_port()
            good, why = False, "no refusal"
        except SystemExit as e:
            good, why = "2 MS Plus pedals" in str(e.code), str(e.code)[:60]
        print(f"two pedals connected refused: "
              f"{'PASS' if good else 'FAIL ' + why}")
        if not good:
            failures.append("two connected pedals must be refused")
        pedal_common.mido.get_input_names = lambda: [
            "ZOOM MS Plus Series MIDI 1", "Some Keyboard"]
        try:
            pedal_common.assert_single_pedal_port()
            good = True
        except SystemExit as e:
            good = False
        print(f"one pedal connected passes: {'PASS' if good else 'FAIL'}")
        if not good:
            failures.append("one connected pedal must pass")
    finally:
        pedal_common.mido.get_input_names = real_names

    # The --port pin itself (pedal_common), on fake port lists and a fake
    # pedal: every refusal and the pass, nothing opened.
    good = pedal_common.pin_selftest()
    print(f"the --port pin: {'PASS' if good else 'FAIL'}")
    if not good:
        failures.append("the --port pin")

    if failures:
        print("selftest: FAIL - " + "; ".join(failures))
        return 1
    print("selftest: PASS")
    return 0


def _take_value(args, flag):
    """(args without `flag VALUE`, VALUE, error). A flag given twice, or with
    no value or a dash-prefixed one, is an error."""
    if args.count(flag) > 1:
        return args, None, "%s given twice" % flag
    if flag not in args:
        return args, None, None
    i = args.index(flag)
    if i + 1 >= len(args) or args[i + 1].startswith("-") or not args[i + 1]:
        return args, None, "%s needs a value" % flag
    return args[:i] + args[i + 2:], args[i + 1], None


def parse_args(argv):
    """argv (without the program name) -> (outdir, expect_model, port,
    error). `error` is None, USAGE_ERROR, or a refusal to print. A
    dash-prefixed argument is never taken as the output dir, and `--port`
    without `--expect-model` is refused."""
    args = list(argv)
    args, expect_model, error = _take_value(args, "--expect-model")
    if error is None:
        args, port, error = _take_value(args, "--port")
    if error is not None:
        return None, None, None, error
    if expect_model is not None:
        known = pedal_common.known_model_names()
        if expect_model.upper() not in {m.upper() for m in known}:
            return None, None, None, (
                "--expect-model %r is not a known model. Known: %s"
                % (expect_model, ", ".join(known)))
    if port is not None and expect_model is None:
        return None, None, None, "--port needs --expect-model too"
    if len(args) != 1 or args[0].startswith("-"):
        return None, None, None, USAGE_ERROR
    return Path(args[0]), expect_model, port, None


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        return selftest()
    outdir, expect_model, port, error = parse_args(sys.argv[1:])
    if error == USAGE_ERROR:
        print(__doc__)
        return 2
    if error is not None:
        print("REFUSED: " + error)
        return 2

    # Before any port opens. Without --port the connect takes the FIRST
    # port with a Zoom name, so with two MS Plus pedals it could back up the
    # wrong one: refused. With --port the pin decides which port, or
    # refuses. Every which-pedal refusal exits 2, like the installer's.
    try:
        if port is None:
            pedal_common.assert_single_pedal_port()
        else:
            try:
                pedal_common.resolve_pedal_ports(port, expect_model)
            except pedal_common.PortPinError as e:
                sys.exit("REFUSED: %s\n  Nothing was opened." % e)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2

    files_dir = outdir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    pedal = zoomzt2.zoomzt2()
    try:
        # the only lines that open a port: connect_pedal opens the one MS
        # Plus port (no --port) or exactly the pinned one
        pedal_common.connect_pedal(pedal, port, expect_model)
        if expect_model is not None:
            # the first message sent: the identity request, on that port
            info = pedal_common.assert_pedal_identity(
                pedal, expect_model=expect_model, port=port)
            print(f"pedal: {info['name']} (fw {info['version']})",
                  flush=True)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2
    pedal.pcmode_on()

    usage = pedal.disk_usage()
    print(f"Disk usage: {usage:.1f}%", flush=True)
    (outdir / "disk-usage.txt").write_text(f"disk_usage_percent: {usage:.1f}\n")

    names = enumerate_files(pedal, outdir, files_dir)

    for i, name in enumerate(names, 1):
        dest = files_dir / name
        if dest.exists() and dest.stat().st_size > 0:
            print(f"  [{i}/{len(names)}] {name}: already downloaded, skipping",
                  flush=True)
            continue
        print(f"  [{i}/{len(names)}] {name}: downloading ...", flush=True)
        zoomzt2.download_and_save_file(pedal, name, str(dest))

    (count, psize, bsize) = pedal.patch_check()
    print(f"Patch memories: count={count} patch_size={psize} bank_size={bsize}",
          flush=True)
    for loc in range(1, count + 1):
        out = outdir / f"PATCH_{loc:03d}.ZPTC"
        if out.exists() and out.stat().st_size > 0:
            print(f"  slot {loc:3d}: already downloaded, skipping", flush=True)
            continue
        data = pedal.patch_download(loc)
        if not data:
            print(f"  slot {loc:3d}: EMPTY/no data", flush=True)
            continue
        out.write_bytes(data)
        print(f"  slot {loc:3d}: {len(data)} bytes -> {out.name}", flush=True)

    pedal.disconnect()
    print("Backup complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
