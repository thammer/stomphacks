#!/usr/bin/env python3
"""install_selftest.py - prove the transfer engine's FAILURE paths, off-pedal.

Runs the real engine (`file_session.py`) against the fake pedal
(`mock_pedal.py`) through the happy paths AND every failure mode that can be
injected: a pedal that goes dead mid-transfer, one that keeps working but
stops replying, lost single replies, error statuses, corrupted data - at
every phase, including the critical effect-list rewrite.

THE RULE THIS FILE ENFORCES (SAFETY.md "An invalid ZD2 file can brick your
pedal too"): no change to the transfer tools may reach a real pedal until
this selftest passes. A pedal was lost on 2026-07-17 when the failure
behaviour of the install path had only ever been "tested" by failing on real
hardware. Run it after ANY edit to file_session.py, mock_pedal.py or
pedal_diy.py:

    .venv/bin/python3 tools-pedal/install_selftest.py     (Windows:
    .venv/Scripts/python.exe tools-pedal/install_selftest.py)

It never opens a MIDI port and is safe to run anywhere. Exit 0 = PASS.

What "pass" means, per scenario, is spelled out in each function, but the
contract under test is always the same three-way outcome:
  - success        => everything verified, effect list correct, session closed;
  - TransferAborted => the failure was unwound: session closed, partial files
                      removed, effect list VERIFIED at the expected baseline;
  - PedalUnresolved => the engine could not verify safety, and then it MUST
                      have (a) still sent the close sequence, and (b) printed
                      the TRANSFER UNRESOLVED banner. Never a hang, never a
                      silent exit, never a false "success".
"""

import io
import os
import sys
import glob
import random
import tempfile
import zlib
import contextlib

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_ROOT, "tools"))
sys.path.insert(0, os.path.join(_ROOT, "zoom-zt2"))

import file_session as fs
import flst_check
import mock_pedal
import zoomzt2

GAIN_ID = 0x07000F0A
ZD2_BYTES = bytes(range(256)) * 32 + b"tail-of-the-effect"   # 8210 B, 17 blocks
ZIC_BYTES = b"\x89ICONDATA" + bytes(reversed(range(256))) * 3


def make_flst(entries):
    """Build a valid effect list from scratch with the zoomzt2 grammar."""
    groups = {}
    for name, ver, eid in entries:
        groups.setdefault((eid >> 24) & 0xFF, []).append(
            dict(effect=name, version=ver, id=eid, installed=1))
    cfg = [dict(name="FLST_SEQ"),
           [dict(group=g, groupname=g, effects=effs)
            for g, effs in sorted(groups.items())]]
    return zoomzt2.ZT2.build(cfg)


# Includes a group-7 (SFX) entry so that installing GAIN (id 0x07000f0a,
# group 7) lands in an EXISTING group and uninstalling returns the list to
# byte-identical - which is how it behaves on a real pedal, where all six
# groups always exist. A baseline lacking group 7 would leave an (harmless,
# still-valid) empty group behind after uninstall.
FLST_OLD = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                      ("CHORUS.ZD2", "1.00", 0x06000020),
                      ("STOCKSFX.ZD2", "1.00", 0x07000001)])
FLST_NEW = zoomzt2.zoomzt2().add_effect(FLST_OLD, "GAIN.ZD2", "1.00", GAIN_ID)

# The native-size twins. A pedal this tooling has never written holds a
# LARGER, zero-tailed effect list (a factory-fresh MS-70CDR+ ships 12324
# bytes; the grammar builds 8502). The engine must accept that list and
# every write must preserve its native length - never truncate it to 8502.
FACTORY_SIZE = 12324
FLST_OLD_NATIVE = flst_check.pad_to_native(FLST_OLD, FACTORY_SIZE)
FLST_NEW_NATIVE = flst_check.pad_to_native(FLST_NEW, FACTORY_SIZE)

FAILED = []
SKIPPED = []


def check(label, cond, detail=""):
    tag = "OK  " if cond else "FAIL"
    print("  %s %s%s" % (tag, label, (" - " + detail) if detail else ""))
    if not cond:
        FAILED.append(label)


def isolate_pedal_diy_log():
    """Point pedal_diy's operation log at a throwaway file for this run.

    This suite drives the REAL pedal_diy functions, and every install /
    uninstall / writetest appends a line to tools-pedal/pedal_diy.log.
    That file is the record of what was done to a REAL pedal - the
    2026-07-18 incident timeline is read out of it - so a mock run must
    never write into it: a line reading "install ... DONE" from a desk
    session is indistinguishable from a real pedal operation, in the one
    file that is supposed to say what actually touched hardware.

    Returns (real_path, fingerprint) so main() can PROVE the real log was
    left alone."""
    import pedal_diy
    real = pedal_diy.LOGFILE
    fp = ((os.path.getsize(real), os.path.getmtime(real))
          if os.path.exists(real) else None)
    pedal_diy.LOGFILE = os.path.join(
        tempfile.mkdtemp(prefix="selftest-log"), "pedal_diy.log")
    return real, fp


def log_fingerprint(path):
    return ((os.path.getsize(path), os.path.getmtime(path))
            if os.path.exists(path) else None)


def skip(label):
    """Record a scenario that cannot run on this checkout. A skip is not a
    failure, but the verdict line reports the count so a pass that did not
    run everything can never read as a full pass."""
    print("  SKIP %s" % label)
    SKIPPED.append(label)


class Run:
    """One engine run against one fresh mock, with captured log+stdout."""

    def __init__(self, fault=None, files=None, disk_available=None):
        base = {fs.FLST_NAME: FLST_OLD, "STOCK1.ZD2": b"\x01" * 100}
        if files:
            base.update(files)
        self.mock = mock_pedal.MockPedal(files=base)
        if disk_available is not None:
            self.mock.disk_available = disk_available
        self.mock.fault = fault
        self.lines = []
        self.sess = fs.FileSession(self.mock, log=self.lines.append)

    def __call__(self, op, *args, **kwargs):
        """Run op; return 'success' | 'aborted' | 'unresolved'."""
        self.result = None
        self.refused = False
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.result = op(self.sess, *args, log=self.lines.append,
                                 **kwargs)
            self.outcome = "success"
        except fs.TransferAborted as e:
            self.outcome = "aborted"
            self.message = str(e)
            self.refused = isinstance(e, fs.RefusedBeforeWrite)
        except fs.PedalUnresolved as e:
            self.outcome = "unresolved"
            self.message = str(e)
        self.stdout = out.getvalue()
        return self.outcome

    def banner_shown(self):
        return "TRANSFER UNRESOLVED" in self.stdout

    def close_was_sent(self):
        """Did the engine send the file-close sequence (60 21 ... 60 09),
        even to a dead pedal?"""
        subs = [p[4] for p in self.mock.rx_log
                if len(p) > 4 and p[3] == 0x60]
        return fs.SUB_CLOSE in subs and fs.SUB_SESSION_END in subs

    def abort_close_sent_after_wedge(self):
        """The stronger check: AFTER the pedal wedged, did the engine still
        transmit BOTH close bytes (60 21 and 60 09)? A close from an earlier
        successful phase must not satisfy this."""
        subs = [p[4] for p in self.mock.rx_after_fault
                if len(p) > 4 and p[3] == 0x60]
        return fs.SUB_CLOSE in subs and fs.SUB_SESSION_END in subs

    def flst_is(self, expect):
        return self.mock.files.get(fs.FLST_NAME) == expect

    def boot_safe(self):
        """Would a reboot of the mock 'pedal' meet a sane filesystem?"""
        if self.mock.wedged():
            return False
        flst = self.mock.files.get(fs.FLST_NAME)
        if flst is None:
            return False
        return flst_check.validate_flst(flst)[0]


INSTALL_FILES = [("GAIN.ZIC", ZIC_BYTES), ("GAIN.ZD2", ZD2_BYTES)]


def s1_codecs():
    print("S1: codec equivalence with zoomzt2 (pack/unpack/CRC)")
    z = zoomzt2.zoomzt2()
    rng = random.Random(20260717)
    blobs = [b"", b"\x00", b"\xff" * 7, bytes(range(8)),
             rng.randbytes(511), rng.randbytes(512), rng.randbytes(513)]
    blobs += [rng.randbytes(rng.randint(1, 2000)) for _ in range(40)]
    ok_pack = all(bytes(fs.pack7(b)) == bytes(z.pack(b)) for b in blobs)
    ok_unpack = all(bytes(fs.unpack7(fs.pack7(b))) == b for b in blobs)
    ok_cross = all(bytes(z.unpack(fs.pack7(b))) == b for b in blobs)
    check("pack7 byte-equals zoomzt2.pack on %d blobs" % len(blobs), ok_pack)
    check("unpack7(pack7(x)) == x", ok_unpack)
    check("zoomzt2.unpack(pack7(x)) == x", ok_cross)
    import binascii
    b = rng.randbytes(512)
    check("CRC tail round-trip",
          (fs.tail_to_int(fs.crc32_tail(b)) ^ 0xFFFFFFFF)
          == binascii.crc32(b))
    check("test FLSTs are valid (old)", flst_check.validate_flst(FLST_OLD)[0])
    check("test FLSTs are valid (new)", flst_check.validate_flst(FLST_NEW)[0])


def s2_happy_install():
    print("S2: happy-path install")
    r = Run()
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is success", outcome == "success")
    check("no effect-list retries were needed",
          r.result == {"flst_retries": 0})
    check("ZD2 stored byte-exact", r.mock.files.get("GAIN.ZD2") == ZD2_BYTES)
    check("ZIC stored byte-exact", r.mock.files.get("GAIN.ZIC") == ZIC_BYTES)
    check("effect list is the new one", r.flst_is(FLST_NEW))
    check("a reboot would be safe", r.boot_safe())


def s3_already_present():
    print("S3: refusal when the file is already on the pedal "
          "(no silent-skip installs, no half-written pairs)")
    r = Run(files={"GAIN.ZD2": b"OLD CODE"})
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is a clean abort", outcome == "aborted")
    check("... reported as a refusal before any write", r.refused)
    check("old binary untouched", r.mock.files.get("GAIN.ZD2") == b"OLD CODE")
    check("icon was NOT uploaded first", "GAIN.ZIC" not in r.mock.files)
    check("effect list untouched", r.flst_is(FLST_OLD))
    check("a reboot would be safe", r.boot_safe())


def s4_single_lost_reply():
    print("S4: ONE lost reply mid-upload (recovered by the status poll)")
    r = Run(fault=mock_pedal.Fault("drop", sub=fs.SUB_WRITE_BLOCK,
                                   name="GAIN.ZD2", block=3))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is success", outcome == "success")
    check("ZD2 stored byte-exact", r.mock.files.get("GAIN.ZD2") == ZD2_BYTES)
    check("effect list is the new one", r.flst_is(FLST_NEW))
    check("a reboot would be safe", r.boot_safe())


def s5_dead_mid_upload():
    print("S5: pedal goes DEAD mid-ZD2-upload (the 2026-07-17 wedge)")
    r = Run(fault=mock_pedal.Fault("dead", sub=fs.SUB_WRITE_BLOCK,
                                   name="GAIN.ZD2", block=5))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is unresolved (engine cannot verify a dead pedal)",
          outcome == "unresolved")
    check("the abort sent BOTH close bytes AFTER the wedge",
          r.abort_close_sent_after_wedge())
    check("TRANSFER UNRESOLVED banner printed", r.banner_shown())
    check("effect list bytes were never touched", r.flst_is(FLST_OLD))
    check("the run terminated (no hang) - implicit", True)


def s6_mute_mid_upload():
    print("S6: pedal keeps working but stops REPLYING mid-upload")
    r = Run(fault=mock_pedal.Fault("mute", sub=fs.SUB_WRITE_BLOCK,
                                   name="GAIN.ZD2", block=5))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is unresolved (no ack = cannot verify)",
          outcome == "unresolved")
    check("TRANSFER UNRESOLVED banner printed", r.banner_shown())
    check("but the close it sent DID land (file no longer open)",
          not r.mock.wedged())
    check("effect list bytes were never touched", r.flst_is(FLST_OLD))


def s7_dead_in_flst_window():
    print("S7: pedal goes DEAD inside the effect-list rewrite window "
          "(the residual worst case)")
    r = Run(fault=mock_pedal.Fault("dead", sub=fs.SUB_WRITE_BLOCK,
                                   name=fs.FLST_NAME, block=2))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is unresolved", outcome == "unresolved")
    check("TRANSFER UNRESOLVED banner printed", r.banner_shown())
    check("the abort sent BOTH close bytes AFTER the wedge",
          r.abort_close_sent_after_wedge())
    check("mock records the danger honestly (truncated effect list)",
          not r.boot_safe())


def s8_flst_retry_recovers():
    print("S8: transient bad write of the effect list; the READBACK gate "
          "(not a status code) catches it and the retry recovers")
    r = Run(fault=mock_pedal.Fault("corrupt_stored", name=fs.FLST_NAME,
                                   times=1))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is success", outcome == "success")
    check("exactly one retry was used", r.result == {"flst_retries": 1})
    check("effect list is the new one, verified", r.flst_is(FLST_NEW))
    check("a reboot would be safe", r.boot_safe())


def s9_storage_corruption():
    print("S9: silent storage corruption caught by the readback-verify")
    r = Run(fault=mock_pedal.Fault("corrupt_stored", name="GAIN.ZD2"))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is a clean abort", outcome == "aborted")
    check("... a failure after a write, not a refusal", not r.refused)
    check("the corrupt file was removed", "GAIN.ZD2" not in r.mock.files)
    check("the already-verified icon was cleaned up too",
          "GAIN.ZIC" not in r.mock.files)
    check("effect list untouched", r.flst_is(FLST_OLD))
    check("a reboot would be safe", r.boot_safe())


def s10_download_crc_error():
    print("S10: CRC error in the readback (download must FAIL, not "
          "silently drop the block as zoomzt2 does)")
    r = Run(fault=mock_pedal.Fault("corrupt_read", name="GAIN.ZIC"))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is a clean abort", outcome == "aborted")
    check("partial install cleaned up", "GAIN.ZIC" not in r.mock.files)
    check("effect list untouched", r.flst_is(FLST_OLD))
    check("a reboot would be safe", r.boot_safe())


def wrote_anything(r):
    """Did the engine send any write-block (`60 23`) to the mock?"""
    return any(len(p) > 4 and p[3] == 0x60 and p[4] == fs.SUB_WRITE_BLOCK
               for p in r.mock.rx_log)


def s11_disk_full():
    print("S11: not enough free space - refused BEFORE the first write")
    r = Run(disk_available=1000)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is a clean abort", outcome == "aborted")
    check("... reported as a refusal before any write", r.refused)
    check("NOTHING was written (no write block ever sent)",
          not wrote_anything(r))
    check("uploaded files were cleaned up again",
          "GAIN.ZD2" not in r.mock.files and "GAIN.ZIC" not in r.mock.files)
    check("effect list untouched", r.flst_is(FLST_OLD))
    check("a reboot would be safe", r.boot_safe())


