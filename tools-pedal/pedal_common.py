#!/usr/bin/env python3
"""Reusable pre-flight guards: WHICH pedal is connected, and is autosave OFF.

`assert_autosave_off()` first runs `assert_pedal_identity()`, then sends the
autosave-OFF command and reads the pedal's ACK, which echoes the value the
pedal actually applied, so it CONFIRMS autosave is off rather than assuming
the command worked. Any script you write that talks to the pedal can call it
first and fail closed.

Why autosave matters - the brick chain autosave-OFF closes:
Autosave OFF is the premise the whole anti-bricking model rests on. With
autosave ON, the pedal saves the current patch to a memory slot a few seconds
after a parameter change (zoom-explorer README, message `45 00 00`), that slot
is the BOOT patch, and if an experimental effect in it crashes the DSP the pedal
crashes on EVERY boot. That is the boot-crash loop SAFETY.md calls the brick
scenario, and no repair for it has been tested here. So autosave-OFF must be
VERIFIED, not assumed.

HOW: read the pedal's ACK, which echoes the value it ACTUALLY APPLIED (slot
0x64, param 0x0F). The 0x64 SYSTEM commands ACK UNCONDITIONALLY (unlike
effect-parameter edits, which are ACKed only on a CHANGE), so a fresh
confirmation is available even when autosave was already off.

WARNING: THE VALUE BYTE IS A HARDCODED 0x00 AND MUST STAY THAT WAY. It is never
taken from user input, so this helper can only ever turn autosave OFF, never
ON. Turning it ON is precisely the brick path above.

Why the WHICH-PEDAL guard matters:
Every SysEx these tools send starts `52 00 6E`, where 0x6E is the FAMILY byte
the whole MS Plus range shares. There is no model byte in it. With two MS Plus
pedals on one computer, both show up as `ZOOM MS Plus Series`, and a command
meant for one can land on the other. The pedal tells which model it is in its
MIDI identity reply, so `assert_pedal_identity()`:

  1. refuses when more than one MS Plus port is present (unplug the pedal you
     are not working on, or name it with `--port "<exact name>"` together
     with `--expect-model`: then exactly that port is opened, and the model
     is checked on it before anything else is sent);
  2. requires a parseable identity reply from a KNOWN model: an unknown or
     unparseable device is refused, not assumed to be friendly;
  3. refuses when the caller named an expected model (`--expect-model` on
     tools-pedal/pedal_diy.py and tools-pedal/backup_pedal.py) and the pedal
     is another one. Two pedals of the SAME model look alike here: only the
     port name tells them apart.

The model table follows zoom-explorer's (src/miditools.ts).
"""

import re
import sys
import time

import mido

# The which-pedal guard
# Keyed by the identity reply's manufacturer + family (2 bytes, LSB first) +
# model (2 bytes, LSB first). 0x6E is the MS Plus FAMILY; the model byte is
# what tells the pedals apart.
MS_PLUS_MODELS = {
    (0x52, 0x006E, 0x0010): "GCE-3",
    (0x52, 0x006E, 0x001C): "G2/G2X FOUR",
    (0x52, 0x006E, 0x0021): "B2 FOUR",
    (0x52, 0x006E, 0x0023): "MS-50G+",
    (0x52, 0x006E, 0x0025): "MS-200D+",
    (0x52, 0x006E, 0x0026): "MS-70CDR+",
    (0x52, 0x006E, 0x0027): "MS-60B+",
    (0x52, 0x006E, 0x0028): "MS-80IR+",
    (0x52, 0x006E, 0x002B): "MS-90LP+",
    # The older (ZDL generation) pedals, listed so they are NAMED rather than
    # "unknown" if one is plugged in. These tools do not target them.
    (0x52, 0x0058, 0x0000): "MS-50G",
    (0x52, 0x005F, 0x0000): "MS-60B",
    (0x52, 0x0061, 0x0000): "MS-70CDR",
}

IDENTITY_REQUEST = [0x7E, 0x7F, 0x06, 0x01]
MS_PLUS_PORT_HINTS = ("ZOOM MS Plus Series", "ZOOM G")


def parse_identity_reply(b):
    """Pure decoder, split out so every FAIL-CLOSED branch is testable without
    hardware (and without owning one of each pedal).

    Wire shape of a MIDI Universal Identity Reply, as the pedal sends it:
        7E <dev> 06 02 | <mfr> | <family LSB> <family MSB>
                       | <model LSB> <model MSB> | <version ascii...>
    e.g. 7e 00 06 02 52 6e 00 26 00 '1' '.' '2' '0'  =  MS-70CDR+ fw 1.20

    Returns {manufacturer, family, model, name, version, hex} or None if `b` is
    not a well-formed identity reply. `name` is None for a device that parses
    but is not in MS_PLUS_MODELS; the caller decides what to do with that.
    """
    if len(b) < 9 or b[0] != 0x7E or b[2:4] != b"\x06\x02":
        return None
    mfr = b[4]
    family = b[5] | (b[6] << 8)
    model = b[7] | (b[8] << 8)
    version = "".join(chr(c) for c in b[9:] if 32 <= c < 127)
    return {
        "manufacturer": mfr,
        "family": family,
        "model": model,
        "name": MS_PLUS_MODELS.get((mfr, family, model)),
        "version": version,
        "hex": b.hex(),
    }


