#!/usr/bin/env python3
"""Session opener for an MS Plus pedal (SAFETY.md invariant 1): the
MS-50G+, MS-60B+, MS-70CDR+, MS-80IR+ or MS-200D+.

Does, in order:
  1. Connect to the pedal over USB-MIDI (port prefix "ZOOM MS Plus Series").
  2. MIDI Universal Identity Request -> records the reply (firmware version).
     Any other device is refused here, before anything else is sent.
  3. Editor mode on -> send autosave OFF SysEx -> editor mode off. No ACK
     with autosave = 0 -> exit code 3.
  4. Download the current patch (edit buffer) and save it, printing the
     printable strings found in it so the effects in use can be reviewed.

Fail-closed: every expected reply has a timeout; on timeout the script
prints state and exits nonzero. It never retries. With more than one MS Plus
pedal connected it refuses before it opens any port, unless `--port` names
the pedal's port exactly. `--port` is refused without `--expect-model`, and
`--expect-model MODEL` refuses any other model.

`--skip-model-check`, as the FIRST argument, lets a pedal of the MS Plus
family that is not one of the five (the G2/G2X FOUR, B2 FOUR, GCE-3 or
MS-90LP+) go ahead with a warning; these tools have not been used on those
models (SAFETY.md, "Installing on an untested model"). Any other device is
still refused.

Usage:
  .venv/bin/python3 tools-pedal/safe_connect.py --skip-model-check <output-dir>
  .venv/bin/python3 tools-pedal/safe_connect.py <output-dir>
  .venv/bin/python3 tools-pedal/safe_connect.py <output-dir> --expect-model MS-70CDR+
  .venv/bin/python3 tools-pedal/safe_connect.py <output-dir> --port "<exact port name>" --expect-model MS-70CDR+

Writes <output-dir>/CURRENT.ZPTC and <output-dir>/identity.txt.
Pedal-touching: it reads identity and the current patch, and sets autosave OFF.
"""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "zoom-zt2"))

import binascii  # noqa: E402
import mido  # noqa: E402
import zoomzt2  # noqa: E402
import pedal_common  # noqa: E402

# Autosave OFF: F0 52 00 6E 64 20 00 64 0F <00=off/01=on> 00 00 00 00 F7
# An earlier form (64 03 00 0A 0F ...) does NOT turn autosave off on the
# MS-70CDR+ (fw 1.20), hardware-verified: autosave stayed ON in the menu. The
# bytes above are the working command for the MS+ series (from the zoom-explorer
# SysEx table, "64 20 00 64 0F <auto-save>").
AUTOSAVE_OFF = [0x52, 0x00, 0x6E, 0x64, 0x20, 0x00, 0x64, 0x0F,
                0x00, 0x00, 0x00, 0x00, 0x00]
IDENTITY_REQUEST = [0x7E, 0x7F, 0x06, 0x01]
EDITOR_ON = [0x52, 0x00, 0x6E, 0x50]
EDITOR_OFF = [0x52, 0x00, 0x6E, 0x51]
CURRENT_PATCH_REQ = [0x52, 0x00, 0x6E, 0x64, 0x13]

# The MS Plus effect pedals these tools are written for. Another device in
# the identity table (a G-series pedal answers on a "ZOOM G" port) is named
# and refused before anything but the identity request is sent.
MS_PLUS_PEDALS = ("MS-50G+", "MS-60B+", "MS-70CDR+", "MS-80IR+", "MS-200D+")
EXIT_AUTOSAVE_UNCONFIRMED = 3
# --skip-model-check, the FIRST argument: a model in pedal_common's table
# that is not one of MS_PLUS_PEDALS goes ahead with a warning, if it answers
# as the MS Plus family (identity family 0x006E: the G2/G2X FOUR, B2 FOUR,
# GCE-3 and MS-90LP+ today). These tools have not been used on those models.
SKIP_MODEL_CHECK_FLAG = "--skip-model-check"
SKIP_MODEL_CHECK_DOC = 'SAFETY.md, section "Installing on an untested model"'
MS_PLUS_FAMILY = 0x006E
# The options that pick and check the pedal (a script driving this tool may
# read this line to know the tool takes them).
PIN_OPTIONS = ("--port", "--expect-model")
USAGE_ERROR = "usage"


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
        # A dash-prefixed arg is a flag (or a typo), never an output dir:
        # without this guard, `safe_connect.py --help` connected to the
        # pedal for real and ran a full session-open into a directory
        # literally named "--help/".
        return None, None, None, USAGE_ERROR
    return Path(args[0]), expect_model, port, None