def s12_happy_uninstall():
    print("S12: happy-path uninstall (list rewritten FIRST, then files)")
    r = Run(files={"GAIN.ZD2": ZD2_BYTES, "GAIN.ZIC": ZIC_BYTES,
                   fs.FLST_NAME: FLST_NEW})
    outcome = r(fs.uninstall_effect, ["GAIN.ZD2", "GAIN.ZIC"],
                FLST_NEW, FLST_OLD)
    check("outcome is success", outcome == "success")
    check("files removed", "GAIN.ZD2" not in r.mock.files
          and "GAIN.ZIC" not in r.mock.files)
    check("effect list is the old one again", r.flst_is(FLST_OLD))
    check("a reboot would be safe", r.boot_safe())


def s13_uninstall_delete_fails():
    print("S13: pedal dies during the file deletes of an uninstall "
          "(AFTER the list rewrite committed)")
    r = Run(files={"GAIN.ZD2": ZD2_BYTES, "GAIN.ZIC": ZIC_BYTES,
                   fs.FLST_NAME: FLST_NEW},
            fault=mock_pedal.Fault("dead", sub=fs.SUB_DELETE,
                                   name="GAIN.ZD2"))
    outcome = r(fs.uninstall_effect, ["GAIN.ZD2", "GAIN.ZIC"],
                FLST_NEW, FLST_OLD)
    check("outcome is unresolved", outcome == "unresolved")
    check("TRANSFER UNRESOLVED banner printed", r.banner_shown())
    check("the effect list was ALREADY consistent (old list committed)",
          r.flst_is(FLST_OLD))
    check("orphan file remains (benign) - documented behaviour",
          "GAIN.ZD2" in r.mock.files)


def s14_flst_window_never_entered_lightly():
    print("S14: the effect-list window is guarded - a concurrent rewrite "
          "is detected before the window opens")
    other = zoomzt2.zoomzt2().add_effect(FLST_OLD, "OTHER.ZD2", "1.00",
                                         0x07000F20)
    r = Run(files={fs.FLST_NAME: other})   # pedal list != the computed input
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is a clean abort", outcome == "aborted")
    check("pedal's (different) effect list untouched", r.flst_is(other))
    check("uploaded files cleaned up", "GAIN.ZD2" not in r.mock.files)
    check("a reboot would be safe", r.boot_safe())


def s15_no_change_no_window():
    print("S15: identical effect list -> the window is never entered")
    r = Run()
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_OLD)
    check("outcome is success", outcome == "success")
    writes_to_flst = [p for p in r.mock.rx_log
                      if len(p) > 5 and p[3] == 0x60
                      and p[4] in (fs.SUB_DELETE, fs.SUB_OPEN)
                      and b"FLST_SEQ" in bytes(p)]
    check("not a single write/delete ever addressed the effect list",
          not writes_to_flst)


def s16_pedal_diy_wrapper_end_to_end():
    print("S16: pedal_diy._execute install+uninstall end to end, driving the "
          "REAL wrapper (offline FLST validation + dispatch) against the mock, "
          "with the REAL XXGAIN.ZD2/ZIC build artifacts")
    import pedal_diy
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    zic_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZIC")
    if not (os.path.exists(zd2_path) and os.path.exists(zic_path)):
        skip("no XXGAIN build artifacts on this checkout - build the gain "
             "effect first to run this scenario")
        return
    with open(zd2_path, "rb") as f:
        gain_zd2 = f.read()
    with open(zic_path, "rb") as f:
        gain_zic = f.read()
    eid, gname = pedal_diy.read_zd2(zd2_path)

    # a pedal whose effect list does NOT yet contain XXGAIN
    flst_before = FLST_OLD
    grammar = zoomzt2.zoomzt2()   # never connects; grammar helpers only
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_before})
    sess = fs.FileSession(mock)
    sess.pcmode_on()

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._execute(grammar, sess, "install", zd2_path, eid, gname)
    check("install returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("XXGAIN.ZD2 byte-exact on the mock",
          mock.files.get("XXGAIN.ZD2") == gain_zd2)
    check("XXGAIN.ZIC byte-exact on the mock",
          mock.files.get("XXGAIN.ZIC") == gain_zic)
    flst_installed = mock.files.get(fs.FLST_NAME)
    ok, _, _ = flst_check.validate_flst(flst_installed)
    check("effect list valid after install", ok)
    added, _ = flst_check.diff_entries(flst_before, flst_installed)
    check("exactly the XXGAIN entry was added",
          len(added) == 1 and added[0][1] == "XXGAIN.ZD2")

    # now uninstall it back off the same mock
    sess.pcmode_on()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._execute(grammar, sess, "uninstall", zd2_path, eid, gname)
    check("uninstall returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("XXGAIN.ZD2 removed from the mock", "XXGAIN.ZD2" not in mock.files)
    check("XXGAIN.ZIC removed from the mock", "XXGAIN.ZIC" not in mock.files)
    check("effect list is byte-identical to the pre-install baseline",
          mock.files.get(fs.FLST_NAME) == flst_before)


def s17_nonzero_write_status_tolerated():
    print("S17: a nonzero WRITE status is TOLERATED, not aborted (matches "
          "zoomzt2, which discards it) - the readback is the gate. A benign "
          "nonzero status must NOT trigger a false abort / false brick-scare.")
    r = Run(fault=mock_pedal.Fault("error_status", name="GAIN.ZD2", times=99))
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("outcome is success despite nonzero status on every ZD2 block",
          outcome == "success")
    check("ZD2 stored byte-exact (the status was benign)",
          r.mock.files.get("GAIN.ZD2") == ZD2_BYTES)
    check("effect list is the new one", r.flst_is(FLST_NEW))
    check("a reboot would be safe", r.boot_safe())


def s18_native_size_flst():
    print("S18: factory-native 12324-byte effect list - validated as native "
          "size, refused on real tail data, and install->uninstall "
          "round-trips AT native size through the engine (no truncation)")
    ok, _, entries = flst_check.validate_flst(FLST_OLD_NATIVE)
    check("native-size list validates", ok)
    check("same entries as its 8502-byte canonical form",
          entries == flst_check.parse_entries(FLST_OLD))
    bad = bytearray(FLST_OLD_NATIVE)
    bad[10000] = 0x01
    check("a NONZERO byte past 8502 is refused (real data would be lost)",
          not flst_check.validate_flst(bytes(bad))[0])
    check("a shorter-than-8502 list is still refused",
          not flst_check.validate_flst(FLST_OLD[:8000])[0])
    try:
        flst_check.pad_to_native(FLST_NEW, 8000)
        check("pad_to_native refuses to truncate", False)
    except ValueError:
        check("pad_to_native refuses to truncate", True)

    r = Run(files={fs.FLST_NAME: FLST_OLD_NATIVE})
    outcome = r(fs.install_effect, INSTALL_FILES,
                FLST_OLD_NATIVE, FLST_NEW_NATIVE)
    check("install at native size succeeds", outcome == "success")
    check("effect list stays %d bytes with the new entry" % FACTORY_SIZE,
          r.flst_is(FLST_NEW_NATIVE))
    check("a reboot would be safe", r.boot_safe())
    outcome = r(fs.uninstall_effect, ["GAIN.ZD2", "GAIN.ZIC"],
                FLST_NEW_NATIVE, FLST_OLD_NATIVE)
    check("uninstall at native size succeeds", outcome == "success")
    check("effect list byte-identical to the native baseline (still %d B)"
          % FACTORY_SIZE, r.flst_is(FLST_OLD_NATIVE))
    check("a reboot would be safe", r.boot_safe())


def s19_pedal_diy_native_size():
    print("S19: pedal_diy._execute against a factory-native 12324-byte "
          "effect list - the REAL wrapper (download, offline compute, "
          "pad_to_native) preserves the native size end to end")
    import pedal_diy
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    zic_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZIC")
    if not (os.path.exists(zd2_path) and os.path.exists(zic_path)):
        skip("no XXGAIN build artifacts on this checkout - build the gain "
             "effect first to run this scenario")
        return
    eid, gname = pedal_diy.read_zd2(zd2_path)

    flst_native = flst_check.pad_to_native(FLST_OLD, FACTORY_SIZE)
    grammar = zoomzt2.zoomzt2()   # never connects; grammar helpers only
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_native})
    sess = fs.FileSession(mock)
    sess.pcmode_on()

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._execute(grammar, sess, "install", zd2_path, eid, gname)
    check("install returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    flst_installed = mock.files.get(fs.FLST_NAME)
    check("effect list KEPT its native %d bytes" % FACTORY_SIZE,
          len(flst_installed or b"") == FACTORY_SIZE)
    check("effect list valid after install",
          flst_check.validate_flst(flst_installed)[0])
    added, removed = flst_check.diff_entries(flst_native, flst_installed)
    check("exactly the XXGAIN entry was added",
          len(added) == 1 and not removed and added[0][1] == "XXGAIN.ZD2")

    sess.pcmode_on()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._execute(grammar, sess, "uninstall", zd2_path, eid,
                                gname)
    check("uninstall returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("effect list byte-identical to the native baseline",
          mock.files.get(fs.FLST_NAME) == flst_native)


def _flst_writes(mock):
    """Every transmitted message that could MUTATE the effect list: a
    delete/replace of its name, or an open-FOR-WRITE of its name (the
    read-only open, mode 0x02, is legitimate and excluded)."""
    return [p for p in mock.rx_log
            if len(p) > 5 and p[3] == 0x60
            and (p[4] == fs.SUB_DELETE
                 or (p[4] == fs.SUB_OPEN and p[5] == 0x01))
            and b"FLST_SEQ" in bytes(p)]


def s20_writetest_happy():
    print("S20: effect-list-free write test (writetest_effect) - upload, "
          "readback-verify, delete, verify absent; the effect list is "
          "NEVER addressed by a mutating message")
    r = Run()
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD)
    check("outcome is success", outcome == "success")
    check("file is GONE at the end", "GAIN.ZD2" not in r.mock.files)
    check("effect list byte-identical throughout", r.flst_is(FLST_OLD))
    check("no delete/open-for-write ever addressed the effect list",
          not _flst_writes(r.mock))
    check("a reboot would be safe", r.boot_safe())


def s21_writetest_failures():
    print("S21: write-test failure paths - already-present refusal, dead "
          "mid-upload, corrupt storage; the effect list survives them all")
    r = Run(files={"GAIN.ZD2": b"OLD CODE"})
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD)
    check("already-present -> clean abort, nothing written",
          outcome == "aborted")
    check("existing file untouched",
          r.mock.files.get("GAIN.ZD2") == b"OLD CODE")
    check("effect list untouched", r.flst_is(FLST_OLD))

    r = Run(fault=mock_pedal.Fault("dead", sub=fs.SUB_WRITE_BLOCK,
                                   name="GAIN.ZD2", block=5))
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD)
    check("dead mid-upload -> unresolved", outcome == "unresolved")
    check("TRANSFER UNRESOLVED banner printed", r.banner_shown())
    check("the abort sent BOTH close bytes AFTER the wedge",
          r.abort_close_sent_after_wedge())
    check("effect list bytes were never touched", r.flst_is(FLST_OLD))
    check("no delete/open-for-write ever addressed the effect list",
          not _flst_writes(r.mock))

    r = Run(fault=mock_pedal.Fault("corrupt_stored", name="GAIN.ZD2"))
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD)
    check("corrupt storage -> clean abort (the readback gate)",
          outcome == "aborted")
    check("partial file removed", "GAIN.ZD2" not in r.mock.files)
    check("effect list untouched", r.flst_is(FLST_OLD))
    check("a reboot would be safe", r.boot_safe())


def s22_pedal_diy_writetest():
    print("S22: pedal_diy._writetest end to end against the mock - the real "
          "wrapper's happy path (on a native-size list) and its "
          "listed-name refusal")
    import pedal_diy
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    if not os.path.exists(zd2_path):
        skip("no XXGAIN build artifact on this checkout - build the gain "
             "effect first to run this scenario")
        return
    eid, gname = pedal_diy.read_zd2(zd2_path)

    flst_native = flst_check.pad_to_native(FLST_OLD, FACTORY_SIZE)
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_native})
    sess = fs.FileSession(mock)
    sess.pcmode_on()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._writetest(sess, zd2_path, eid, gname)
    check("writetest returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("file absent at the end", "XXGAIN.ZD2" not in mock.files)
    check("effect list byte-identical (native size, untouched)",
          mock.files.get(fs.FLST_NAME) == flst_native)
    check("no delete/open-for-write ever addressed the effect list",
          not _flst_writes(mock))

    # refusal: a name the effect list REFERENCES must be refused before
    # any write (deleting its file would strand the entry)
    flst_ref = zoomzt2.zoomzt2().add_effect(FLST_OLD, "XXGAIN.ZD2", "1.00",
                                            eid)
    mock2 = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_ref})
    sess2 = fs.FileSession(mock2)
    sess2.pcmode_on()
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            pedal_diy._writetest(sess2, zd2_path, eid, gname)
        check("listed name refused before any write", False,
              "writetest did not refuse")
    except SystemExit as e:
        check("listed name refused before any write",
              e.code == pedal_diy.EXIT_REFUSED, "exit=%r" % (e.code,))
    check("nothing was written to the refusing mock",
          "XXGAIN.ZD2" not in mock2.files
          and mock2.files.get(fs.FLST_NAME) == flst_ref
          and not mock2.wedged())