def known_model_names():
    """The model names --expect-model accepts."""
    return sorted(set(MS_PLUS_MODELS.values()))


def ms_plus_input_ports():
    """Every MIDI input port that looks like an MS Plus pedal."""
    return [p for p in mido.get_input_names()
            if any(h in p for h in MS_PLUS_PORT_HINTS)]


def assert_single_pedal_port():
    """Refuse when more than one MS Plus pedal is connected. Touches no pedal.

    The ambiguity IS the hazard: every message is family-addressed with no
    model byte, and the connect helper takes the FIRST matching port, so with
    two pedals plugged in nothing stops a command meant for one from landing
    on the other.
    """
    ports = ms_plus_input_ports()
    if len(ports) > 1:
        sys.exit(
            "REFUSED: %d MS Plus pedals are connected, and these tools cannot "
            "tell them apart on the wire.\n  Ports: %s\n"
            "  Every SysEx is addressed to the FAMILY byte 0x6E with no model "
            "byte, and the connect helper takes the FIRST matching port, so a "
            "command meant for one pedal can land on the other.\n"
            "  UNPLUG the pedal you are not working on and retry, or, with "
            "backup_pedal.py and pedal_diy.py install/uninstall/writetest, "
            "name one: --port \"<exact name>\" --expect-model MODEL."
            % (len(ports), ", ".join(repr(p) for p in ports)))


# The port pin: `--port "<exact name>"` with `--expect-model MODEL`, for a
# computer with more than one MS Plus pedal. resolve_pedal_ports decides
# (opens nothing), connect_pedal opens exactly that name on both sides,
# assert_pedal_identity then checks the model on THAT port before anything
# else is sent. Without --port everything behaves as before: more than one
# MS Plus port is refused.

PORT_FLAG = "--port"


class PortPinError(Exception):
    """A --port / --expect-model combination the pin refuses."""


def _is_ms_plus_name(name):
    return any(h in name for h in MS_PLUS_PORT_HINTS)


def resolve_pedal_ports(port=None, expect_model=None, in_names=None,
                        out_names=None):
    """Decide which (input, output) port pair a tool may open. Opens nothing.
    Raises PortPinError on a refusal.

    - No MS Plus port: refused.
    - No `port`: exactly one MS Plus port, paired with exactly one output
      (today's behaviour); more than one is refused.
    - `port` given: `expect_model` is mandatory and must be a known model;
      `port` is matched EXACTLY (never a prefix, never an index), must be an
      MS Plus name, and must exist exactly once as an input AND once as an
      output of that very name (on a system that names the two sides
      differently this refuses; it never guesses).
    The model itself is checked on the OPENED port by assert_pedal_identity.
    """
    ins = list(mido.get_input_names() if in_names is None else in_names)
    outs = list(mido.get_output_names() if out_names is None else out_names)
    mp_in = [p for p in ins if _is_ms_plus_name(p)]
    mp_out = [p for p in outs if _is_ms_plus_name(p)]
    if expect_model is not None and expect_model.upper() not in set(
            n.upper() for n in known_model_names()):
        raise PortPinError("--expect-model %r is not a known model"
                           % expect_model)
    if not mp_in:
        raise PortPinError("no MS Plus pedal port (inputs seen: %s)" % ins)
    if port is None:
        if len(mp_in) > 1:
            raise PortPinError(
                "%d MS Plus ports %s: unplug the others, or pass "
                "--port \"<exact name>\" with --expect-model"
                % (len(mp_in), mp_in))
        if len(mp_out) != 1:
            raise PortPinError("MS Plus outputs %s do not pair with the one "
                               "input %r" % (mp_out, mp_in[0]))
        return mp_in[0], mp_out[0]
    if expect_model is None:
        raise PortPinError("--port needs --expect-model too")
    if not _is_ms_plus_name(port):
        raise PortPinError("--port %r is not an MS Plus pedal port" % port)
    if ins.count(port) != 1 or outs.count(port) != 1:
        raise PortPinError("--port %r must name exactly one input and one "
                           "output (inputs %s, outputs %s)"
                           % (port, ins, outs))
    return port, port


def opened_port_matches(pedal, port):
    """After a pinned connect: is THAT port open on both sides?"""
    return (getattr(pedal.inport, "name", None) == port
            and getattr(pedal.outport, "name", None) == port)