def refuse_unless_ms_plus(pedal, info, skip_model_check=False):
    """Exit (code 2) unless `info` (pedal_common.assert_pedal_identity's
    result) names one of MS_PLUS_PEDALS. Only the identity request has been
    sent by then. With `skip_model_check` (--skip-model-check), a named model
    of the MS Plus family goes ahead with a warning instead."""
    name = info.get("name")
    if name in MS_PLUS_PEDALS:
        return
    if (skip_model_check and name is not None
            and info.get("family") == MS_PLUS_FAMILY):
        print(f"WARNING ({SKIP_MODEL_CHECK_FLAG}): the connected pedal is a "
              f"{name} (fw {info.get('version')}), which these tools have not "
              "been used on. What the editor-mode and autosave messages do "
              "on it is not known. Check AUTO SAVE in the pedal's own menu "
              f"before you put an effect in a patch ({SKIP_MODEL_CHECK_DOC}).")
        return
    pedal.disconnect()
    # the hint only where the flag could help: a named MS Plus family model
    hint = ("" if skip_model_check or name is None
            or info.get("family") != MS_PLUS_FAMILY else
            f" If it is an MS Plus family pedal you want to try, "
            f"{SKIP_MODEL_CHECK_FLAG} (the first argument) lets it go ahead "
            f"at your own risk; read {SKIP_MODEL_CHECK_DOC} first.")
    print(f"REFUSED: the connected device is a {name} "
          f"(fw {info.get('version')}), not one of "
          f"{', '.join(MS_PLUS_PEDALS)}. Nothing but the identity "
          f"request was sent.{hint}", file=sys.stderr)
    sys.exit(2)