def s23_rescue_recovers_a_wedged_session():
    print("S23: rescue recovers a pedal WEDGED mid-file-session (pedal #1, "
          "2026-07-18) - it sends the close sequence even though PC-mode "
          "gets no reply, and the effect list reads back VALID")
    import pedal_diy

    # First prove the gap that the old pcmode-first rescue died on: a wedged
    # pedal does not answer PC-mode on, so pcmode_on() times out.
    w0 = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD}, wedged=True)
    sess0 = fs.FileSession(w0, recv_timeout=0.05)
    try:
        sess0.pcmode_on()
        check("PC-mode on a wedged pedal times out (the gap)", False,
              "pcmode_on unexpectedly returned")
    except fs.TransferTimeout:
        check("PC-mode on a wedged pedal times out (the gap)", True)

    # Now the real fixed rescue core against a fresh wedged mock: it must
    # tolerate the PC-mode silence, send the close sequence, unwedge the
    # pedal, and read the effect list back VALID.
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD}, wedged=True)
    sess = fs.FileSession(mock, recv_timeout=0.05)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._rescue_session(sess, None, None, None, False)
    check("rescue returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("the pedal is no longer wedged", not mock._wedged)
    close_seq = [p for p in mock.rx_log if len(p) > 4 and p[3] == 0x60
                 and p[4] in (fs.SUB_CLOSE, fs.SUB_SESSION_END)]
    check("the close sequence was sent", len(close_seq) >= 2)
    check("the effect list is untouched (rescue wrote nothing)",
          mock.files.get(fs.FLST_NAME) == FLST_OLD)


def s24_envelope_gate_refuses_bad_container():
    print("S24: the container-envelope gate refuses an out-of-invariant "
          "file BEFORE any pedal traffic (the @4 invariant the file in "
          "both 2026-07 pedal losses violated, plus a corrupt checksum)")
    import pedal_diy
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    if not os.path.exists(zd2_path):
        skip("no XXGAIN build artifact on this checkout - build the gain "
             "effect first to run this scenario")
        return
    with open(zd2_path, "rb") as f:
        good = f.read()
    errs = pedal_diy.check_envelope(good)
    check("the real build artifact passes the envelope lint", errs == [],
          "; ".join(errs))

    # the loss configuration: @4 = a stale build size, with the checksum
    # made valid again so ONLY the @4 invariant fires
    bad4 = bytearray(good)
    bad4[4:8] = (1285).to_bytes(4, "little")
    bad4[8:12] = (zlib.crc32(bytes(bad4)[12:-16])
                  ^ 0xFFFFFFFF).to_bytes(4, "little")
    errs = pedal_diy.check_envelope(bytes(bad4))
    check("@4 != 120 is flagged (and only that)",
          len(errs) == 1 and "@4" in errs[0], repr(errs))

    badcrc = bytearray(good)
    badcrc[8] ^= 0xFF
    errs = pedal_diy.check_envelope(bytes(badcrc))
    check("a corrupt checksum is flagged",
          any("checksum" in e for e in errs), repr(errs))

    badtile = good[:-8]   # truncated: sections no longer tile to the trailer
    errs = pedal_diy.check_envelope(badtile)
    check("a truncated container is flagged", errs != [], repr(errs))

    # extended invariants: the group byte need not equal the id's top byte,
    # but it must be a group of some model (@95 is inside the CRC span, so
    # recompute the checksum to isolate it)
    othergrp = bytearray(good)
    othergrp[95] ^= 0x01
    othergrp[8:12] = (zlib.crc32(bytes(othergrp)[12:-16])
                      ^ 0xFFFFFFFF).to_bytes(4, "little")
    errs = pedal_diy.check_envelope(bytes(othergrp))
    check("a group byte that differs from the id's top byte passes the "
          "envelope (group %d, id top byte %d)" % (othergrp[95], good[99]),
          errs == [], repr(errs))
    badgrp = bytearray(good)
    badgrp[95] = 0xF0
    badgrp[8:12] = (zlib.crc32(bytes(badgrp)[12:-16])
                    ^ 0xFFFFFFFF).to_bytes(4, "little")
    errs = pedal_diy.check_envelope(bytes(badgrp))
    check("a group byte no model has is flagged (and only that)",
          len(errs) == 1 and "group byte" in errs[0], repr(errs))

    # the companion icon: the real build's ZIC passes, a truncated one is
    # flagged, and a broken icon refuses an install end to end
    zic_path = os.path.splitext(zd2_path)[0] + ".ZIC"
    with open(zic_path, "rb") as f:
        good_zic = f.read()
    zerrs = pedal_diy.check_zic(good_zic)
    check("the real build icon passes the ZIC lint", zerrs == [],
          "; ".join(zerrs))
    zerrs = pedal_diy.check_zic(good_zic[:-8])
    check("a truncated icon is flagged", zerrs != [], repr(zerrs))

    zdir = tempfile.mkdtemp(prefix="envgate")
    with open(os.path.join(zdir, "GAIN.ZD2"), "wb") as f:
        f.write(good)
    with open(os.path.join(zdir, "GAIN.ZIC"), "wb") as f:
        f.write(good_zic[:-8])
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD})
    sess = fs.FileSession(mock)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            pedal_diy._execute(zoomzt2.zoomzt2(), sess, "install",
                               os.path.join(zdir, "GAIN.ZD2"), GAIN_ID,
                               "Gain")
        check("install with a broken icon refused", False, "no refusal")
    except SystemExit as e:
        check("install with a broken icon refused",
              e.code == pedal_diy.EXIT_REFUSED, "exit=%r" % (e.code,))
    check("broken-icon install: the mock is untouched",
          "GAIN.ZD2" not in mock.files
          and mock.files.get(fs.FLST_NAME) == FLST_OLD
          and not mock.wedged())

    # end to end: writetest and install on the @4-bad file refuse with
    # EXIT_REFUSED before a single request reaches the mock
    bad_path = os.path.join(tempfile.mkdtemp(prefix="envgate"), "GAIN.ZD2")
    with open(bad_path, "wb") as f:
        f.write(bytes(bad4))
    for label, run in (
            ("writetest", lambda s: pedal_diy._writetest(
                s, bad_path, GAIN_ID, "Gain")),
            ("install", lambda s: pedal_diy._execute(
                zoomzt2.zoomzt2(), s, "install", bad_path, GAIN_ID, "Gain"))):
        mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD})
        sess = fs.FileSession(mock)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                run(sess)
            check("%s refused the bad envelope" % label, False, "no refusal")
        except SystemExit as e:
            check("%s refused the bad envelope" % label,
                  e.code == pedal_diy.EXIT_REFUSED, "exit=%r" % (e.code,))
        check("%s: the mock is untouched" % label,
              "GAIN.ZD2" not in mock.files
              and mock.files.get(fs.FLST_NAME) == FLST_OLD
              and not mock.wedged())


def s25_rescue_remove_orphan():
    print("S25: pedal_diy._rescue_session with --remove - cleans up an "
          "orphan DIY file the effect list does NOT reference, refuses one "
          "it DOES reference (that is uninstall's job), refuses a non-DIY "
          "target before any pedal traffic, and never claims safety if a "
          "delete does not verify")
    import pedal_diy
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    zic_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZIC")
    if not (os.path.exists(zd2_path) and os.path.exists(zic_path)):
        skip("no XXGAIN build artifacts on this checkout - build the gain "
             "effect first to run this scenario")
        return
    eid, gname = pedal_diy.read_zd2(zd2_path)
    zbase = os.path.basename(zd2_path)
    zic_base = os.path.basename(zic_path)
    with open(zd2_path, "rb") as f:
        diy_zd2 = f.read()
    with open(zic_path, "rb") as f:
        diy_zic = f.read()

    diy_group = (eid >> 24) & 0xFF
    flst_without = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                             ("CHORUS.ZD2", "1.00", 0x06000020),
                             ("PLACEHLD.ZD2", "1.00", (diy_group << 24) | 0x01)])

    # --- orphan present, list does not reference it: gets removed ---
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_without,
                                       zbase: diy_zd2, zic_base: diy_zic})
    sess = fs.FileSession(mock)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._rescue_session(sess, None, None, [zic_base, zbase],
                                       False)
    check("orphan removal returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("orphan ZD2 removed from the mock", zbase not in mock.files)
    check("orphan ZIC removed from the mock", zic_base not in mock.files)
    check("effect list untouched by the removal",
          mock.files.get(fs.FLST_NAME) == flst_without)

    # --- registered (NOT an orphan): rescue succeeds but leaves it alone ---
    flst_with = zoomzt2.zoomzt2().add_effect(flst_without, zbase, "1.00", eid)
    mock2 = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_with,
                                        zbase: diy_zd2, zic_base: diy_zic})
    sess2 = fs.FileSession(mock2)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._rescue_session(sess2, None, None, [zic_base, zbase],
                                       False)
    check("registered-file rescue still returns EXIT_OK (the list itself "
          "is valid)", rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("registered ZD2 was NOT removed (not an orphan)", zbase in mock2.files)
    check("registered ZIC was NOT removed (not an orphan)",
          zic_base in mock2.files)
    check("effect list untouched", mock2.files.get(fs.FLST_NAME) == flst_with)

    # --- nothing to remove: reports cleanly, still safe ---
    mock3 = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_without})
    sess3 = fs.FileSession(mock3)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._rescue_session(sess3, None, None, [zic_base, zbase],
                                       False)
    check("nothing-to-remove rescue returns EXIT_OK",
          rc == pedal_diy.EXIT_OK, "rc=%d" % rc)
    check("nothing appeared that was not there before",
          mock3.files.get(fs.FLST_NAME) == flst_without
          and len(mock3.files) == 1)

    # --- a delete that does not verify: UNRESOLVED, never claims safe ---
    mock4 = mock_pedal.MockPedal(
        files={fs.FLST_NAME: flst_without, zbase: diy_zd2, zic_base: diy_zic})
    mock4.fault = mock_pedal.Fault("delete_ineffective", name=zbase)
    sess4 = fs.FileSession(mock4)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._rescue_session(sess4, None, None, [zic_base, zbase],
                                       False)
    check("a delete that does not verify returns EXIT_UNRESOLVED, never "
          "claims the pedal is safe", rc == pedal_diy.EXIT_UNRESOLVED,
          "rc=%d" % rc)

    # --- refuses a non-DIY (stock) target up front, before any pedal traffic
    stock = sorted(glob.glob(os.path.join(_ROOT, "effects", "Zoom-MS-70CDR+",
                                          "*.ZD2")))
    if not stock:
        print("     (no stock corpus on this checkout - skipping the "
              "stock-refusal check)")
    else:
        allow, _, _, reasons = pedal_diy.classify(stock[0])
        check("sanity check: a stock file classifies as NOT removable",
              not allow, repr(reasons))
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                pedal_diy._rescue(["--remove", stock[0]])
            check("--remove refuses a stock target", False, "did not refuse")
        except SystemExit as e:
            check("--remove refuses a stock target before touching a "
                  "pedal (classify runs before _connect)",
                  e.code == pedal_diy.EXIT_REFUSED, "exit=%r" % (e.code,))


def s26_resident_collision_gate():
    print("S26: the DIY-versus-DIY collision gate - an install whose "
          "filename or id collides with a DIFFERENT resident effect is "
          "REFUSED before any upload; the documented uninstall-first flow "
          "stays the only replace path")
    import pedal_diy

    # The pure decision function first - these run on every checkout.
    entries = [(7, "WFRES.ZD2", "1.00", 0x07001F55, 1)]
    check("clean incoming name+id -> no reasons",
          pedal_diy.check_resident_collisions(entries, "WFNEW.ZD2",
                                              0x07001F66) == [])
    r = pedal_diy.check_resident_collisions(entries, "WFRES.ZD2", 0x07001F66)
    check("same filename, different id -> filename-collision reason",
          len(r) == 1 and "DIFFERENT resident" in r[0], repr(r))
    r = pedal_diy.check_resident_collisions(entries, "WFRES.ZD2", 0x07001F55)
    check("same filename, same id -> uninstall-first reason",
          len(r) == 1 and "UNINSTALL FIRST" in r[0], repr(r))
    r = pedal_diy.check_resident_collisions(entries, "WFNEW.ZD2", 0x07001F55)
    check("different filename, same id -> id-collision reason",
          len(r) == 1 and "share an id" in r[0], repr(r))
    check("case-insensitive filename match (pedal names are canonical "
          "uppercase)",
          pedal_diy.check_resident_collisions(
              entries, "wfres.zd2", 0x07001F66) != [])

    # End to end through the REAL wrapper against the mock, with the real
    # XXGAIN build artifact (skips on a clean checkout, like S16).
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    zic_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZIC")
    if not (os.path.exists(zd2_path) and os.path.exists(zic_path)):
        skip("no XXGAIN build artifacts on this checkout - build the gain "
             "effect first to run this scenario")
        return
    eid, gname = pedal_diy.read_zd2(zd2_path)
    zbase = os.path.basename(zd2_path)
    diy_group = (eid >> 24) & 0xFF
    other_id = (diy_group << 24) | 0x1F5E   # same group, different low16
    grammar = zoomzt2.zoomzt2()             # grammar helpers only

    def refused_install(flst):
        """Run a real install against a fresh mock holding `flst`; expect
        an up-front EXIT_REFUSED with the mock untouched."""
        mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst})
        sess = fs.FileSession(mock)
        sess.pcmode_on()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                pedal_diy._execute(grammar, sess, "install", zd2_path, eid,
                                   gname)
            return None, mock
        except SystemExit as e:
            return e.code, mock

    # filename collision with a DIFFERENT resident effect
    flst_namehit = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                              (zbase, "1.00", other_id)])
    code, mock = refused_install(flst_namehit)
    check("filename collision refused with EXIT_REFUSED",
          code == pedal_diy.EXIT_REFUSED, "exit=%r" % (code,))
    check("filename collision: nothing uploaded, effect list untouched",
          zbase not in mock.files
          and mock.files.get(fs.FLST_NAME) == flst_namehit
          and not mock.wedged())

    # same effect already resident (same filename AND id)
    flst_same = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                           (zbase, "1.00", eid)])
    code, mock = refused_install(flst_same)
    check("already-installed same effect refused (uninstall-first flow)",
          code == pedal_diy.EXIT_REFUSED, "exit=%r" % (code,))
    check("already-installed: mock untouched",
          zbase not in mock.files
          and mock.files.get(fs.FLST_NAME) == flst_same)

    # id collision under a different resident filename
    flst_idhit = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                            ("WFOTHER.ZD2", "1.00", eid)])
    code, mock = refused_install(flst_idhit)
    check("id collision refused with EXIT_REFUSED",
          code == pedal_diy.EXIT_REFUSED, "exit=%r" % (code,))
    check("id collision: mock untouched",
          zbase not in mock.files
          and mock.files.get(fs.FLST_NAME) == flst_idhit)

    # control: a collision-free list still installs (the gate does not
    # false-positive; S16 proves the full round-trip)
    flst_clean = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                            ("PLACEHLD.ZD2", "1.00",
                             (diy_group << 24) | 0x01)])
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst_clean})
    sess = fs.FileSession(mock)
    sess.pcmode_on()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pedal_diy._execute(grammar, sess, "install", zd2_path, eid,
                                gname)
    check("collision-free install still returns EXIT_OK",
          rc == pedal_diy.EXIT_OK, "rc=%r" % (rc,))
    check("collision-free install landed the file",
          mock.files.get(zbase) is not None)