def connect_pedal(pedal, port=None, expect_model=None):
    """Open the pedal's MIDI port pair on a zoomzt2 object. Returns True, or
    exits with a REFUSED message (callers turn it into exit 2).

    `port` None: as before, the one-pedal rule (assert_single_pedal_port)
    first, then `pedal.connect()`, which takes the FIRST MS Plus port.
    `port` given: resolve_pedal_ports decides with nothing opened (a missing
    name, a name present twice, a name that is no MS Plus port, a name with
    no output of its own, a missing or unknown --expect-model: all
    REFUSED); then exactly that name is opened on both sides and checked."""
    if port is None:
        assert_single_pedal_port()
        if not pedal.connect():
            sys.exit("REFUSED: no pedal found (no MIDI port matching the MS "
                     "Plus series); connect the pedal and retry")
        return True
    try:
        pin, pout = resolve_pedal_ports(port, expect_model)
    except PortPinError as e:
        sys.exit("REFUSED: %s\n  Nothing was opened." % e)
    try:
        pedal.inport = mido.open_input(pin)
        pedal.outport = mido.open_output(pout)
    except Exception as e:      # gone since the listing, or held by another program
        for side in (getattr(pedal, "inport", None),
                     getattr(pedal, "outport", None)):
            try:
                if side is not None and hasattr(side, "close"):
                    side.close()
            except Exception:
                pass
        pedal.inport = pedal.outport = None
        sys.exit("REFUSED: could not open --port %r (%s). Nothing was sent."
                 % (port, e))
    if not opened_port_matches(pedal, port):
        pedal.disconnect()
        sys.exit("REFUSED: the MIDI library opened %r / %r, not the pinned "
                 "--port %r. Nothing was sent."
                 % (getattr(pedal.inport, "name", None),
                    getattr(pedal.outport, "name", None), port))
    return True


def assert_pedal_identity(pedal, expect_model=None, timeout=3.0, port=None):
    """Identify the connected pedal and REFUSE unless it is a known model (and,
    when `expect_model` is given, that exact model). Fail-closed at every
    branch. Returns the parsed identity dict on success.

    `port` (the --port pin, see connect_pedal): the one-MS-Plus-port rule is
    replaced by "the opened port IS the pinned one", and the identity and
    `expect_model` are then checked on that port, before anything else is
    sent."""
    if port is not None:
        if expect_model is None:
            pedal.disconnect()
            sys.exit("REFUSED: --port needs --expect-model too. Nothing was "
                     "sent.")
        if not opened_port_matches(pedal, port):
            pedal.disconnect()
            sys.exit("REFUSED: --port %r was pinned but the open port is %r "
                     "/ %r. Nothing was sent."
                     % (port, getattr(pedal.inport, "name", None),
                        getattr(pedal.outport, "name", None)))
    else:
        assert_single_pedal_port()

    while pedal.inport.poll() is not None:      # drain before asking
        pass
    pedal.outport.send(mido.Message("sysex", data=IDENTITY_REQUEST))

    deadline = time.time() + timeout
    info = None
    while time.time() < deadline:
        msg = pedal.inport.poll()
        if msg is not None and msg.type == "sysex":
            info = parse_identity_reply(bytes(msg.data))
            if info is not None:
                break
        time.sleep(0.005)

    if info is None:
        pedal.disconnect()
        sys.exit("REFUSED: the device did not return a parseable MIDI identity "
                 "reply within %.0fs.\n"
                 "  This tool will not write to a device it cannot identify."
                 % timeout)

    if info["name"] is None:
        pedal.disconnect()
        sys.exit("REFUSED: unknown device: manufacturer 0x%02x, family 0x%04x, "
                 "model 0x%04x (identity %s).\n"
                 "  It answered on an MS Plus port but is not in the known-model "
                 "table (tools-pedal/pedal_common.py MS_PLUS_MODELS). Refusing "
                 "rather than assuming it speaks the same dialect."
                 % (info["manufacturer"], info["family"], info["model"],
                    info["hex"]))

    if expect_model is not None and info["name"].upper() != expect_model.upper():
        pedal.disconnect()
        sys.exit("REFUSED: expected a %s but the connected pedal is a %s "
                 "(fw %s).\n"
                 "  Refusing to run an operation aimed at one model against "
                 "another." % (expect_model, info["name"], info["version"]))

    return info


# The autosave guard
# F0 52 00 6E 64 20 00 64 0F <00=off> 00 00 00 00 F7
#                               ^^^^ HARDCODED OFF. Never parameterise this.
AUTOSAVE_OFF = [0x52, 0x00, 0x6E, 0x64, 0x20, 0x00, 0x64, 0x0F,
                0x00, 0x00, 0x00, 0x00, 0x00]
EDIT_ENABLE = [0x52, 0x00, 0x6E, 0x50]
EDIT_DISABLE = [0x52, 0x00, 0x6E, 0x51]


def editor_off(pedal):
    """Leave editor mode (assert_autosave_off turns it on and leaves it on,
    because a caller usually keeps working; call this when it does not)."""
    pedal.outport.send(mido.Message("sysex", data=EDIT_DISABLE))
    time.sleep(0.05)