def recv(inport, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        msg = inport.poll()
        if msg is not None:
            return msg
        time.sleep(0.01)
    return None


def send_expect(pedal, data, what, timeout=3.0):
    pedal.outport.send(mido.Message("sysex", data=data))
    msg = recv(pedal.inport, timeout)
    if msg is None:
        sys.exit(f"FAIL-CLOSED: no reply to {what} within {timeout}s. "
                 "Stopping (SAFETY.md escalation rule).")
    return msg


def printable_strings(blob, minlen=4):
    out, run = [], []
    for b in blob:
        if 32 <= b < 127:
            run.append(chr(b))
        else:
            if len(run) >= minlen:
                out.append("".join(run))
            run = []
    if len(run) >= minlen:
        out.append("".join(run))
    return out


def main():
    if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0
    argv = sys.argv[1:]
    skip_model_check = bool(argv) and argv[0] == SKIP_MODEL_CHECK_FLAG
    if skip_model_check:
        argv = argv[1:]
    if SKIP_MODEL_CHECK_FLAG in argv:
        print(f"REFUSED: {SKIP_MODEL_CHECK_FLAG} must be the FIRST argument "
              "(before the output dir); nothing was sent to the pedal.",
              file=sys.stderr)
        return 2
    outdir, expect_model, port, error = parse_args(argv)
    if error == USAGE_ERROR:
        print(__doc__)
        return 2
    if error is not None:
        print("REFUSED: " + error, file=sys.stderr)
        return 2
    # Before any port opens. Without --port, pedal.connect() would take
    # whichever MS Plus pedal comes first, so more than one is refused; with
    # --port the pin decides which port, or refuses.
    if port is None:
        pedal_common.assert_single_pedal_port()
    else:
        try:
            pedal_common.resolve_pedal_ports(port, expect_model)
        except pedal_common.PortPinError as e:
            sys.exit("REFUSED: %s\n  Nothing was opened." % e)
    outdir.mkdir(parents=True, exist_ok=True)

    pedal = zoomzt2.zoomzt2()
    # the only line that opens a port: the one MS Plus port (no --port) or
    # exactly the pinned one
    pedal_common.connect_pedal(pedal, port, expect_model)
    print("Connected on:", getattr(pedal.inport, "name", "?"))

    # 1. Identity (safe, universal MIDI), checked BEFORE anything else is
    # sent: the port hints also match "ZOOM G", and a pedal outside the MS
    # Plus effect pedals must never get the editor-mode or autosave bytes.
    # With --expect-model any other model is refused here too.
    info = pedal_common.assert_pedal_identity(pedal, expect_model=expect_model,
                                              port=port)
    refuse_unless_ms_plus(pedal, info, skip_model_check)
    ident = bytes.fromhex(info["hex"])
    ascii_tail = "".join(chr(b) for b in ident if 32 <= b < 127)
    print(f"Identity reply ({len(ident)} bytes): {ident.hex()}")
    print(f"  {info['name']}, firmware {info['version']}")
    (outdir / "identity.txt").write_text(
        f"identity_reply_hex: {ident.hex()}\n"
        f"identity_printable: {ascii_tail}\n")

    # 2. Autosave OFF, and CONFIRM it from the pedal's own ACK.
    #
    # The pedal replies `64 20 01` (ack) echoing <slot> <param> <LSB> <MSB>, i.e.
    # the value it ACTUALLY APPLIED. For this command that is slot 0x64, param
    # 0x0F, value 0 => "autosave is 0 (OFF)", straight from the pedal. That is a
    # machine-checkable confirmation, not just "message received".
    #   (Unlike EFFECT-parameter edits, which are ACKed only when the value
    #   CHANGES, the 0x64 system commands ACK UNCONDITIONALLY, so a fresh ACK
    #   is available even when autosave was already off. That is exactly what
    #   makes it usable as a state check.)
    #   The old, WRONG autosave bytes got NO reply and did NOT work, so a valid
    #   ACK also proves the pedal understood the command at all.
    send_expect(pedal, EDITOR_ON, "editor-mode on")
    # Drain whatever is queued BEFORE the send, then LOOP over the replies
    # and SKIP what is not the autosave ACK, as pedal_common.py's
    # assert_autosave_off does. Two kinds of message can arrive unasked on
    # an MS Plus pedal: a `64 12` current-patch dump, and the AUTO SAVE menu
    # announcement `64 20 00 64 0F <v>`. Judging only the first reply would
    # turn a healthy open into "AUTOSAVE NOT CONFIRMED". The fail-closed
    # outcomes are unchanged: a non-zero ACK exits, and no ACK within the
    # time limit leaves autosave UNCONFIRMED and says so.
    while pedal.inport.poll() is not None:
        pass
    pedal.outport.send(mido.Message("sysex", data=AUTOSAVE_OFF))

    autosave_confirmed = False
    skipped = []
    deadline = time.time() + 2.0
    while time.time() < deadline and not autosave_confirmed:
        ack = pedal.inport.poll()
        if ack is None:
            time.sleep(0.01)
            continue
        if ack.type != "sysex":
            continue                       # clock, active sensing, notes
        b = bytes(ack.data)
        # 52 00 6E | 64 20 01 | <slot> <param> <LSB> <MSB> ...
        if (len(b) >= 10 and b[3:6] == b"\x64\x20\x01"
                and b[6] == 0x64 and b[7] == 0x0F):
            applied = b[8] | (b[9] << 7)
            if applied == 0:
                autosave_confirmed = True
                # ASCII only: the Windows console is cp1252 and dies on
                # non-ASCII output.
                print("Autosave OFF - CONFIRMED by the pedal's own ACK "
                      f"(it reports autosave = {applied}). Reply: {b.hex()}")
            else:
                sys.exit("FAIL-CLOSED: the pedal ACKed autosave = "
                         f"{applied} (ON!). Refusing to continue. Autosave OFF "
                         "is the invariant that makes a crashed experiment "
                         "non-fatal (SAFETY.md).")
        else:
            skipped.append(b.hex())
    if skipped:
        print(f"  (skipped {len(skipped)} unrelated reply/replies while waiting "
              f"for the autosave ACK: {', '.join(skipped)})")
    if not autosave_confirmed:
        print("!! AUTOSAVE NOT CONFIRMED - no valid ACK. Do NOT proceed to any "
              "install/audition until you have VERIFIED AUTOSAVE IS OFF on the "
              "pedal's own menu (SAFETY.md invariant 1).")
        pedal_common.editor_off(pedal)
        pedal.disconnect()
        return EXIT_AUTOSAVE_UNCONFIRMED
    if info["name"] == "MS-200D+":
        # On this model the menu followed this message once (SAFETY.md).
        print("On an MS-200D+ the menu's AUTO SAVE has followed this message "
              "only once. Check that AUTO SAVE is OFF in the pedal's menu "
              "before you put an effect in a patch (SAFETY.md).")

    # 3. Current patch (edit buffer), same decode as zoomzt2.patch_download_current
    msg = send_expect(pedal, CURRENT_PATCH_REQ, "current-patch download")
    packet = msg.data
    length = int(packet[7]) * 128 + int(packet[6])
    if length == 0:
        print("WARNING: current patch reply had zero length, nothing saved.")
    else:
        data = pedal.unpack(packet[8:8 + length + int(length / 7) + 1])
        checksum = (packet[-5] + (packet[-4] << 7) + (packet[-3] << 14)
                    + (packet[-2] << 21) + ((packet[-1] & 0x0F) << 28))
        crc_ok = (checksum ^ 0xFFFFFFFF) == binascii.crc32(data)
        (outdir / "CURRENT.ZPTC").write_bytes(data)
        print(f"Current patch: {len(data)} bytes, CRC {'ok' if crc_ok else 'BAD'} "
              f"-> {outdir / 'CURRENT.ZPTC'}")
        print("Printable strings in current patch (review for non-stock effects):")
        for s in printable_strings(data):
            print("   ", s)

    send_expect(pedal, EDITOR_OFF, "editor-mode off")
    pedal.disconnect()
    print("Session opener complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