def s28_upload_margin():
    print("S28: the free-space gate holds UPLOAD_MARGIN (%d bytes) exactly, "
          "for install AND write test" % fs.UPLOAD_MARGIN)
    check("UPLOAD_MARGIN is 100 KB", fs.UPLOAD_MARGIN == 100 * 1024)
    check("alloc_size rounds UP to ALLOC_UNIT (4,090 bytes, the pedal's "
          "unit)",
          fs.ALLOC_UNIT == 4090
          and (fs.alloc_size(0), fs.alloc_size(1), fs.alloc_size(4090),
               fs.alloc_size(4091), fs.alloc_size(4096))
          == (0, 4090, 4090, 8180, 8180))
    need = sum(fs.alloc_size(len(d)) for _, d in INSTALL_FILES)

    r = Run(disk_available=need + fs.UPLOAD_MARGIN - 1)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("install: one byte short of the margin is a clean abort",
          outcome == "aborted")
    check("install: nothing was written", not wrote_anything(r))
    check("install: no file left behind",
          "GAIN.ZD2" not in r.mock.files and "GAIN.ZIC" not in r.mock.files)
    check("install: the refusal names the margin",
          "safety margin" in getattr(r, "message", ""))
    check("install: effect list untouched", r.flst_is(FLST_OLD))
    check("install: a reboot would be safe", r.boot_safe())

    r = Run(disk_available=need + fs.UPLOAD_MARGIN)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("install: exactly the margin left is allowed", outcome == "success")
    check("install: ZD2 stored byte-exact",
          r.mock.files.get("GAIN.ZD2") == ZD2_BYTES)

    need1 = fs.alloc_size(len(ZD2_BYTES))
    r = Run(disk_available=need1 + fs.UPLOAD_MARGIN - 1)
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD)
    check("writetest: one byte short of the margin is a clean abort",
          outcome == "aborted")
    check("writetest: nothing was written", not wrote_anything(r))
    check("writetest: effect list untouched", r.flst_is(FLST_OLD))

    r = Run(disk_available=need1 + fs.UPLOAD_MARGIN)
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD)
    check("writetest: exactly the margin left is allowed",
          outcome == "success")


class _PedalReached(Exception):
    """Raised by the tripwires below; never caught by pedal_diy."""


@contextlib.contextmanager
def _pedal_tripwire():
    """Replace pedal_diy's two routes to a real pedal (_run_transfer, and
    _connect beneath it) with tripwires that record the call and raise. So
    main() can be driven end to end with NO way to open a MIDI port, and a
    scenario can prove that a refusal came before any pedal contact."""
    import pedal_diy
    calls = []

    def trip_run(*a, **k):
        calls.append(("_run_transfer", a, k))
        raise _PedalReached("tripwire: _run_transfer reached")

    def trip_connect(*a, **k):
        calls.append(("_connect", a, k))
        raise _PedalReached("tripwire: _connect reached")

    saved = (pedal_diy._run_transfer, pedal_diy._connect)
    pedal_diy._run_transfer, pedal_diy._connect = trip_run, trip_connect
    try:
        yield calls
    finally:
        pedal_diy._run_transfer, pedal_diy._connect = saved


def _main(argv):
    """pedal_diy.main(argv) under the tripwire. Returns (how, value, calls,
    output): how is 'returned', 'exit' or 'pedal' (a tripwire fired)."""
    import pedal_diy
    out = io.StringIO()
    with _pedal_tripwire() as calls:
        try:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                rc = pedal_diy.main(argv)
            return "returned", rc, calls, out.getvalue()
        except SystemExit as e:
            return "exit", e.code, calls, out.getvalue()
        except _PedalReached:
            return "pedal", None, calls, out.getvalue()


def s37_expect_model_and_free_space_line():
    print("S37: --expect-model is validated before any pedal contact and "
          "reaches the which-pedal guard; the free-space verdict is printed")
    import pedal_diy
    import pedal_common
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")

    # an unknown model and a missing value: refused (exit 2), no contact
    how, val, calls, out = _main(["install", zd2_path,
                                  "--expect-model", "MS-99Z+"])
    check("an unknown --expect-model is refused with exit 2",
          how == "exit" and val == pedal_diy.EXIT_REFUSED, "%s %r" % (how, val))
    check("the refusal names the known models",
          "MS-80IR+" in out and "MS-70CDR+" in out)
    check("an unknown --expect-model never reaches the pedal", not calls)
    how, val, calls, out = _main(["install", zd2_path, "--expect-model"])
    check("--expect-model without a value is refused with exit 2",
          how == "exit" and val == pedal_diy.EXIT_REFUSED, "%s %r" % (how, val))
    check("a missing value never reaches the pedal", not calls)

    # a valid model reaches the transfer with expect_model set (needs the
    # gain build so classify allows the file)
    if os.path.exists(zd2_path) and os.path.exists(
            os.path.splitext(zd2_path)[0] + ".ZIC"):
        how, val, calls, out = _main(["install", zd2_path,
                                      "--expect-model", "ms-70cdr+"])
        got = [c for c in calls if c[0] == "_run_transfer"]
        check("a known --expect-model (any case) reaches _run_transfer",
              how == "pedal" and len(got) == 1, "%s %r" % (how, calls))
        check("... carrying the model to the transfer",
              bool(got) and got[0][2].get("expect_model") == "ms-70cdr+")
    else:
        skip("no XXGAIN build artifacts - the --expect-model pass-through "
             "check needs the gain build")

    # --port: refused before any pedal contact without --expect-model, with
    # no value, or given twice; with --expect-model it reaches the transfer
    P = "ZOOM MS Plus Series A"
    for argv, label in (
            (["install", zd2_path, "--port", P], "without --expect-model"),
            (["install", zd2_path, "--port"], "without a value"),
            (["install", zd2_path, "--port", "--expect-model", "MS-70CDR+"],
             "with a flag for its value"),
            (["install", zd2_path, "--port", P, "--port", P,
              "--expect-model", "MS-70CDR+"], "given twice")):
        how, val, calls, out = _main(argv)
        check("--port %s is refused with exit 2, no pedal contact" % label,
              how == "exit" and val == pedal_diy.EXIT_REFUSED and not calls,
              "%s %r %r %s" % (how, val, calls, out[-200:]))
    if os.path.exists(zd2_path) and os.path.exists(
            os.path.splitext(zd2_path)[0] + ".ZIC"):
        how, val, calls, out = _main(["uninstall", zd2_path, "--port", P,
                                      "--expect-model", "MS-70CDR+"])
        got = [c for c in calls if c[0] == "_run_transfer"]
        check("--port with --expect-model reaches _run_transfer carrying "
              "both", how == "pedal" and len(got) == 1
              and got[0][2].get("port") == P
              and got[0][2].get("expect_model") == "MS-70CDR+",
              "%s %r" % (how, calls))
    else:
        skip("no XXGAIN build artifacts - the --port pass-through check "
             "needs the gain build")
    check("the module line a driving script reads is present",
          pedal_diy.PIN_OPTIONS == ("--port", "--expect-model"))

    # the real _connect, on a faked port list: two MS Plus ports without
    # --port, and a --port naming an absent port, refuse with exit 2 and
    # open nothing
    real = (pedal_common.mido.get_input_names,
            pedal_common.mido.get_output_names,
            pedal_common.mido.open_input, pedal_common.mido.open_output)
    opened = []

    def _no_open(name):
        opened.append(name)
        raise _PedalReached("a port was opened")
    try:
        pedal_common.mido.get_input_names = lambda: [P, P[:-1] + "B"]
        pedal_common.mido.get_output_names = lambda: [P, P[:-1] + "B"]
        pedal_common.mido.open_input = pedal_common.mido.open_output = _no_open
        for args, label in (((None, None), "two pedals, no --port"),
                            (("ZOOM MS Plus Series C", "MS-70CDR+"),
                             "--port naming an absent port")):
            rc = None
            try:
                with contextlib.redirect_stdout(io.StringIO()), \
                        contextlib.redirect_stderr(io.StringIO()):
                    pedal_diy._connect(*args)
            except SystemExit as e:
                rc = e.code
            except _PedalReached:
                rc = "opened"
            check("_connect, %s: refused with exit 2, nothing opened" % label,
                  rc == pedal_diy.EXIT_REFUSED and not opened,
                  "rc=%r opened=%r" % (rc, opened))
    finally:
        (pedal_common.mido.get_input_names,
         pedal_common.mido.get_output_names,
         pedal_common.mido.open_input, pedal_common.mido.open_output) = real
    with contextlib.redirect_stdout(io.StringIO()):
        good = pedal_common.pin_selftest()
    check("the --port pin's own cases (pedal_common.pin_selftest)", good)

    # _autosave_off hands expect_model and the --port pin to the guard
    seen = []
    saved = (pedal_common.assert_autosave_off, pedal_common.editor_off)
    pedal_common.assert_autosave_off = (
        lambda pedal, expect_model=None, port=None, **k:
        seen.append((expect_model, port)))
    pedal_common.editor_off = lambda pedal: None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            pedal_diy._autosave_off(object(), "MS-80IR+")
            pedal_diy._autosave_off(object())
            pedal_diy._autosave_off(object(), "MS-70CDR+",
                                    port="ZOOM MS Plus Series A")
    finally:
        pedal_common.assert_autosave_off, pedal_common.editor_off = saved
    check("_autosave_off passes the model and the --port pin to the "
          "which-pedal guard",
          seen == [("MS-80IR+", None), (None, None),
                   ("MS-70CDR+", "ZOOM MS Plus Series A")], repr(seen))

    # the engine's log: only the free-space verdict reaches the user
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        pedal_diy._session_log("tx 52006e6000")
        pedal_diy._session_log("rx 52006e6000")
        pedal_diy._session_log("free space OK: 699390 bytes free of 6204530,"
                               " need 12288, 687102 left after (margin "
                               "102400)")
    lines = out.getvalue().splitlines()
    check("the free-space verdict is printed, and nothing else of the log",
          len(lines) == 1 and lines[0].startswith("pedal_diy: free space OK"),
          repr(lines))


def s38_load_limit_gate():
    print("S38: the load-limit gate refuses an over-limit or unmeasurable "
          "file BEFORE any pedal contact, on install and writetest; the real "
          "gain build passes")
    import pedal_diy
    import load_limit
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    if not (os.path.exists(zd2_path) and os.path.exists(
            os.path.splitext(zd2_path)[0] + ".ZIC")):
        skip("no XXGAIN build artifacts - build the gain effect first to "
             "run this scenario")
        return

    # the real build passes, and main() reaches the transfer
    how, val, calls, out = _main(["install", zd2_path])
    check("the gain build passes the gate and reaches the transfer",
          how == "pedal" and any(c[0] == "_run_transfer" for c in calls),
          "%s %r" % (how, calls))
    check("the verdict line is printed before contact",
          "load limit:" in out and "<= 80,512 B" in out)

    saved = load_limit.zd2_alloc_sections
    try:
        # over the limit: the first size that froze a pedal
        load_limit.zd2_alloc_sections = (
            lambda data: {".text": 960, ".const": 80488})
        for op in ("install", "writetest"):
            how, val, calls, out = _main([op, zd2_path])
            check("%s: an 81,448 B image is refused with exit 2" % op,
                  how == "exit" and val == pedal_diy.EXIT_REFUSED,
                  "%s %r" % (how, val))
            check("%s: the refusal names the limit" % op,
                  "80,512 B" in out and "81,448 B" in out)
            check("%s: nothing reached the pedal" % op, not calls)

        # cannot measure: refused too, never assumed small
        def cannot(data):
            raise load_limit.LoadLimitUnmeasurable("synthetic")
        load_limit.zd2_alloc_sections = cannot
        how, val, calls, out = _main(["install", zd2_path])
        check("install: an unmeasurable file is refused with exit 2",
              how == "exit" and val == pedal_diy.EXIT_REFUSED,
              "%s %r" % (how, val))
        check("install: an unmeasurable file never reaches the pedal",
              not calls)

        # uninstall is exempt: an over-limit file must stay removable
        load_limit.zd2_alloc_sections = (
            lambda data: {".text": 960, ".const": 80488})
        how, val, calls, out = _main(["uninstall", zd2_path])
        check("uninstall is exempt: an over-limit file still reaches the "
              "transfer, so it can always be removed",
              how == "pedal" and any(c[0] == "_run_transfer" for c in calls),
              "%s %r" % (how, calls))
    finally:
        load_limit.zd2_alloc_sections = saved


def s39_rescue_which_pedal_guard():
    print("S39: rescue refuses with two MS Plus pedals connected, parses "
          "--expect-model (never as the FLST path), and refuses bad flags, "
          "all before any pedal contact")
    import pedal_diy
    import pedal_common
    saved = pedal_common.ms_plus_input_ports
    try:
        pedal_common.ms_plus_input_ports = lambda: ["ZOOM MS Plus Series"]
        for argv, label in (
                (["rescue", "--expect-model", "MS-99Z+"],
                 "an unknown --expect-model"),
                (["rescue", "--expect-model"], "--expect-model without a "
                                               "value"),
                (["rescue", "--bogus"], "an unknown flag")):
            how, val, calls, out = _main(argv)
            check("rescue: %s is refused with exit 2" % label,
                  how == "exit" and val == pedal_diy.EXIT_REFUSED,
                  "%s %r" % (how, val))
            check("rescue: %s never reaches the pedal" % label, not calls)

        pedal_common.ms_plus_input_ports = (
            lambda: ["ZOOM MS Plus Series", "ZOOM MS Plus Series 2"])
        how, val, calls, out = _main(["rescue"])
        check("rescue: two MS Plus pedals connected is refused with exit 2",
              how == "exit" and val == pedal_diy.EXIT_REFUSED
              and "REFUSED" in out and "MS Plus pedals are connected" in out,
              "%s %r %s" % (how, val, out[-300:]))
        check("rescue: two pedals never reach a connection", not calls)

        pedal_common.ms_plus_input_ports = lambda: ["ZOOM MS Plus Series"]
        how, val, calls, out = _main(["rescue", "--expect-model",
                                      "ms-70cdr+"])
        check("rescue: a known --expect-model with one pedal reaches the "
              "connection (the value is not read as a file path)",
              how == "pedal" and any(c[0] == "_connect" for c in calls),
              "%s %r %s" % (how, calls, out[-200:]))
    finally:
        pedal_common.ms_plus_input_ports = saved