def parse_autosave_ack(b):
    """Pure decoder, split out so the FAIL-CLOSED branches are TESTABLE without
    hardware: exercising the 'autosave = ON' path on a real pedal would mean
    ENABLING autosave, i.e. creating the very hazard the guard exists to prevent.

    Returns the autosave value the pedal reports having APPLIED (0 = off,
    1 = on), or None if `b` is not a valid autosave ACK.
    Wire shape: 52 00 6E | 64 20 01 | 64 0F | <LSB> <MSB> ...
    """
    if (len(b) >= 10 and b[3:6] == b"\x64\x20\x01"
            and b[6] == 0x64 and b[7] == 0x0F):
        return b[8] | (b[9] << 7)
    return None


# After the ACK window has failed, the guard LISTENS this much longer, only to
# LOG whether the ACK came late or never came. Nothing is sent in this time
# and the verdict stays REFUSED: an ACK outside the window never lets a write
# through. This constant does not widen the window.
AUTOSAVE_ACK_OBSERVE_S = 3.0


def wait_autosave_ack(poll, timeout, observe=AUTOSAVE_ACK_OBSERVE_S,
                      clock=None, sleep=None):
    """Wait for the autosave ACK. Pure apart from `poll`/`clock`/`sleep`, which
    the selftest replaces with a fake pedal and a fake clock.

    Returns (kind, value, elapsed_s):
      ("ACK",  v, t)    an ACK polled inside `timeout` (v 0 passes, 1 refuses);
      ("LATE", v, t)    the first ACK polled after `timeout`, inside `observe`;
      ("NONE", None, t) no ACK in timeout + observe.
    An in-window ACK returns at once, so the passing path is not slowed."""
    clock = clock or time.time
    sleep = sleep or time.sleep
    start = clock()
    while True:
        now = clock()
        if now - start >= timeout + observe:
            return ("NONE", None, now - start)
        msg = poll()
        if msg is not None:
            # Only SysEx messages carry `.data`. A clock byte, active sensing
            # or the open tuner's note stream is skipped, so the guard keeps
            # looking for the ACK instead of stopping with a traceback.
            if msg.type != "sysex":
                continue
            applied = parse_autosave_ack(bytes(msg.data))
            if applied is not None:
                # Classified by the time the poll STARTED.
                return ("ACK" if now - start < timeout else "LATE",
                        applied, now - start)
        sleep(0.005)


def autosave_ack_miss_line(kind, value, elapsed_s, timeout,
                           observe=AUTOSAVE_ACK_OBSERVE_S):
    """The one line printed before the refusal when the window fails. ASCII
    only (the Windows console is cp1252)."""
    if kind == "LATE":
        return ("autosave ACK LATE at %d ms (value %d), still REFUSED"
                % (int(round(elapsed_s * 1000)), value))
    return "no autosave ACK in %.1f s" % (timeout + observe)


def assert_autosave_off(pedal, timeout=2.0, expect_model=None,
                        _clock=None, _sleep=None, port=None):
    """Identify the pedal, then force autosave OFF and REQUIRE the pedal to
    confirm it. Exits (2) if either cannot be confirmed: fail-closed, because
    the alternative is the brick path.

    The which-pedal guard runs FIRST and is not optional, so every tool that
    calls this guard gets it. `expect_model` ("MS-70CDR+", "MS-50G+", ...)
    also pins the model when the caller knows which pedal it means.

    `port` is the --port pin (see connect_pedal); the identity is checked on
    that port.

    Returns the identity dict on success (callers may ignore it).
    """
    info = assert_pedal_identity(pedal, expect_model=expect_model, port=port)
    print("pedal: %s (fw %s)" % (info["name"], info["version"]))

    pedal.outport.send(mido.Message("sysex", data=EDIT_ENABLE))
    time.sleep(0.05)
    while pedal.inport.poll() is not None:
        pass

    pedal.outport.send(mido.Message("sysex", data=AUTOSAVE_OFF))
    kind, applied, elapsed = wait_autosave_ack(pedal.inport.poll, timeout,
                                               clock=_clock, sleep=_sleep)
    if kind == "ACK":
        if applied == 0:
            return info     # confirmed OFF by the pedal itself, in the window
        pedal.disconnect()
        sys.exit("REFUSED: the pedal reports AUTOSAVE = %d (ON). "
                 "Refusing to touch the temp patch.\n"
                 "  With autosave ON, loading a DIY effect into the "
                 "current patch gets SAVED to a memory slot within "
                 "seconds. That slot is the BOOT patch, and a broken "
                 "effect there crashes the pedal on every boot (the "
                 "brick scenario, SAFETY.md).\n"
                 "  Turn autosave OFF on the pedal menu and retry."
                 % applied)

    # No ACK inside the window: say whether it came late or never, then
    # refuse exactly as before. A late ACK, even of 0, never passes.
    print(autosave_ack_miss_line(kind, applied, elapsed, timeout), flush=True)
    pedal.disconnect()
    sys.exit("REFUSED: could not CONFIRM autosave is OFF (no valid ACK within "
             "%.0fs).\n"
             "  Autosave-OFF is the premise that makes temp-patch "
             "writes non-persistent and therefore brick-safe (SAFETY.md). "
             "Without confirmation this tool will not touch the pedal.\n"
             "  If the pedal's screen shows ONLY a USB icon it is stuck in PC "
             "MODE: in that state the ACK never comes and the menu cannot be "
             "reached. Run `tools-pedal/pedal_diy.py rescue` to leave PC "
             "mode, then retry.\n"
             "  Otherwise verify autosave OFF on the pedal's menu, then "
             "retry." % timeout)


