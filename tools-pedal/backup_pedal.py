#!/usr/bin/env python3
"""Full MS Plus backup: download every file and patch memory off the pedal.

Downloads, into <output-dir>:
  - every file on the pedal (effects .ZD2/.ZIC/.ZIR, FLST_SEQ.ZT2, ...)
    into <output-dir>/files/
  - every patch memory slot as PATCH_NNN.ZPTC
  - disk usage figure into disk-usage.txt
  - the raw wire log of the enumeration walk into walk-wire.log

Read-only towards the pedal apart from the pcmode enter/leave handshake.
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

Usage:
  .venv/bin/python3 tools-pedal/backup_pedal.py <output-dir>
  .venv/bin/python3 tools-pedal/backup_pedal.py --selftest   # gate logic only,
                                                             # never touches a pedal

Pedal-touching: read-only apart from the pcmode enter/leave handshake.
"""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "zoom-zt2"))
sys.path.insert(0, str(ROOT / "tools"))

import zoomzt2  # noqa: E402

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

    if failures:
        print("selftest: FAIL - " + "; ".join(failures))
        return 1
    print("selftest: PASS")
    return 0


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        return selftest()
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    outdir = Path(sys.argv[1])
    files_dir = outdir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    pedal = zoomzt2.zoomzt2()
    if not pedal.connect():
        sys.exit("FAIL: pedal not found on USB-MIDI.")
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