def s40_refusal_and_safe_abort_leave_pcmode():
    print("S40: refusals after PC-mode-on (exit 2, including the engine's "
          "after-reads-only refusals) and a verified-safe abort (exit 3) "
          "all leave PC mode, so the next tool's autosave check is not "
          "stranded")
    import pedal_diy
    grammar = zoomzt2.zoomzt2()   # never connects; grammar helpers only

    # a refusal inside the effect-list computation: the list on the pedal
    # does not validate, so the uninstall is refused before any write
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: b"\x00" * 64})
    sess = fs.FileSession(mock)
    sess.pcmode_on()
    check("the mock is in PC mode before the refusal", mock.pcmode == 1)
    out = io.StringIO()
    code = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            pedal_diy._execute(grammar, sess, "uninstall", "XXGAIN.ZD2",
                               0x07001000, "DIY Gain")
        except SystemExit as e:
            code = e.code
    check("the refusal keeps its exit code 2",
          code == pedal_diy.EXIT_REFUSED, repr(code))
    check("the refusal left PC mode", mock.pcmode == 0)
    check("nothing was written", mock.files.get(fs.FLST_NAME) == b"\x00" * 64)

    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    if not os.path.exists(zd2_path):
        skip("no XXGAIN build artifacts - the writetest half needs the "
             "gain build")
        return
    eid, gname = pedal_diy.read_zd2(zd2_path)
    base = os.path.basename(zd2_path)

    def writetest(mock):
        sess = fs.FileSession(mock)
        sess.pcmode_on()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = pedal_diy._writetest(sess, zd2_path, eid, gname)
        return rc, out.getvalue()

    # the free-space gate refuses a writetest after reads only: that is a
    # refusal (exit 2), not a failure, because nothing was written
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD},
                                disk_available=1024)
    rc, out = writetest(mock)
    check("a writetest with no free space is refused (exit 2)",
          rc == pedal_diy.EXIT_REFUSED and "REFUSED" in out
          and "not enough free space" in out, "rc=%r" % rc)
    check("the space refusal left PC mode", mock.pcmode == 0)
    check("the space refusal wrote nothing",
          set(mock.files) == {fs.FLST_NAME}
          and mock.files.get(fs.FLST_NAME) == FLST_OLD)

    # the file already on the pedal: also a refusal after reads only
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD,
                                       base: b"OLD CODE"})
    rc, out = writetest(mock)
    check("a writetest of a file already on the pedal is refused (exit 2)",
          rc == pedal_diy.EXIT_REFUSED and "already on the pedal" in out,
          "rc=%r" % rc)
    check("the presence refusal left PC mode", mock.pcmode == 0)
    check("the file already there is untouched",
          mock.files.get(base) == b"OLD CODE")

    # a verified-safe abort: the upload reads back different, so the
    # engine deletes it and verifies the list - exit 3
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD})
    mock.fault = mock_pedal.Fault("corrupt_stored", name=base)
    rc, out = writetest(mock)
    check("a writetest whose readback differs is a verified-safe abort "
          "(exit 3)", rc == pedal_diy.EXIT_SAFE_ABORT, "rc=%r" % rc)
    check("the safe abort left PC mode", mock.pcmode == 0)
    check("the corrupted upload was removed again", base not in mock.files)
    check("the effect list is untouched",
          mock.files.get(fs.FLST_NAME) == FLST_OLD)


def make_patch(name, ids, header_ids=None):
    """A patch built from the layout alone: "PTCF", length, version 2, the
    effect count, the target word, 6 zero bytes, a 10-byte short name, one
    id per effect, then an EDTB chunk (one 24-byte record per effect, the
    on bit in bit 0 and the id in bits 1..29, little-endian) and a NAME
    chunk. `header_ids` overrides the header list (to put an id in the
    records only)."""
    header_ids = ids if header_ids is None else header_ids
    edtb = b"".join(((eid << 1) | 1).to_bytes(24, "little") for eid in ids)
    body = (len(ids).to_bytes(4, "little") + (0x40000).to_bytes(4, "little")
            + bytes(6) + name.encode("ascii")[:10].ljust(10, b"\x00")
            + b"".join(e.to_bytes(4, "little") for e in header_ids)
            + b"EDTB" + len(edtb).to_bytes(4, "little") + edtb
            + b"NAME" + (32).to_bytes(4, "little")
            + name.encode("ascii").ljust(28, b" ") + bytes(4))
    total = 12 + len(body)
    out = (b"PTCF" + total.to_bytes(4, "little") + (2).to_bytes(4, "little")
           + body)
    return out + bytes(848 - len(out))      # the pedal's fixed record size


def s41_uninstall_patch_scan():
    print("S41: before an uninstall the patches are READ: saved patches that "
          "use the effect are listed, a current patch that uses it refuses "
          "(exit 2), and every failed read refuses; nothing is written and "
          "PC mode is never entered")
    import pedal_diy
    import pedal_common
    diy = 0x09001000
    stock = make_patch("Clean", [0x08000010, 0x06000020])
    uses = make_patch("Fuzz Lead", [0x08000010, diy])
    rec_only = make_patch("Odd One", [diy], header_ids=[0x08000010])
    patches = [stock] * 12
    patches[1] = uses          # patch 2: bank 0, program 1
    patches[10] = rec_only     # patch 11: bank 1, program 0

    check("the layout decodes: name, header ids and record ids",
          pedal_diy.patch_effect_ids(uses)
          == ("Fuzz Lead", [0x08000010, diy], [0x08000010, diy]))
    check("garbage does not decode",
          pedal_diy.patch_effect_ids(b"PTCF" + bytes(40)) is None
          and pedal_diy.patch_effect_ids(b"NOPE" + bytes(900)) is None)

    def scan(mock):
        out = io.StringIO()
        code, saved = None, None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                saved = pedal_diy.check_patches(mock, diy, "DIY Gain")
            except SystemExit as e:
                code = e.code
        return code, saved, out.getvalue()

    def unexpected(mock):
        """Every request the mock received that is NOT one of the scan's
        three reads: patch info (44), a slot read (46 00 00 + bank and
        program, 4 bytes) and the current-patch read (64 13). A whitelist,
        so a store-patch (45), a current-patch write (64 12), a parameter
        write (64 20) or anything new fails this instead of slipping by."""
        def is_read(p):
            p = list(p)
            return (p == pedal_diy.PATCH_INFO_REQ
                    or p == pedal_diy.CURRENT_PATCH_REQ
                    or (len(p) == len(pedal_diy.SLOT_READ_REQ) + 4
                        and p[:len(pedal_diy.SLOT_READ_REQ)]
                        == pedal_diy.SLOT_READ_REQ))
        return [bytes(p).hex(" ") for p in mock.rx_log if not is_read(p)]

    def untouched(mock):
        return (mock.file_api_msgs == 0 and mock.pcmode == 0
                and not unexpected(mock))

    # the whitelist itself: reads pass, the writes a scan must never send
    # fail it
    probe = mock_pedal.MockPedal(patches=[stock], current_patch=stock)
    probe.rx_log = [bytes(pedal_diy.PATCH_INFO_REQ),
                    bytes(pedal_diy.SLOT_READ_REQ + [0, 0, 0, 0]),
                    bytes(pedal_diy.CURRENT_PATCH_REQ)]
    check("the read-only whitelist accepts the scan's three reads",
          untouched(probe), repr(unexpected(probe)))
    for label, req in (
            ("a store-patch (45)", [0x52, 0x00, 0x6E, 0x45, 0, 0, 0, 0]),
            ("a current-patch write (64 12)", [0x52, 0x00, 0x6E, 0x64, 0x12]),
            ("a parameter write (64 20)",
             [0x52, 0x00, 0x6E, 0x64, 0x20, 0, 0x64, 0x0F, 0, 0, 0, 0, 0]),
            ("PC mode on (52)", [0x52, 0x00, 0x6E, 0x52]),
            ("a slot read with extra bytes",
             pedal_diy.SLOT_READ_REQ + [0, 0, 0, 0, 0])):
        probe.rx_log = [bytes(pedal_diy.PATCH_INFO_REQ), bytes(req)]
        check("the whitelist rejects %s" % label, not untouched(probe))

    mock = mock_pedal.MockPedal(patches=patches, current_patch=stock)
    code, saved, out = scan(mock)
    check("a clean scan returns without refusing", code is None, out[-300:])
    check("it lists patch 2 (header and record) and patch 11 (record only; "
          "bank 1, program 0)",
          saved == [(2, "Fuzz Lead"), (11, "Odd One")], repr(saved))
    check("the list is printed", "2 'Fuzz Lead', 11 'Odd One'" in out)
    check("all 12 slots and the current patch were read",
          "read 12 saved patches" in out
          and sum(1 for p in mock.rx_log if p[3] == 0x46) == 12)
    check("nothing written, no file session, PC mode never entered",
          untouched(mock), repr(unexpected(mock)))

    # an MS-200D+ holds 250 patches, banks of 10: the count needs both of
    # its 7-bit bytes, and every slot up to 250 is read
    big = [stock] * 250
    big[127] = uses            # patch 128: bank 12, program 7
    big[249] = rec_only        # patch 250: bank 24, program 9
    mock = mock_pedal.MockPedal(patches=big, current_patch=stock)
    code, saved, out = scan(mock)
    check("250 patches (an MS-200D+): patches 128 and 250 are listed",
          code is None and saved == [(128, "Fuzz Lead"), (250, "Odd One")],
          "%r %r %s" % (code, saved, out[-300:]))
    check("  all 250 slots were read, read-only",
          "read 250 saved patches" in out
          and sum(1 for p in mock.rx_log if p[3] == 0x46) == 250
          and untouched(mock), repr(unexpected(mock))[:200])

    # the backup (backup_pedal.py) reads the patches through zoom-zt2's
    # patch_check and patch_download: on the same 250-patch mock they say
    # 250 in banks of 10 and fetch patch 128 and patch 250 whole
    class _ZtOnMock(zoomzt2.zoomzt2):
        """zoom-zt2 on the mock: its blocking receive() becomes one poll,
        which the mock answers at once or not at all."""
        def __init__(self, m):
            inp, self.outport = m.as_mido_ports()

            class _Recv:
                def receive(self):
                    msg = inp.poll()
                    if msg is None:
                        raise RuntimeError("the mock did not answer")
                    return msg
            self.inport = _Recv()

    mock = mock_pedal.MockPedal(patches=big, current_patch=stock)
    zt = _ZtOnMock(mock)
    count, _, bsize = zt.patch_check()
    check("250 patches: zoom-zt2's count for the backup is 250, banks of 10",
          (count, bsize) == (250, 10), repr((count, bsize)))
    got128, got250 = zt.patch_download(128), zt.patch_download(250)
    check("  and it fetches patch 128 and patch 250 byte for byte",
          bytes(got128)[:len(uses)] == uses
          and bytes(got250)[:len(rec_only)] == rec_only,
          "%d %d bytes" % (len(got128 or b""), len(got250 or b"")))

    mock = mock_pedal.MockPedal(patches=[stock] * 3, current_patch=stock,
                                bank_size=3)
    code, saved, out = scan(mock)
    check("no saved patch uses it: says so", code is None and saved == []
          and "no saved patch uses" in out, "%r %s" % (code, out[-300:]))

    mock = mock_pedal.MockPedal(patches=patches, current_patch=uses)
    code, saved, out = scan(mock)
    check("the current patch uses it: refused with exit 2",
          code == pedal_diy.EXIT_REFUSED, repr(code))
    check("... naming the current patch and the cure",
          "CURRENT patch ('Fuzz Lead')" in out
          and "Select a patch without it first" in out)
    check("... after listing the saved patches", "2 'Fuzz Lead'" in out)
    check("... nothing written, PC mode never entered", untouched(mock))

    for label, setup in (
            ("no patch-info reply",
             lambda m: setattr(m, "patches", None)),
            ("a slot that never answers",
             lambda m: (setattr(m, "patch_fault", "slot_silent"),
                        setattr(m, "patch_fault_slot", 7))),
            ("a slot with a bad CRC",
             lambda m: (setattr(m, "patch_fault", "slot_bad_crc"),
                        setattr(m, "patch_fault_slot", 12))),
            ("no current-patch reply",
             lambda m: setattr(m, "patch_fault", "current_silent")),
            ("a slot that does not decode",
             lambda m: m.patches.__setitem__(3, b"PTCF" + bytes(844))),
            ("a slot reply with no data",
             lambda m: m.patches.__setitem__(4, b""))):
        mock = mock_pedal.MockPedal(patches=list(patches),
                                    current_patch=stock)
        setup(mock)
        code, saved, out = scan(mock)
        check("%s: refused with exit 2, nothing written" % label,
              code == pedal_diy.EXIT_REFUSED and untouched(mock),
              "%r %s" % (code, out[-200:]))

    # the wiring: uninstall scans inside _autosave_off, before PC mode;
    # install and writetest never scan
    class _FakePedal:
        def __init__(self, mock):
            self.inport, self.outport = mock.as_mido_ports()

        def is_connected(self):
            return True

        def disconnect(self):
            pass

    saved_fns = (pedal_diy._connect, pedal_common.assert_autosave_off,
                 pedal_common.editor_off)
    left_editor = []
    try:
        pedal_common.assert_autosave_off = lambda pedal, **k: None
        pedal_common.editor_off = lambda pedal: left_editor.append(1)
        mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD},
                                    patches=patches, current_patch=uses)
        pedal_diy._connect = lambda *a, **k: _FakePedal(mock)
        out = io.StringIO()
        code = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                pedal_diy._run_transfer("uninstall", "XXGAIN.ZD2", diy,
                                        "DIY Gain")
            except SystemExit as e:
                code = e.code
        check("_run_transfer uninstall: the current patch refuses, exit 2",
              code == pedal_diy.EXIT_REFUSED,
              "%r %s" % (code, out.getvalue()[-200:]))
        check("_run_transfer uninstall: PC mode never entered, nothing "
              "written", untouched(mock) and mock.files[fs.FLST_NAME]
              == FLST_OLD)
        check("_run_transfer uninstall: editor mode was left after the "
              "refusal", left_editor == [1])

        seen = []

        def capture(pedal, expect_model=None, patch_scan=None, **kw):
            seen.append(patch_scan)
            raise _PedalReached("stop before PC mode")
        saved_off = pedal_diy._autosave_off
        pedal_diy._autosave_off = capture
        try:
            for op in ("install", "writetest", "uninstall"):
                try:
                    pedal_diy._run_transfer(op, "XXGAIN.ZD2", diy, "DIY Gain")
                except _PedalReached:
                    pass
        finally:
            pedal_diy._autosave_off = saved_off
        check("install and writetest never scan; uninstall does",
              seen[0] is None and seen[1] is None and callable(seen[2]),
              repr(seen))
    finally:
        (pedal_diy._connect, pedal_common.assert_autosave_off,
         pedal_common.editor_off) = saved_fns


def _retarget(data, target):
    """`data` with the header target @12 set to `target` and the checksum
    recomputed (@12 is inside the checksum span)."""
    b = bytearray(data)
    b[12:16] = target.to_bytes(4, "little")
    b[8:12] = (zlib.crc32(bytes(b)[12:-16]) ^ 0xFFFFFFFF).to_bytes(4, "little")
    return bytes(b)


def _regroup(data, group, groupname):
    """`data` moved to `group`: the group byte @95, the id's top byte @99
    and the group name @111 (11 bytes, NUL-padded), checksum recomputed."""
    b = bytearray(data)
    b[95] = group
    b[99] = group
    nm = groupname.encode("ascii")
    b[111:122] = nm + bytes(11 - len(nm))
    b[8:12] = (zlib.crc32(bytes(b)[12:-16]) ^ 0xFFFFFFFF).to_bytes(4, "little")
    return bytes(b)