def pin_selftest():
    """The --port pin on FAKE port lists and a FAKE pedal: every refusal and
    the pass. No MIDI port is opened. Returns True when every case holds;
    run by this file's --selftest and by the backup and install selftests."""
    import contextlib
    import io
    ok = True
    A = "ZOOM MS Plus Series A"
    B = "ZOOM MS Plus Series B"
    K = "Some Keyboard"
    print("the --port pin, fake port lists:")

    def refused(label, *args):
        try:
            got = resolve_pedal_ports(*args)
            good, what = False, "passed: %r" % (got,)
        except PortPinError as e:
            good, what = True, str(e)[:60]
        print("  %-52s [%s] %s" % (label, "OK" if good else "FAIL", what))
        return good

    def passes(label, want, *args):
        try:
            got = resolve_pedal_ports(*args)
            good, what = got == want, repr(got)
        except PortPinError as e:
            good, what = False, "refused: %s" % e
        print("  %-52s [%s] %s" % (label, "OK" if good else "FAIL", what))
        return good

    ok &= passes("one MS Plus port, no --port: that pair", (A, A),
                 None, None, [A, K], [A, K])
    ok &= refused("two MS Plus ports, no --port: refused",
                  None, None, [A, B], [A, B])
    ok &= refused("--port without --expect-model: refused",
                  A, None, [A, B], [A, B])
    ok &= refused("--port without --expect-model, one port: refused",
                  A, None, [A], [A])
    ok &= passes("--port A --expect-model, two ports: A", (A, A),
                 A, "MS-70CDR+", [A, B], [A, B])
    ok &= refused("--port with an unknown model: refused",
                  A, "MS-1", [A, B], [A, B])
    ok &= refused("--port naming a port that is absent: refused",
                  "ZOOM MS Plus Series C", "MS-70CDR+", [A, B], [A, B])
    ok &= refused("--port naming a port listed twice: refused",
                  A, "MS-70CDR+", [A, A, B], [A, B])
    ok &= refused("--port with no output of that name: refused",
                  A, "MS-70CDR+", [A, B], [B])
    ok &= refused("--port naming no MS Plus port: refused",
                  K, "MS-70CDR+", [A, K], [A, K])
    ok &= refused("--port as a prefix of a name: refused",
                  "ZOOM MS Plus", "MS-70CDR+", [A, B], [A, B])
    ok &= refused("no MS Plus port at all: refused", None, None, [K], [K])

    class _Port(object):
        """A fake port. An output with a `peer` and a `reply` answers every
        message sent on it by queueing `reply` on the peer input."""
        def __init__(self, name, peer=None, reply=None):
            self.name, self.sent, self.queue = name, [], []
            self.peer, self.reply = peer, reply

        def send(self, msg):
            self.sent.append(msg)
            if self.peer is not None and self.reply is not None:
                self.peer.queue.append(mido.Message("sysex", data=self.reply))

        def poll(self):
            return self.queue.pop(0) if self.queue else None

    class _Pedal(object):
        def __init__(self, name_in, name_out, reply=None):
            self.inport = _Port(name_in)
            self.outport = _Port(name_out, self.inport, reply)
            self.disconnected = False

        def disconnect(self):
            self.disconnected = True

    def exits(label, fn):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                fn()
            good, what = False, "no refusal"
        except SystemExit as e:
            good, what = isinstance(e.code, str) and "REFUSED" in e.code, \
                str(e.code)[:60]
        print("  %-52s [%s] %s" % (label, "OK" if good else "FAIL", what))
        return good

    print("the --port pin, fake pedal:")
    p = _Pedal(B, B)
    ok &= exits("identity on a pedal that opened B, pinned A: refused",
                lambda: assert_pedal_identity(p, "MS-70CDR+", 0.01, port=A))
    good = p.disconnected and not p.outport.sent
    ok &= good
    print("  %-52s [%s]" % ("  ... nothing sent, disconnected",
                            "OK" if good else "FAIL"))
    p = _Pedal(A, A)
    ok &= exits("identity with --port but no --expect-model: refused",
                lambda: assert_pedal_identity(p, None, 0.01, port=A))
    good = not p.outport.sent
    ok &= good
    print("  %-52s [%s]" % ("  ... nothing sent", "OK" if good else "FAIL"))
    cdr = bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, 0x26, 0x00,
                 0x31, 0x2E, 0x32, 0x30])          # an MS-70CDR+, fw 1.20
    g50 = bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, 0x23, 0x00,
                 0x31, 0x2E, 0x34, 0x30])          # an MS-50G+, fw 1.40
    p = _Pedal(A, A, reply=cdr)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            info = assert_pedal_identity(p, "MS-70CDR+", 0.5, port=A)
        good = (info["name"] == "MS-70CDR+" and len(p.outport.sent) == 1
                and list(p.outport.sent[0].data) == IDENTITY_REQUEST)
        what = "%s, %d sent" % (info["name"], len(p.outport.sent))
    except SystemExit as e:
        good, what = False, str(e.code)[:60]
    ok &= good
    print("  %-52s [%s] %s" % ("pinned A answers MS-70CDR+ as expected: passes",
                               "OK" if good else "FAIL", what))
    print("  %-52s [%s]" % ("  ... the identity request is the only message",
                            "OK" if good else "FAIL"))
    p = _Pedal(A, A, reply=g50)
    ok &= exits("pinned A answers MS-50G+, expected MS-70CDR+: refused",
                lambda: assert_pedal_identity(p, "MS-70CDR+", 0.5, port=A))
    good = p.disconnected and len(p.outport.sent) == 1
    ok &= good
    print("  %-52s [%s]" % ("  ... only the identity request sent",
                            "OK" if good else "FAIL"))

    real = (mido.get_input_names, mido.get_output_names,
            mido.open_input, mido.open_output)
    opened = []
    try:
        mido.get_input_names = lambda: [A, B]
        mido.get_output_names = lambda: [A, B]

        def _open(name):
            opened.append(name)
            return _Port(name)
        mido.open_input = mido.open_output = _open
        p = _Pedal(None, None)
        ok &= exits("connect, two ports, --port without model: refused",
                    lambda: connect_pedal(p, A, None))
        good = not opened
        ok &= good
        print("  %-52s [%s]" % ("  ... nothing opened", "OK" if good else "FAIL"))
        p = _Pedal(None, None)
        try:
            good = connect_pedal(p, A, "MS-70CDR+") is True \
                and opened == [A, A] and opened_port_matches(p, A)
        except SystemExit as e:
            good = False
        ok &= good
        print("  %-52s [%s] %s" % ("connect --port A --expect-model: A, both "
                                   "sides", "OK" if good else "FAIL", opened))
        del opened[:]
        p = _Pedal(None, None)
        ok &= exits("connect, two ports, no --port: refused",
                    lambda: connect_pedal(p, None, None))
        good = not opened
        ok &= good
        print("  %-52s [%s]" % ("  ... nothing opened", "OK" if good else "FAIL"))
        mido.open_input = mido.open_output = lambda name: _Port(B)
        p = _Pedal(None, None)
        ok &= exits("connect --port A, the library opens B: refused",
                    lambda: connect_pedal(p, A, "MS-70CDR+"))
        good = p.disconnected and not p.outport.sent
        ok &= good
        print("  %-52s [%s]" % ("  ... nothing sent, disconnected",
                                "OK" if good else "FAIL"))

        def _gone(name):
            raise IOError("port %r is gone" % name)
        mido.open_input = mido.open_output = _gone
        p = _Pedal(None, None)
        ok &= exits("connect --port A, the open fails: refused",
                    lambda: connect_pedal(p, A, "MS-70CDR+"))
    finally:
        (mido.get_input_names, mido.get_output_names,
         mido.open_input, mido.open_output) = real
    return ok