def s43_group_differs_from_id():
    print("S43: a file whose group byte differs from its id's top byte: "
          "with the zoom-zt2 group patch it installs into the GROUP byte's "
          "section and uninstalls back to the same list; without the patch "
          "it is refused before anything is written")
    import pedal_diy
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    zic_path = os.path.splitext(zd2_path)[0] + ".ZIC"
    if not (os.path.exists(zd2_path) and os.path.exists(zic_path)):
        skip("no XXGAIN build artifacts - build the gain effect first to run "
             "this scenario")
        return
    with open(zd2_path, "rb") as f:
        good = f.read()
    with open(zic_path, "rb") as f:
        icon = f.read()
    # the gain build moved to group 6, MODULATION on the MS-70CDR+; its id
    # keeps its top byte 7
    b = bytearray(good)
    b[95] = 6
    b[111:122] = b"MODULATION" + bytes(1)
    b[8:12] = (zlib.crc32(bytes(b)[12:-16]) ^ 0xFFFFFFFF).to_bytes(4, "little")
    odd = bytes(b)
    check("the test file: group byte 6, id top byte 7",
          odd[95] == 6 and odd[99] == 7)
    check("it passes the envelope", pedal_diy.check_envelope(odd) == [],
          repr(pedal_diy.check_envelope(odd)))
    check("it fits the MS-70CDR+ (6 is MODULATION there)",
          pedal_diy.check_model_fit(odd, "MS-70CDR+") == [])
    check("its group fits the MS-70CDR+",
          pedal_diy.check_group_for_model(odd, "MS-70CDR+") == [])
    errs = pedal_diy.check_group_for_model(odd, "MS-80IR+")
    check("its group does not fit the MS-80IR+ (6 is TOOL there), by the "
          "group check alone",
          len(errs) == 1 and "group name" in errs[0] and "TOOL" in errs[0],
          repr(errs))
    errs = pedal_diy.check_group_for_model(odd, "MS-60B+")
    check("its group fits the MS-60B+ (6 is MODULATION there too)",
          errs == [], repr(errs))

    # one file name listed twice is refused by the list check, whatever the
    # zoom-zt2 clone (both entries sit in their id's own section)
    twice = make_flst([("DELAY.ZD2", "1.00", 0x08000010),
                       ("DELAY.ZD2", "1.00", 0x08000011),
                       ("CHORUS.ZD2", "1.00", 0x06000020),
                       ("STOCKSFX.ZD2", "1.00", 0x07000001)])
    ok, problems, _ = flst_check.validate_flst(twice)
    check("a file name listed twice does not validate",
          not ok and any("listed 2 times" in p for p in problems),
          repr(problems))

    zdir = tempfile.mkdtemp(prefix="oddgroup")
    path = os.path.join(zdir, "XXGAIN.ZD2")
    with open(path, "wb") as f:
        f.write(odd)
    with open(os.path.join(zdir, "XXGAIN.ZIC"), "wb") as f:
        f.write(icon)
    eid, gname = pedal_diy.read_zd2(path)
    grammar = zoomzt2.zoomzt2()
    mock = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD})
    sess = fs.FileSession(mock)
    sess.pcmode_on()
    patched = flst_check.grammar_has_group_patch()

    # the dry run gives the same verdict as the real install, with no pedal
    how, val, calls, text = _main(["install", path, "--dry-run"])
    if patched:
        check("with the group patch: install --dry-run passes, no pedal",
              how == "returned" and val == pedal_diy.EXIT_OK
              and "checks PASSED" in text and not calls,
              "%s %r calls=%r %s" % (how, val, calls, text[-300:]))
    else:
        check("no group patch: install --dry-run is refused (exit 2), the "
              "patch named, no pedal",
              how == "exit" and val == pedal_diy.EXIT_REFUSED
              and "zoom-zt2-group.patch" in text
              and "checks PASSED" not in text and not calls,
              "%s %r calls=%r %s" % (how, val, calls, text[-300:]))
    out = io.StringIO()
    rc = None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = pedal_diy._execute(grammar, sess, "install", path, eid, gname)
    except SystemExit as e:
        rc = e.code

    if not patched:
        check("no group patch: the install is refused (exit 2)",
              rc == pedal_diy.EXIT_REFUSED, "rc=%r" % (rc,))
        check("no group patch: the refusal names the patch",
              "zoom-zt2-group.patch" in out.getvalue(), out.getvalue()[-300:])
        check("no group patch: the mock is untouched",
              "XXGAIN.ZD2" not in mock.files
              and mock.files.get(fs.FLST_NAME) == FLST_OLD
              and not mock.wedged())
        # a list that already holds such an entry is read short by the
        # unpatched grammar: it must not validate, and the patch is named
        at = FLST_OLD.index(b"DELAY.ZD2\x00") + 22
        held = FLST_OLD[:at] + b"\x04" + FLST_OLD[at + 1:]
        ok, problems, _ = flst_check.validate_flst(held)
        check("no group patch: a list holding such an entry does not "
              "validate, and the patch is named",
              not ok and "zoom-zt2-group.patch" in " ".join(problems),
              repr(problems))
        return

    check("install returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%r" % (rc,))
    check("the file is byte-exact on the mock",
          mock.files.get("XXGAIN.ZD2") == odd)
    flst_installed = mock.files.get(fs.FLST_NAME)
    ok, problems, entries = flst_check.validate_flst(flst_installed)
    check("the effect list is valid after the install", ok, repr(problems))
    added, removed = flst_check.diff_entries(FLST_OLD, flst_installed)
    check("exactly one entry was added, in section 6 (the group byte), "
          "with the id's top byte still 7",
          not removed and len(added) == 1 and added[0][0] == 6
          and added[0][1] == "XXGAIN.ZD2" and added[0][3] == eid
          and (eid >> 24) == 7, repr(added))
    check("the list check counts it as an id/section difference, not a "
          "problem",
          [e[1] for e in flst_check.id_section_mismatches(entries)]
          == ["XXGAIN.ZD2"])

    sess.pcmode_on()
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = pedal_diy._execute(grammar, sess, "uninstall", path, eid, gname)
    check("uninstall returns EXIT_OK", rc == pedal_diy.EXIT_OK, "rc=%r" % (rc,))
    check("the files are gone and the list is byte-identical to before",
          "XXGAIN.ZD2" not in mock.files and "XXGAIN.ZIC" not in mock.files
          and mock.files.get(fs.FLST_NAME) == FLST_OLD)

    # the installer's own guard: a list edit that files the new entry in
    # any section but the header's group is refused before a write. The
    # stand-in below files by the id's top byte (7), as a clone without the
    # group patch would.
    class _FilesByIdTopByte(object):
        def add_effect_from_filename(self, data, filename):
            return grammar.add_effect(data, "XXGAIN.ZD2", "1.00", eid, True,
                                      (eid >> 24) & 0xFF)

    mock2 = mock_pedal.MockPedal(files={fs.FLST_NAME: FLST_OLD})
    sess2 = fs.FileSession(mock2)
    sess2.pcmode_on()
    out = io.StringIO()
    rc = None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            pedal_diy._compute_flst(_FilesByIdTopByte(), sess2, "install",
                                    path, eid, gname)
    except SystemExit as e:
        rc = e.code
    check("a new entry filed outside the header's section is refused "
          "(exit 2), the two sections named",
          rc == pedal_diy.EXIT_REFUSED
          and "sits in section 7" in out.getvalue()
          and "group byte is 6" in out.getvalue(),
          "rc=%r %s" % (rc, out.getvalue()[-300:]))
    check("that refusal wrote nothing",
          mock2.files.get(fs.FLST_NAME) == FLST_OLD
          and "XXGAIN.ZD2" not in mock2.files and not mock2.wedged())