def _selftest():
    """Prove the guards' decision logic, incl. the branches that cannot be
    exercised on hardware. Run: python tools-pedal/pedal_common.py --selftest"""
    ok = True
    ok &= pin_selftest()

    print("autosave ACK decoder:")
    real_off = bytes([0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x64, 0x0F,
                      0x00, 0x00, 0x00, 0x00, 0x00])   # captured from the pedal
    autosave_on = bytes([0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x64, 0x0F,
                         0x01, 0x00, 0x00, 0x00, 0x00])
    cases = [
        ("real ACK captured from the pedal (autosave 0)", real_off, 0),
        ("autosave ON  -> MUST be detected as 1 (refuse)", autosave_on, 1),
        ("a knob ACK, not autosave (slot 0, param 2)",
         bytes([0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x00, 0x02,
                0x32, 0x00, 0x00, 0x00, 0x00]), None),
        ("a 64 12 patch dump, not an ACK",
         bytes([0x52, 0x00, 0x6E, 0x64, 0x12, 0x00, 0x50, 0x06, 0x00, 0x50]), None),
        ("truncated message", bytes([0x52, 0x00, 0x6E, 0x64, 0x20, 0x01]), None),
    ]
    for label, raw, want in cases:
        got = parse_autosave_ack(raw)
        good = got == want
        ok &= good
        print("  %-46s -> %-4s expected %-4s [%s]"
              % (label, got, want, "OK" if good else "FAIL"))

    cdr = bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, 0x26, 0x00,
                 0x31, 0x2E, 0x32, 0x30])          # captured from an MS-70CDR+
    g50 = bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, 0x23, 0x00,
                 0x31, 0x2E, 0x34, 0x30])          # an MS-50G+, fw 1.40
    ir80 = bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, 0x28, 0x00,
                  0x31, 0x2E, 0x31, 0x30])         # an MS-80IR+, fw 1.10
    print("identity decoder: known models:")
    for label, raw, want_name, want_ver in [
            ("MS-70CDR+ reply captured from a pedal", cdr, "MS-70CDR+", "1.20"),
            ("MS-50G+ (model byte 0x23)", g50, "MS-50G+", "1.40"),
            ("MS-80IR+ (model byte 0x28)", ir80, "MS-80IR+", "1.10"),
            ("an older MS-50G (another FAMILY, 0x58)",
             bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x58, 0x00, 0x00, 0x00]),
             "MS-50G", "")]:
        info = parse_identity_reply(raw)
        good = (info is not None and info["name"] == want_name
                and info["version"] == want_ver)
        ok &= good
        print("  %-46s -> %-11s [%s]"
              % (label, info and info["name"], "OK" if good else "FAIL"))

    print("identity decoder: parses but UNKNOWN model (must refuse):")
    for label, raw in [
            ("Zoom family 0x6E, unallocated model 0x99",
             bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00, 0x99, 0x00])),
            ("a non-Zoom manufacturer on an MS Plus port",
             bytes([0x7E, 0x00, 0x06, 0x02, 0x41, 0x6E, 0x00, 0x26, 0x00]))]:
        info = parse_identity_reply(raw)
        good = info is not None and info["name"] is None
        ok &= good
        print("  %-46s -> name=%s [%s]"
              % (label, info and info["name"], "OK" if good else "FAIL"))

    print("identity decoder: malformed (must refuse):")
    for label, raw in [
            ("truncated before the model bytes",
             bytes([0x7E, 0x00, 0x06, 0x02, 0x52, 0x6E, 0x00])),
            ("an identity REQUEST echoed back, not a reply",
             bytes([0x7E, 0x7F, 0x06, 0x01])),
            ("an autosave ACK misrouted into the identity parser",
             bytes([0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x64, 0x0F, 0x00, 0x00])),
            ("empty", b"")]:
        got = parse_identity_reply(raw)
        good = got is None
        ok &= good
        print("  %-46s -> %-11s [%s]"
              % (label, got, "OK" if good else "FAIL"))

    print("the hazard the which-pedal guard closes:")
    names = {parse_identity_reply(r)["name"] for r in (cdr, g50, ir80)}
    distinct = len(names) == 3
    ok &= distinct
    print("  %-46s -> %s [%s]" % ("MS-70CDR+, MS-50G+, MS-80IR+ distinct",
                                  distinct, "OK" if distinct else "FAIL"))
    mism = parse_identity_reply(cdr)["name"].upper() != "MS-50G+".upper()
    ok &= mism
    print("  %-46s -> %s [%s]"
          % ("an MS-50G+ operation on an MS-70CDR+ mismatches", mism,
             "OK" if mism else "FAIL"))
    case = (parse_identity_reply(ir80)["name"].upper() == "ms-80ir+".upper())
    ok &= case
    print("  %-46s -> %s [%s]"
          % ("--expect-model matches regardless of case", case,
             "OK" if case else "FAIL"))

    ok &= _autosave_window_selftest()

    print()
    print("selftest: %s" % ("PASS - the guards accept ONLY a pedal-confirmed "
                            "autosave=0 on a KNOWN, expected model; an "
                            "autosave=ON ack, an unknown or unparseable "
                            "device, a model mismatch and every non-ack are "
                            "refused" if ok else "FAIL"))
    return 0 if ok else 1