def s42_target_gate_per_model():
    print("S42: the per-model check: the envelope accepts a target "
          "with bit 0x0080, 0x0200 or 0x0100 set, and an upload must have "
          "the bit every stock effect of the CONNECTED model has (0x0200 on "
          "an MS-80IR+, 0x0100 on an MS-200D+, 0x0080 on the MS-50G+, "
          "MS-60B+ and MS-70CDR+) and a "
          "group byte and group name that model gives the same meaning, "
          "refused before any file is sent; uninstall is never checked; "
          "--skip-model-check (first argument only) turns the target checks "
          "into warnings and nothing else, and a group the connected model "
          "does not have stays refused with it")
    import pedal_diy
    import pedal_common
    import model_groups
    union = 0
    for bit in pedal_diy.TARGET_MODEL_BIT.values():
        union |= bit
    check("TARGET_ANY_MODEL_BIT (0x%04x) is the union of the per-model bits "
          "(0x%04x)" % (pedal_diy.TARGET_ANY_MODEL_BIT, union),
          pedal_diy.TARGET_ANY_MODEL_BIT == union)
    check("the target table and the group table name the same models",
          set(k.lower() for k in pedal_diy.TARGET_MODEL_BIT)
          == set(model_groups.MODEL_GROUP_NAMES),
          "%r %r" % (sorted(pedal_diy.TARGET_MODEL_BIT),
                     sorted(model_groups.MODEL_GROUP_NAMES)))
    zd2_path = os.path.join(_ROOT, "effects", "gain", "build", "XXGAIN.ZD2")
    zic_path = os.path.splitext(zd2_path)[0] + ".ZIC"
    if not (os.path.exists(zd2_path) and os.path.exists(zic_path)):
        skip("no XXGAIN build artifacts - build the gain effect first to run "
             "this scenario")
        return
    with open(zd2_path, "rb") as f:
        good = f.read()
    with open(zic_path, "rb") as f:
        icon = f.read()
    skip_flag = pedal_diy.SKIP_MODEL_CHECK_FLAG

    for t in (0x0080, 0x0090, 0x00a0, 0x00b0, 0x0200, 0x0280, 0x0290,
              0x0300, 0x0100):
        errs = pedal_diy.check_envelope(_retarget(good, t))
        check("envelope: target 0x%04x passes" % t, errs == [], repr(errs))
    for t in (0x0010, 0x0040, 0x0001):
        errs = pedal_diy.check_envelope(_retarget(good, t))
        check("envelope: target 0x%04x is flagged (and only that)" % t,
              len(errs) == 1 and errs[0].startswith("target ")
              and "0x0080" in errs[0] and "0x0200" in errs[0]
              and "0x0100" in errs[0], repr(errs))
        errs = pedal_diy.check_envelope(_retarget(good, t),
                                        check_target=False)
        check("envelope, check_target=False: target 0x%04x passes" % t,
              errs == [], repr(errs))
    bad4 = bytearray(good)
    bad4[4:8] = (121).to_bytes(4, "little")
    errs = pedal_diy.check_envelope(_retarget(bytes(bad4), 0x0010),
                                    check_target=False)
    check("envelope, check_target=False: header @4 = 121 still fails",
          len(errs) == 1 and errs[0].startswith("header @4"), repr(errs))

    ok, no = True, False
    for t, model, allowed in (
            (0x0090, "MS-70CDR+", ok), (0x0090, "MS-50G+", ok),
            (0x00a0, "MS-60B+", ok), (0x0290, "MS-70CDR+", ok),
            (0x0290, "MS-80IR+", ok), (0x0200, "MS-80IR+", ok),
            (0x0090, "ms-80ir+", no), (0x0090, "MS-80IR+", no),
            (0x0200, "MS-70CDR+", no), (0x0200, "MS-50G+", no),
            (0x0200, "MS-60B+", no), (0x0100, "MS-200D+", ok),
            (0x0100, "ms-200d+", ok), (0x0090, "MS-200D+", no),
            (0x0290, "MS-200D+", no), (0x0100, "MS-70CDR+", no),
            (0x0100, "MS-60B+", no), (0x0100, "MS-80IR+", no),
            (0x0090, "MS-90LP+", no), (0x0090, None, no)):
        errs = pedal_diy.check_target_for_model(_retarget(good, t), model)
        check("target 0x%04x on %s: %s" % (t, model,
                                           "allowed" if allowed else "REFUSED"),
              (errs == []) == allowed and len(errs) <= 1, repr(errs))

    # the group half: a file goes on every model where its group byte and
    # group name mean the same thing, and nowhere else. These are the files
    # the builder makes for each model (target, group, name).
    gain70 = good                                         # 0x0090 7 SFX
    gain60 = _regroup(_retarget(good, 0x00a0), 9, "SFX")  # MS-60B+ build
    gain80 = _regroup(_retarget(good, 0x0290), 6, "TOOL")  # MS-80IR+ build
    gain200 = _regroup(_retarget(good, 0x0100), 6, "TOOL")  # MS-200D+ build
    drive = _regroup(good, 3, "DRIVE")       # both guitar pedals
    check("the gain build is group 7 'SFX' (what the cases below assume)",
          good[95] == 7 and good[111:115] == b"SFX\x00", repr(good[95:122]))
    for label, data, model, allowed in (
            ("the gain build", gain70, "MS-70CDR+", ok),
            ("the gain build", gain70, "MS-50G+", ok),
            ("the gain build (7 is PITCH SHIFT there)", gain70, "MS-60B+", no),
            ("the gain build (no group 7)", gain70, "MS-80IR+", no),
            ("the MS-60B+ build", gain60, "MS-60B+", ok),
            ("the MS-60B+ build (9 is REVERB there)", gain60, "MS-70CDR+",
             no),
            ("the MS-60B+ build (9 is REVERB there)", gain60, "MS-50G+", no),
            ("the MS-80IR+ build", gain80, "MS-80IR+", ok),
            ("the MS-80IR+ build (6 is MODULATION there)", gain80,
             "MS-70CDR+", no),
            ("the MS-80IR+ build (6 is MODULATION there)", gain80,
             "MS-50G+", no),
            ("a DRIVE build", drive, "MS-50G+", ok),
            ("a DRIVE build", drive, "MS-70CDR+", ok),
            ("group 6 named SFX", _regroup(good, 6, "SFX"), "MS-70CDR+", no),
            ("the gain build (no group 7, no bit 0x0100)", gain70,
             "MS-200D+", no),
            ("the MS-200D+ build", gain200, "MS-200D+", ok),
            ("an MS-200D+ PREAMP build",
             _regroup(_retarget(good, 0x0100), 5, "PREAMP"), "MS-200D+", ok),
            ("an MS-200D+ file in the engine group 29",
             _regroup(_retarget(good, 0x0100), 29, "DRIVE"), "MS-200D+", no),
            ("the MS-200D+ build (TOOL there too, but no bit 0x0200)",
             gain200, "MS-80IR+", no),
            ("the MS-200D+ build (6 is MODULATION there)", gain200,
             "MS-70CDR+", no),
            ("the MS-80IR+ build (TOOL there too, but no bit 0x0100)",
             gain80, "MS-200D+", no),
            ("the gain build", gain70, None, no)):
        errs = pedal_diy.check_model_fit(data, model)
        check("model fit: %s on %s: %s" % (label, model,
                                           "allowed" if allowed else "REFUSED"),
              (errs == []) == allowed, repr(errs))

    # staged copies under the build's own name, with its icon
    paths = {}
    for key, data in ((0x0090, good), (0x0200, _retarget(good, 0x0200)),
                      (0x0100, _retarget(good, 0x0100)),
                      (0x0010, _retarget(good, 0x0010)),
                      ("gain80", gain80),
                      ("gain80-0200", _regroup(_retarget(good, 0x0200), 6,
                                               "TOOL")),
                      ("gain200", gain200),
                      ("tool-0090", _regroup(good, 6, "TOOL"))):
        d = tempfile.mkdtemp(prefix="tgtgate")
        paths[key] = os.path.join(d, "XXGAIN.ZD2")
        with open(paths[key], "wb") as f:
            f.write(data)
        with open(os.path.join(d, "XXGAIN.ZIC"), "wb") as f:
            f.write(icon)

    def _what(key):
        return {"gain80": "0x0290 TOOL", "gain80-0200": "0x0200 TOOL",
                "gain200": "0x0100 TOOL",
                "tool-0090": "0x0090 TOOL"}.get(key) or "0x%04x" % key

    # _autosave_off runs the check with the model the pedal gave, and
    # leaves editor mode whether it passes or refuses
    ident = {"name": None}
    events = []
    saved = (pedal_common.assert_autosave_off, pedal_common.editor_off)
    pedal_common.assert_autosave_off = lambda pedal, **k: {
        "name": ident["name"], "version": "1.00"}
    pedal_common.editor_off = lambda pedal: events.append("editor-off")
    try:
        for model, t, skip_mc, allowed in (
                ("MS-80IR+", 0x0090, False, no),
                ("MS-80IR+", "gain80-0200", False, ok),
                ("MS-80IR+", "gain80", False, ok),
                ("MS-70CDR+", 0x0200, False, no),
                ("MS-70CDR+", "gain80", False, no),
                ("MS-70CDR+", 0x0090, False, ok),
                ("MS-80IR+", 0x0090, True, no),      # no group 7 there
                ("MS-80IR+", "tool-0090", True, ok),
                ("MS-70CDR+", "gain80", True, ok),
                ("MS-200D+", 0x0090, True, no),      # no group 7 there
                ("MS-200D+", "gain80", True, ok),
                ("MS-200D+", "gain200", False, ok),
                ("MS-200D+", 0x0090, False, no),
                ("MS-200D+", "gain80", False, no),
                ("MS-80IR+", "gain200", False, no)):
            ident["name"] = model
            del events[:]
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(out):
                    pedal_diy._autosave_off(
                        object(), model_check=pedal_diy.target_gate(
                            paths[t], skip=skip_mc))
                how = "returned"
            except SystemExit as e:
                how = "exit %r" % (e.code,)
            want = "returned" if allowed else "exit %r" % pedal_diy.EXIT_REFUSED
            text = out.getvalue()
            check("_autosave_off on a mocked %s, file %s%s: %s, editor "
                  "mode left" % (model, _what(t), ", skip" if skip_mc else "",
                                 want),
                  how == want and events == ["editor-off"],
                  "%s %r %s" % (how, events, text[-200:]))
            if not allowed:
                check("  the refusal names %s and SAFETY.md" % skip_flag,
                      skip_flag in text and "SAFETY.md" in text, text[-300:])
            check("  the AUTO SAVE menu line %s on a %s" % (
                      "is printed" if model == "MS-200D+" else "is not printed",
                      model),
                  ("AUTO SAVE" in text) == (model == "MS-200D+"), text[-300:])
            if skip_mc and allowed:
                check("  with the skip it printed a WARNING",
                      "WARNING" in text, text[-300:])
            if skip_mc and not allowed:
                check("  the refusal says the flag does not cover a group the "
                      "model does not have",
                      "does not cover a group" in text, text[-300:])

        # end to end against the mock pedal: a refused install sends no
        # file and leaves the effect list alone
        class _FakePedal(zoomzt2.zoomzt2):
            def __init__(self, mock):
                self.inport, self.outport = mock.as_mido_ports()

            def is_connected(self):
                return True

            def disconnect(self):
                pass

        saved_connect = pedal_diy._connect
        try:
            for model, t, skip_mc, allowed in (
                    ("MS-80IR+", 0x0090, False, no),
                    ("MS-70CDR+", 0x0200, False, no),
                    ("MS-70CDR+", "gain80", False, no),
                    ("MS-80IR+", "gain80-0200", False, ok),
                    ("MS-80IR+", "gain80", False, ok),
                    ("MS-80IR+", 0x0090, True, no),
                    ("MS-80IR+", "tool-0090", True, ok),
                    ("MS-200D+", "gain200", False, ok),
                    ("MS-200D+", 0x0090, False, no),
                    ("MS-200D+", 0x0090, True, no),
                    ("MS-200D+", "gain80", False, no)):
                ident["name"] = model
                # the list carries a stock entry in the file's own group
                _, eid, name, _ = pedal_diy.classify(paths[t])
                flst = make_flst([("STOCKX.ZD2", "1.00",
                                   (eid & 0xFF000000) | 1)])
                mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst})
                pedal_diy._connect = lambda *a, **k: _FakePedal(mock)
                out = io.StringIO()
                try:
                    with contextlib.redirect_stdout(out), \
                            contextlib.redirect_stderr(out):
                        rc = pedal_diy._run_transfer(
                            "install", paths[t], eid, name,
                            skip_model_check=skip_mc)
                    how = ("returned", rc)
                except SystemExit as e:
                    how = ("exit", e.code)
                label = "install of a %s file on a mocked %s%s" % (
                    _what(t), model, " with the skip" if skip_mc else "")
                if allowed:
                    check("%s: exit 0, the file on the mock" % label,
                          how == ("returned", pedal_diy.EXIT_OK)
                          and "XXGAIN.ZD2" in mock.files,
                          "%r %s" % (how, out.getvalue()[-300:]))
                else:
                    check("%s: REFUSED (exit 2), the mock untouched" % label,
                          how == ("exit", pedal_diy.EXIT_REFUSED)
                          and "XXGAIN.ZD2" not in mock.files
                          and mock.files.get(fs.FLST_NAME) == flst
                          and not mock.wedged(),
                          "%r %s" % (how, out.getvalue()[-300:]))

            # an MS-200D+ list ends with group 29 (the six CMNDRV files):
            # the install adds to the end of section 6, and section 29 stays
            ident["name"] = "MS-200D+"
            _, eid, name, _ = pedal_diy.classify(paths["gain200"])
            flst = make_flst([("NGATE.ZD2", "1.00", 0x06000001),
                              ("CMNDRV0.ZD2", "1.00", 0x1D000E00)])
            mock = mock_pedal.MockPedal(files={fs.FLST_NAME: flst})
            pedal_diy._connect = lambda *a, **k: _FakePedal(mock)
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(out):
                    rc = pedal_diy._run_transfer("install", paths["gain200"],
                                                 eid, name)
            except SystemExit as e:
                rc = ("exit", e.code)
            secs = []
            if fs.FLST_NAME in mock.files:
                for g in zoomzt2.ZT2.parse(mock.files[fs.FLST_NAME])[1]:
                    gid = g["group"]
                    gid = gid.int if hasattr(gid, "int") else int(gid)
                    secs.append((gid, [e["effect"] for e in g["effects"]]))
            check("install of the MS-200D+ build on a mocked MS-200D+ list "
                  "that ends with group 29: exit 0, XXGAIN.ZD2 at the end of "
                  "section 6, section 29 as it was",
                  rc == pedal_diy.EXIT_OK and secs == [
                      (6, ["NGATE.ZD2", "XXGAIN.ZD2"]),
                      (29, ["CMNDRV0.ZD2"])],
                  "%r %r %s" % (rc, secs, out.getvalue()[-300:]))
        finally:
            pedal_diy._connect = saved_connect
    finally:
        pedal_common.assert_autosave_off, pedal_common.editor_off = saved

    # uninstall gets no model check
    _, eid, name, _ = pedal_diy.classify(paths[0x0090])
    seen = []
    saved_fns = (pedal_diy._connect, pedal_diy._autosave_off, fs.MidoTransport)

    class _Unconnected:
        inport = outport = None

        def is_connected(self):
            return False

    def stop_after(pedal, expect_model=None, patch_scan=None, **kw):
        seen.append(kw.get("model_check"))
        raise _PedalReached("stop before PC mode")
    pedal_diy._connect = lambda *a, **k: _Unconnected()
    pedal_diy._autosave_off = stop_after
    fs.MidoTransport = lambda inport, outport: None
    try:
        for op in ("install", "writetest", "uninstall"):
            del seen[:]
            try:
                pedal_diy._run_transfer(op, paths[0x0090], eid, name)
            except _PedalReached:
                pass
            gated = op != "uninstall"
            check("_run_transfer %s %s the model check" % (
                      op, "runs" if gated else "does NOT run"),
                  len(seen) == 1 and (seen[0] is not None) == gated,
                  repr(seen))
    finally:
        (pedal_diy._connect, pedal_diy._autosave_off,
         fs.MidoTransport) = saved_fns

    # the command line: with --expect-model a dry run gives the verdict
    for model, t, allowed in (("MS-80IR+", 0x0090, no),
                              ("MS-80IR+", "gain80-0200", ok),
                              ("MS-70CDR+", 0x0200, no),
                              ("MS-70CDR+", "gain80", no),
                              ("MS-200D+", "gain200", ok),
                              ("MS-200D+", 0x0090, no),
                              ("MS-200D+", "gain80", no)):
        how, val, calls, text = _main(["install", paths[t], "--expect-model",
                                       model, "--dry-run"])
        want = ("returned", pedal_diy.EXIT_OK) if allowed \
            else ("exit", pedal_diy.EXIT_REFUSED)
        check("install --dry-run --expect-model %s, file %s: %s, no "
              "pedal" % (model, _what(t), "OK" if allowed else "REFUSED"),
              (how, val) == want and not calls, "%s %r" % (how, val))
    how, val, calls, text = _main([skip_flag, "install", paths["tool-0090"],
                                   "--expect-model", "MS-80IR+", "--dry-run"])
    check("%s install --dry-run --expect-model MS-80IR+, target 0x0090 in "
          "TOOL: OK with a WARNING, no pedal" % skip_flag,
          (how, val) == ("returned", pedal_diy.EXIT_OK) and not calls
          and "WARNING" in text, "%s %r %s" % (how, val, text[-300:]))
    with open(pedal_diy.LOGFILE) as f:
        logged = f.read()
    check("  it is logged SKIP-MODEL-CHECK", "SKIP-MODEL-CHECK" in logged,
          logged[-200:])
    how, val, calls, text = _main([skip_flag, "install", paths[0x0090],
                                   "--expect-model", "MS-80IR+", "--dry-run"])
    check("%s install --dry-run --expect-model MS-80IR+, a file in group 7 "
          "(no such group there): REFUSED, no pedal" % skip_flag,
          (how, val) == ("exit", pedal_diy.EXIT_REFUSED) and not calls
          and "does not cover a group" in text,
          "%s %r %s" % (how, val, text[-300:]))
    how, val, calls, text = _main([skip_flag, "--free-margin-kb", "64",
                                   "install", paths[0x0090], "--dry-run"])
    check("%s before --free-margin-kb 64: OK, no pedal" % skip_flag,
          (how, val) == ("returned", pedal_diy.EXIT_OK) and not calls,
          "%s %r %s" % (how, val, text[-300:]))
    for argv, label in (
            (["install", paths[0x0090], skip_flag, "--dry-run"],
             "after the file"),
            (["--free-margin-kb", "64", skip_flag, "install", paths[0x0090],
              "--dry-run"], "after --free-margin-kb"),
            ([skip_flag, "uninstall", paths[0x0090], "--dry-run"],
             "on uninstall"),
            ([skip_flag, "classify", paths[0x0090]], "on classify"),
            ([skip_flag, "rescue"], "on rescue"),
            ([skip_flag], "alone")):
        how, val, calls, text = _main(argv)
        check("%s %s: REFUSED (exit 2), no pedal" % (skip_flag, label),
              (how, val) == ("exit", pedal_diy.EXIT_REFUSED) and not calls,
              "%s %r %s" % (how, val, text[-300:]))
    how, val, calls, text = _main(["install", paths[0x0010], "--dry-run"])
    check("install --dry-run, target 0x0010: REFUSED, the message names %s "
          "and SAFETY.md" % skip_flag,
          (how, val) == ("exit", pedal_diy.EXIT_REFUSED) and not calls
          and skip_flag in text and "SAFETY.md" in text,
          "%s %r %s" % (how, val, text[-300:]))
    how, val, calls, text = _main([skip_flag, "install", paths[0x0010],
                                   "--dry-run"])
    check("%s install --dry-run, target 0x0010: OK, no pedal" % skip_flag,
          (how, val) == ("returned", pedal_diy.EXIT_OK) and not calls,
          "%s %r %s" % (how, val, text[-300:]))
    how, val, calls, text = _main(["install", paths["gain200"], "--dry-run"])
    check("install --dry-run, the MS-200D+ build (0x0100 TOOL), no "
          "--expect-model: OK, no "
          "pedal", (how, val) == ("returned", pedal_diy.EXIT_OK) and not calls,
          "%s %r %s" % (how, val, text[-300:]))


def s36_free_margin_override():
    print("S36: the free-space margin OVERRIDE holds the floor "
          "UPLOAD_MARGIN_FLOOR (%d bytes) and is honoured both ways"
          % fs.UPLOAD_MARGIN_FLOOR)
    check("the floor is 32 KB and below the default margin",
          fs.UPLOAD_MARGIN_FLOOR == 32 * 1024
          and fs.UPLOAD_MARGIN_FLOOR < fs.UPLOAD_MARGIN)
    need = sum(fs.alloc_size(len(d)) for _, d in INSTALL_FILES)

    def asked_disk_usage(r):
        return any(len(p) > 4 and p[3] == 0x60 and p[4] == fs.SUB_DISK_USAGE
                   for p in r.mock.rx_log)

    # below the floor: refused BEFORE the disk-usage query, nothing written
    r = Run(disk_available=need + fs.UPLOAD_MARGIN)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW,
                margin=fs.UPLOAD_MARGIN_FLOOR - 1)
    check("install: a margin one byte below the floor is a clean abort",
          outcome == "aborted")
    check("install: the refusal names the floor",
          "below the floor" in getattr(r, "message", ""))
    check("install: the disk-usage query was never sent",
          not asked_disk_usage(r))
    check("install: nothing was written", not wrote_anything(r))
    check("install: effect list untouched", r.flst_is(FLST_OLD))

    # at the floor: allows what the default margin refuses
    r = Run(disk_available=need + fs.UPLOAD_MARGIN_FLOOR)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW)
    check("install: the DEFAULT margin refuses need + 32 KB",
          outcome == "aborted")
    r = Run(disk_available=need + fs.UPLOAD_MARGIN_FLOOR)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW,
                margin=fs.UPLOAD_MARGIN_FLOOR)
    check("install: the floor margin allows exactly need + 32 KB",
          outcome == "success")
    check("install: the log says the margin was overridden",
          any("OVERRIDDEN from the default" in l for l in r.lines))
    check("install: ZD2 stored byte-exact",
          r.mock.files.get("GAIN.ZD2") == ZD2_BYTES)

    # raised: refuses what the default allows
    r = Run(disk_available=need + fs.UPLOAD_MARGIN)
    outcome = r(fs.install_effect, INSTALL_FILES, FLST_OLD, FLST_NEW,
                margin=2 * fs.UPLOAD_MARGIN)
    check("install: a raised margin refuses what the default allows",
          outcome == "aborted")
    check("install: nothing was written", not wrote_anything(r))

    # the write test honours the same override
    need1 = fs.alloc_size(len(ZD2_BYTES))
    r = Run(disk_available=need1 + fs.UPLOAD_MARGIN_FLOOR)
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD,
                margin=fs.UPLOAD_MARGIN_FLOOR)
    check("writetest: the floor margin allows exactly need + 32 KB",
          outcome == "success")
    r = Run(disk_available=need1 + fs.UPLOAD_MARGIN)
    outcome = r(fs.writetest_effect, "GAIN.ZD2", ZD2_BYTES, FLST_OLD,
                margin=fs.UPLOAD_MARGIN_FLOOR - 1)
    check("writetest: below the floor is a clean abort", outcome == "aborted")
    check("writetest: nothing was written", not wrote_anything(r))

    # pedal_diy refuses a too-low flag before ANY pedal contact
    import pedal_diy
    how, code, calls, out = _main([pedal_diy.FREE_MARGIN_FLAG, "31",
                                   "install", "/nonexistent/XXNONE.ZD2"])
    # each of these is a PRE-CONTACT refusal, so the exit code must be the
    # documented 2 (EXIT_REFUSED), never 1 (classify refused), for scripts
    check("pedal_diy: --free-margin-kb 31 exits before touching the file "
          "or the pedal", how == "exit" and not calls
          and "below the floor" in out)
    check("pedal_diy: --free-margin-kb 31 exits with code 2 (refused "
          "before touching the pedal)", code == pedal_diy.EXIT_REFUSED)
    how, code, calls, out = _main([pedal_diy.FREE_MARGIN_FLAG, "abc",
                                   "install", "/nonexistent/XXNONE.ZD2"])
    check("pedal_diy: a non-numeric value is refused, exit code 2",
          how == "exit" and not calls and "whole number" in out
          and code == pedal_diy.EXIT_REFUSED)
    how, code, calls, out = _main([pedal_diy.FREE_MARGIN_FLAG, "64",
                                   "uninstall", "/nonexistent/XXNONE.ZD2"])
    check("pedal_diy: the flag is refused for uninstall, exit code 2",
          how == "exit" and not calls and "only to install" in out
          and code == pedal_diy.EXIT_REFUSED)


def s44_safe_connect_gates():
    """safe_connect.py: a device outside the MS Plus effect pedals gets
    nothing but the identity request; no autosave ACK exits 3."""
    print("S44: safe_connect refuses a non-MS-Plus device and exits 3 "
          "without an autosave ACK")
    import mido
    import pedal_common
    import safe_connect

    def ident(model):
        return [0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, model, 0x00,
                ord("1"), ord("."), ord("2"), ord("0")]

    def ack(v):
        return [0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x64, 0x0F, v, 0x00]

    class FakePorts(object):
        name = "ZOOM MS Plus Series MIDI 1"

        def __init__(self, model, autosave_ack):
            self.model, self.autosave_ack = model, autosave_ack
            self.sent, self.queue = [], []

        def send(self, msg):
            d = list(msg.data)
            self.sent.append(d)
            if d == list(pedal_common.IDENTITY_REQUEST):
                self.queue.append(ident(self.model))
            elif d == list(safe_connect.AUTOSAVE_OFF):
                if self.autosave_ack is not None:
                    self.queue.append(ack(self.autosave_ack))
            elif d == list(safe_connect.CURRENT_PATCH_REQ):
                self.queue.append([0x52, 0x00, 0x6E, 0x64, 0x12, 0, 0, 0])
            elif d in (list(safe_connect.EDITOR_ON),
                       list(safe_connect.EDITOR_OFF)):
                self.queue.append([0x52, 0x00, 0x6E, 0x00])

        def poll(self):
            if self.queue:
                return mido.Message("sysex", data=self.queue.pop(0))
            return None

    pins = []

    def fake_resolve(port, expect_model):
        # the pin's own checks are pedal_common's selftest; here only
        # whether safe_connect hands the pin on, and refuses a bad one
        if port != FakePorts.name:
            raise pedal_common.PortPinError("--port %r is not listed" % port)
        return port, port

    def fake_connect(pedal, port=None, expect_model=None):
        pins.append((port, expect_model))
        return True

    def run(model, autosave_ack, extra=()):
        ports = FakePorts(model, autosave_ack)
        del pins[:]

        class FakePedal(object):
            def __init__(self):
                self.inport = self.outport = ports

            def connect(self):
                return True

            def disconnect(self):
                pass

            def unpack(self, data):
                return bytes(data)

        saved = (safe_connect.zoomzt2.zoomzt2,
                 pedal_common.assert_single_pedal_port,
                 pedal_common.resolve_pedal_ports,
                 pedal_common.connect_pedal, sys.argv)
        out = io.StringIO()
        tmp = tempfile.mkdtemp(prefix="sc_selftest_")
        try:
            safe_connect.zoomzt2.zoomzt2 = FakePedal
            pedal_common.assert_single_pedal_port = lambda *a, **k: None
            pedal_common.resolve_pedal_ports = fake_resolve
            pedal_common.connect_pedal = fake_connect
            sys.argv = ["safe_connect.py", tmp] + list(extra)
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                try:
                    how = ("returned", safe_connect.main())
                except SystemExit as e:
                    how = ("exit", e.code)
        finally:
            (safe_connect.zoomzt2.zoomzt2,
             pedal_common.assert_single_pedal_port,
             pedal_common.resolve_pedal_ports,
             pedal_common.connect_pedal, sys.argv) = saved
        return how, ports.sent, out.getvalue()

    idreq = list(pedal_common.IDENTITY_REQUEST)
    how, sent, text = run(0x1C, 0)                       # G2/G2X FOUR
    check("a G2/G2X FOUR is refused (exit 2) after the identity request "
          "alone", how == ("exit", 2) and sent == [idreq],
          "%r %r %s" % (how, sent, text[-200:]))
    how, sent, text = run(0x26, None)                    # MS-70CDR+, no ACK
    check("no autosave ACK: exit 3, editor mode left, no patch read",
          how == ("returned", safe_connect.EXIT_AUTOSAVE_UNCONFIRMED)
          and sent[-1] == list(safe_connect.EDITOR_OFF)
          and list(safe_connect.CURRENT_PATCH_REQ) not in sent,
          "%r %s" % (how, text[-200:]))
    how, sent, text = run(0x26, 1)                       # ACK says ON
    check("an ACK reporting autosave ON exits non-zero",
          how[0] == "exit" and how[1] not in (0, None), "%r" % (how,))
    how, sent, text = run(0x26, 0)                       # the healthy open
    check("a confirmed ACK on an MS-70CDR+: exit 0, no AUTO SAVE menu line",
          how == ("returned", 0) and "CONFIRMED" in text
          and "AUTO SAVE" not in text, "%r %s" % (how, text[-200:]))
    how, sent, text = run(0x25, 0)                       # MS-200D+
    check("a confirmed ACK on an MS-200D+: exit 0, the AUTO SAVE menu line",
          how == ("returned", 0) and "AUTO SAVE" in text,
          "%r %s" % (how, text[-200:]))

    # --port and --expect-model (PIN_OPTIONS), as in backup_pedal/pedal_diy
    check("safe_connect declares PIN_OPTIONS",
          safe_connect.PIN_OPTIONS == ("--port", "--expect-model"))
    P = FakePorts.name
    how, sent, text = run(0x25, 0, ["--port", P])
    check("--port without --expect-model: exit 2, nothing sent",
          how == ("returned", 2) and sent == [] and not pins,
          "%r %r %s" % (how, sent, text[-200:]))
    how, sent, text = run(0x25, 0, ["--expect-model", "MS-1"])
    check("an unknown --expect-model: exit 2, nothing sent",
          how == ("returned", 2) and sent == [], "%r %r" % (how, sent))
    how, sent, text = run(0x25, 0, ["--port", "ZOOM MS Plus Series MIDI 9",
                                    "--expect-model", "MS-200D+"])
    check("a --port the pin refuses: refused, nothing opened or sent",
          how[0] == "exit" and how[1] not in (0, None) and sent == []
          and not pins, "%r %r %s" % (how, sent, text[-200:]))
    how, sent, text = run(0x25, 0, ["--port", P, "--expect-model", "MS-200D+"])
    check("--port P --expect-model MS-200D+ on an MS-200D+: the pin is "
          "handed on, exit 0",
          how == ("returned", 0) and pins == [(P, "MS-200D+")]
          and "CONFIRMED" in text, "%r %r %s" % (how, pins, text[-200:]))
    how, sent, text = run(0x25, 0, ["--expect-model", "MS-70CDR+"])
    check("--expect-model MS-70CDR+ on an MS-200D+: refused after the "
          "identity request alone",
          how[0] == "exit" and how[1] not in (0, None) and sent == [idreq],
          "%r %r %s" % (how, sent, text[-200:]))
    how, sent, text = run(0x26, 0, ["--help"])
    check("a dash-prefixed output dir is never taken: usage, exit 2, "
          "nothing sent",
          how == ("returned", 2) and sent == [], "%r %r" % (how, sent))

    # --skip-model-check: an MS Plus family model outside the five goes
    # ahead with a warning; the flag goes first; another device stays refused
    flag = safe_connect.SKIP_MODEL_CHECK_FLAG
    how, sent, text = run(0x1C, 0, [])
    check("without the flag a G2/G2X FOUR is refused and the refusal names "
          "the flag", how == ("exit", 2) and flag in text,
          "%r %s" % (how, text[-200:]))

    # run() puts the output dir first, so the flag-first forms get their own
    # call with the argv built by hand
    tmp2 = tempfile.mkdtemp(prefix="sc_selftest_")
    ports = FakePorts(0x1C, 0)

    class FakePedal2(object):
        def __init__(self):
            self.inport = self.outport = ports

        def connect(self):
            return True

        def disconnect(self):
            pass

        def unpack(self, data):
            return bytes(data)

    def call_main(argv, fake_pedal):
        saved = (safe_connect.zoomzt2.zoomzt2,
                 pedal_common.assert_single_pedal_port,
                 pedal_common.connect_pedal, sys.argv)
        out = io.StringIO()
        try:
            safe_connect.zoomzt2.zoomzt2 = fake_pedal
            pedal_common.assert_single_pedal_port = lambda *a, **k: None
            pedal_common.connect_pedal = fake_connect
            sys.argv = ["safe_connect.py"] + argv
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                try:
                    how = ("returned", safe_connect.main())
                except SystemExit as e:
                    how = ("exit", e.code)
        finally:
            (safe_connect.zoomzt2.zoomzt2,
             pedal_common.assert_single_pedal_port,
             pedal_common.connect_pedal, sys.argv) = saved
        return how, out.getvalue()

    how, text = call_main([flag, tmp2], FakePedal2)
    check("--skip-model-check first on a G2/G2X FOUR: a warning, exit 0",
          how == ("returned", 0) and ("WARNING (%s)" % flag) in text
          and list(safe_connect.AUTOSAVE_OFF) in ports.sent,
          "%r %s" % (how, text[-300:]))
    ports = FakePorts(0x1C, 0)
    how, text = call_main([tmp2, flag], FakePedal2)
    check("--skip-model-check after the output dir: refused, nothing sent",
          how == ("returned", 2) and ports.sent == [],
          "%r %r %s" % (how, ports.sent, text[-200:]))
    ports = FakePorts(0x0, 0)        # its identity is rewritten to family 0x58
    saved_parse = pedal_common.parse_identity_reply

    def classic_reply(b):
        info = saved_parse(b)
        if info is not None:
            info = dict(info, family=0x0058, name="MS-50G")
        return info
    pedal_common.parse_identity_reply = classic_reply
    try:
        how, text = call_main([flag, tmp2], FakePedal2)
    finally:
        pedal_common.parse_identity_reply = saved_parse
    check("--skip-model-check on a classic MS-50G (another family): still "
          "refused after the identity request alone",
          how == ("exit", 2) and ports.sent == [idreq],
          "%r %r %s" % (how, ports.sent, text[-200:]))
    ports = FakePorts(0x0, 0)
    pedal_common.parse_identity_reply = classic_reply
    try:
        how, text = call_main([tmp2], FakePedal2)
    finally:
        pedal_common.parse_identity_reply = saved_parse
    check("a classic MS-50G without the flag: refused, and the refusal does "
          "not suggest the flag, which cannot help there",
          how == ("exit", 2) and flag not in text,
          "%r %s" % (how, text[-200:]))


def main():
    print(__doc__.split("\n")[0])
    print()
    real_log, log_before = isolate_pedal_diy_log()
    print("operation log redirected to a throwaway file for this run; "
          "%s is left untouched\n" % os.path.basename(real_log))
    for scenario in (s1_codecs, s2_happy_install, s3_already_present,
                     s4_single_lost_reply, s5_dead_mid_upload,
                     s6_mute_mid_upload, s7_dead_in_flst_window,
                     s8_flst_retry_recovers, s9_storage_corruption,
                     s10_download_crc_error, s11_disk_full,
                     s12_happy_uninstall, s13_uninstall_delete_fails,
                     s14_flst_window_never_entered_lightly,
                     s15_no_change_no_window,
                     s16_pedal_diy_wrapper_end_to_end,
                     s17_nonzero_write_status_tolerated,
                     s18_native_size_flst, s19_pedal_diy_native_size,
                     s20_writetest_happy, s21_writetest_failures,
                     s22_pedal_diy_writetest,
                     s23_rescue_recovers_a_wedged_session,
                     s24_envelope_gate_refuses_bad_container,
                     s25_rescue_remove_orphan,
                     s26_resident_collision_gate,
                     s28_upload_margin,
                     s36_free_margin_override,
                     s37_expect_model_and_free_space_line,
                     s38_load_limit_gate,
                     s39_rescue_which_pedal_guard,
                     s40_refusal_and_safe_abort_leave_pcmode,
                     s41_uninstall_patch_scan,
                     s42_target_gate_per_model,
                     s43_group_differs_from_id,
                     s44_safe_connect_gates):
        scenario()
        print()

    print("S27: this suite left the real operation log alone")
    check("tools-pedal/pedal_diy.log unchanged by the whole run",
          log_fingerprint(real_log) == log_before,
          "mock runs must never appear in the record of what touched a "
          "real pedal")
    print()

    if FAILED:
        print("selftest: FAIL - %d check(s) failed:" % len(FAILED))
        for f in FAILED:
            print("  - %s" % f)
        return 1
    note = ""
    if SKIPPED:
        note = (" (%d scenario(s) SKIPPED - build the gain effect and "
                "re-run for the full suite)" % len(SKIPPED))
    print("selftest: PASS%s - every failure mode ends in a verified-safe "
          "abort or an explicit TRANSFER UNRESOLVED banner; no hangs, no silent "
          "corruption, no false success." % note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