def _autosave_window_selftest():
    """assert_autosave_off end to end against a FAKE pedal on a FAKE clock.
    Proves: an in-window ACK of 0 passes at once; a late ACK, of 0 or 1, is
    LOGGED and still REFUSED; no ACK is logged and REFUSED after window +
    observe; nothing beyond EDIT_ENABLE and AUTOSAVE_OFF is ever sent. No MIDI
    port is opened."""
    import contextlib
    import io
    print("autosave ACK window, fake pedal:")
    ack0 = [0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x64, 0x0F,
            0x00, 0x00, 0x00, 0x00, 0x00]
    ack1 = ack0[:8] + [0x01] + ack0[9:]
    knob = [0x52, 0x00, 0x6E, 0x64, 0x20, 0x01, 0x00, 0x02,
            0x32, 0x00, 0x00, 0x00, 0x00]

    class Clock(object):
        def __init__(self):
            self.t = 0.0

        def time(self):
            return self.t

        def sleep(self, d):
            self.t += d

    class Pedal(object):
        """Replies to AUTOSAVE_OFF with `script`: [(delay_s, mido msg), ...],
        each delivered once the fake clock reaches send time + delay."""
        def __init__(self, clock, script):
            self.clock, self.script = clock, script
            self.queue, self.sent, self.disconnected = [], [], False
            pedal = self

            class O(object):
                def send(self, msg):
                    pedal.sent.append(list(msg.data))
                    if list(msg.data) == AUTOSAVE_OFF:
                        pedal.queue = [(pedal.clock.t + d, m)
                                       for d, m in pedal.script]

            class I(object):
                def poll(self):
                    if pedal.queue and pedal.queue[0][0] <= pedal.clock.t:
                        return pedal.queue.pop(0)[1]
                    return None
            self.outport, self.inport = O(), I()

        def disconnect(self):
            self.disconnected = True

    def sx(d):
        return mido.Message("sysex", data=d)

    def run(script):
        clock = Clock()
        pedal = Pedal(clock, script)
        out = io.StringIO()
        verdict, why = "PASS", ""
        try:
            with contextlib.redirect_stdout(out):
                assert_autosave_off(pedal, _clock=clock.time,
                                    _sleep=clock.sleep)
        except SystemExit as e:
            verdict, why = "REFUSED", str(e.code)
        miss = [l for l in out.getvalue().splitlines()
                if "autosave ACK" in l]
        return verdict, why, miss, pedal, clock.t

    def late_ms(lines, value):
        m = (re.match(r"autosave ACK LATE at (\d+) ms \(value (\d)\), "
                      r"still REFUSED$", lines[0]) if len(lines) == 1 else None)
        return int(m.group(1)) if m and int(m.group(2)) == value else None

    NOACK = "no autosave ACK in 5.0 s"
    OLD = "no valid ACK within 2s"
    cases = [
        ("ACK 0 at 80 ms: PASS at once, nothing logged",
         [(0.08, sx(ack0))],
         lambda v, w, l, p, t: v == "PASS" and l == [] and t < 0.1
         and not p.disconnected),
        ("clock byte, then ACK 0 at 1.0 s: PASS",
         [(0.0, mido.Message("clock")), (1.0, sx(ack0))],
         lambda v, w, l, p, t: v == "PASS" and l == []),
        ("ACK 0 at 1.99 s (inside the window): PASS",
         [(1.99, sx(ack0))],
         lambda v, w, l, p, t: v == "PASS" and l == []),
        ("ACK 0 at 2.01 s: LOGGED LATE, still REFUSED",
         [(2.01, sx(ack0))],
         lambda v, w, l, p, t: v == "REFUSED" and OLD in w
         and 2005 <= (late_ms(l, 0) or 0) <= 2020 and p.disconnected),
        ("ACK 0 at 2.4 s: LATE, REFUSED",
         [(2.4, sx(ack0))],
         lambda v, w, l, p, t: v == "REFUSED" and OLD in w
         and 2395 <= (late_ms(l, 0) or 0) <= 2410 and t < 2.5),
        ("ACK 1 at 3.0 s: LATE (value 1), REFUSED",
         [(3.0, sx(ack1))],
         lambda v, w, l, p, t: v == "REFUSED"
         and 2995 <= (late_ms(l, 1) or 0) <= 3010),
        ("no ACK: logged at 5.0 s, REFUSED as before",
         [],
         lambda v, w, l, p, t: v == "REFUSED" and OLD in w
         and l == [NOACK] and 5.0 <= t < 5.02 and p.disconnected),
        ("ACK 0 at 5.5 s (past observe): NONE, REFUSED",
         [(5.5, sx(ack0))],
         lambda v, w, l, p, t: v == "REFUSED" and l == [NOACK]),
        ("a knob ACK only: not autosave, REFUSED",
         [(0.5, sx(knob))],
         lambda v, w, l, p, t: v == "REFUSED" and l == [NOACK]),
        ("ACK 1 at 0.1 s: refused AT ONCE as ON, no miss line",
         [(0.1, sx(ack1))],
         lambda v, w, l, p, t: v == "REFUSED" and "AUTOSAVE = 1" in w
         and l == [] and t < 0.2),
    ]
    ok = True
    real_identity = globals()["assert_pedal_identity"]
    globals()["assert_pedal_identity"] = (
        lambda pedal, **kw: {"name": "MS-70CDR+", "version": "1.20"})
    try:
        for label, script, check in cases:
            v, w, l, p, t = run(script)
            only_two = p.sent == [EDIT_ENABLE, AUTOSAVE_OFF]
            good = bool(check(v, w, l, p, t)) and only_two
            ok &= good
            print("  %-52s [%s]" % (label, "OK" if good else
                                    "FAIL: %s %s t=%.3f sent=%d"
                                    % (v, l, t, len(p.sent))))
    finally:
        globals()["assert_pedal_identity"] = real_identity
    return ok


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else
             print(__doc__) or 0)
