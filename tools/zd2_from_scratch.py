#!/usr/bin/env python3
"""Build a ZD2 container and a ZIC icon from scratch: no stock file needed.

Every section of a ZD2 container (ICON/TXJ1/TXE1/INFO/DATA/PRMJ/PRME) is
TAG + u32 length + payload. The fixed header's non-identity fields follow
the stock corpus exactly: offset 4 carries the constant 120 (it is never a
file length) and offset 12 the target bitfield, which depends on the pedal
model the effect is built for (MODEL_TARGETS below: 0x0090 for the MS-50G+
and MS-70CDR+, 0x00a0 for the MS-60B+, 0x0290 for the MS-80IR+, 0x0100 for
the MS-200D+). The group
name string at offset 111 depends on the model too (MODEL_GROUP_NAMES).
Three further fields have undecoded meaning:

    unknown  @16     73 bytes   a sparse flag block; 66 of the bytes are zero
                                in every stock effect
    unknown4 @122     3 bytes   an effect-category tag, one value per kind
                                of effect, the same on every model
    unknown5 trailer 16 bytes   not covered by the CRC

This tool ships @16 and the trailer ZEROED, and @122 zeroed too except in a
build for the MS-60B+ or the MS-200D+ in a group MODEL_CATEGORY_TAGS lists,
which carries the stock value for the effect's kind. The all-zero configuration is hardware-proven: an
effect with all three fields zeroed loads, runs, takes knob edits, bypasses
and survives chain edits on an MS-70CDR+ (firmware 1.20). Proven for a simple
SFX-class effect; other effect classes are extrapolation until tested. The
pedal's own browser categorises an effect by its group byte @95, not by the
zeroed tag. One cosmetic caveat: Guitar Lab may not list such an effect in its
browser and may show a blank icon in its edit window (params still editable
there), and that may be true of any DIY effect, not just zeroed ones.

Apart from the three @122 bytes of an MS-60B+ or MS-200D+ build (a value
from a nine-row table, one per kind of effect), a built container carries no bytes from any
Zoom file at all; see docs/ip-and-licensing.md.

tools/zd2_make_effect.py uses build_template() from here to synthesize the
container the build pipeline packs your compiled code into. The other entry
points are for checking and experimenting by hand.

Pedal-safe per tools/README.md: builds and verifies local files only. It
never talks to a pedal.

Usage (from the repo root):
  .venv/bin/python3 tools/zd2_from_scratch.py --selftest       # prove it
  .venv/bin/python3 tools/zd2_from_scratch.py --demo OUT.ZD2   # emit a pair
  .venv/bin/python3 tools/zd2_from_scratch.py --recontainer IN.ZD2 OUT.ZD2
      # zero the 3 opaque fields of an existing effect (CRC recomputed,
      # DSP code untouched), normalizing a container to the proven state
"""

import argparse
import pathlib
import sys
from typing import Optional

ROOT = pathlib.Path(__file__).resolve().parent.parent
# zoom-zt2 sits at the repo root; fall back to the working directory so the
# selftest also runs from a checkout that keeps this file elsewhere.
for _cand in (ROOT / "zoom-zt2", pathlib.Path.cwd() / "zoom-zt2"):
    if _cand.is_dir():
        sys.path.insert(0, str(_cand))
        break

import crcmod        # noqa: E402
import zoomzt2       # noqa: E402

# The three undecoded fields, all zero (hardware-proven; see the docstring).
OPAQUE_HEADER_73 = bytes(73)
OPAQUE_CATEGORY_3 = bytes(3)
OPAQUE_TRAILER_16 = bytes(16)

# Effect groups, per model: the table lives in model_groups.py (no
# dependencies), so the installer reads the same table without needing
# this builder's crcmod and zoom-zt2.
from model_groups import MODEL_GROUP_NAMES  # noqa: E402

# The target word at offset 12, per model. The MS-50G+, MS-70CDR+ and
# MS-80IR+ rows are values effects of this builder have run with on a
# pedal of that model (for the MS-80IR+, files whose target was set by
# hand after the build). The MS-60B+ row is the value Zoom's own MS-60B+
# effects carry; the gain example built with it has run on one MS-60B+.
#   ms-50g+, ms-70cdr+  0x0090  the value nearly every stock effect of
#                               these two models carries
#   ms-80ir+            0x0290  the value 14 of that model's 40 stock files
#                               carry: its own bit 0x0200 (on all 40) plus
#                               the 0x0080 bit the installer requires
#   ms-60b+             0x00a0  84 of the 98 stock MS-60B+ files (the other
#                               14, the bass amps among them, carry 0x0080)
#   ms-200d+            0x0100  all 213 stock MS-200D+ files: its own bit,
#                               without 0x0080. Effects built with it have
#                               installed and run on one MS-200D+ (fw 1.20)
MODEL_TARGETS = {
    "ms-50g+":   0x0090,
    "ms-70cdr+": 0x0090,
    "ms-80ir+":  0x0290,
    "ms-60b+":   0x00a0,
    "ms-200d+":  0x0100,
}
# The three bytes at offset 122, per model and group: the value the stock
# files of that model carry for the group. The stock files use nine values,
# one per kind of effect, the same on every model; a user reads them as a
# colour (Stomphacks issue #3). A model with no row here, and a group its
# row does not list, gets 00 00 00, which every effect of this builder
# tested on the MS-50G+, MS-70CDR+ and MS-80IR+ carries. The MS-60B+ row
# lists the groups whose stock files carry ONE value (SFX: five files, a
# sixth carries 00 00 00). PREAMP and PITCH SHIFT are left out: their stock
# files carry two values.
# The MS-200D+ row: DISTORTION (3) and PREAMP (5), whose stock files carry
# one value each, and TOOL (6), whose stock files carry two (6b1687 on the
# five EQs, 3d258e on the noise gate and the noise reduction): a TOOL build
# carries 3d258e, and a TOOL file carrying it showed the noise gate's colour
# on an MS-200D+. BOOSTER (1), OVERDRIVE (2) and FUZZ (4) get 00 00 00: their
# stock files carry ae0158 as well, but the row keeps to the three groups
# builds were made in for that pedal, and a zero tag there is not tried.
MODEL_CATEGORY_TAGS = {
    "ms-60b+": {1: "3d258e", 2: "6b1687", 3: "ae0158", 5: "f80040",
                6: "ff8c00", 8: "ffe500", 9: "ffe500", 10: "b2db11",
                11: "1b9850"},
    "ms-200d+": {3: "ae0158", 5: "f80040", 6: "3d258e"},
}
DEFAULT_MODEL = "ms-70cdr+"
# The default model's table under the old name.
GROUP_NAMES = MODEL_GROUP_NAMES[DEFAULT_MODEL]


# The bit every stock effect of a model has set in its target word: the
# same table the installer (tools-pedal/pedal_diy.py) uses to refuse a file
# without the connected model's bit. A manifest "target" must keep its
# model's bit, so a build for the MS-80IR+ may say 0x0200 (a file only an
# MS-80IR+ takes) instead of 0x0290. A model with no row here builds only
# with an explicit "target", and with a warning: the installer has no rule
# for it and refuses the file unless --skip-model-check is given.
MODEL_OWN_BIT = {
    "ms-50g+":   0x0080,
    "ms-60b+":   0x0080,
    "ms-70cdr+": 0x0080,
    "ms-80ir+":  0x0200,
    "ms-200d+":  0x0100,
}
# The bits of which a target must carry at least one, as the installer
# requires: the union of MODEL_OWN_BIT.
TARGET_ANY_MODEL_BIT = 0x0080 | 0x0200 | 0x0100


def model_target(model: str = DEFAULT_MODEL,
                 target: Optional[int] = None) -> int:
    """The target word a build for `model` carries: the manifest's own
    `target` if it gives one, else the model's MODEL_TARGETS row. Raises
    ValueError for a `target` without the model's MODEL_OWN_BIT bit, and for
    a model with no row and no `target` (refused, never guessed)."""
    if target is not None:
        if not 0 < target <= 0xFFFF:
            raise ValueError(f"target 0x{target:x} is out of range "
                             f"(0x0001..0xffff)")
        bit = MODEL_OWN_BIT.get(model.lower())
        if bit is not None and not target & bit:
            raise ValueError(f"target 0x{target:04x} does not have bit "
                             f"0x{bit:04x} set, which every stock {model} "
                             f"effect has; the installer refuses such a "
                             f"file on an {model}")
        return target
    t = MODEL_TARGETS.get(model.lower())
    if t is None:
        raise ValueError(f"no target word for model {model!r} "
                         f"(known: {sorted(MODEL_TARGETS)}); give the "
                         f"manifest a \"target\" line to build for it anyway")
    return t


def target_warnings(model: str) -> list:
    """What a build for `model` must warn about: a model the installer
    has no target rule for (no MODEL_OWN_BIT row)."""
    if model.lower() in MODEL_OWN_BIT:
        return []
    return [f"the installer (tools-pedal/pedal_diy.py) has no target rule "
            f"for an {model} and refuses this file there unless "
            f"--skip-model-check is given (SAFETY.md); no build of these "
            f"tools has run on an {model}"]


def group_name(group: int, model: str = DEFAULT_MODEL) -> str:
    """The offset-111 group name a stock file of `model` carries for
    `group`; raises ValueError for an unknown model or a group that model
    does not have (refused, never guessed)."""
    table = MODEL_GROUP_NAMES.get(model.lower())
    if table is None:
        raise ValueError(f"unknown model {model!r} "
                         f"(known: {sorted(MODEL_GROUP_NAMES)})")
    name = table.get(group)
    if name is None:
        raise ValueError(f"group {group} has no category on the {model}: "
                         f"its groups are {sorted(table)} "
                         f"(docs/effect-ids.md)")
    return name


def category_tag(group: int, model: str = DEFAULT_MODEL) -> bytes:
    """The three bytes a build for `model` carries at offset 122 for
    `group`: the model's MODEL_CATEGORY_TAGS value, else 00 00 00."""
    tag = MODEL_CATEGORY_TAGS.get(model.lower(), {}).get(group)
    return bytes.fromhex(tag) if tag else OPAQUE_CATEGORY_3

# The standard DIY icon geometry: two frames, 72x97 (browser tile) and
# 102x128 (edit view). The container's ICON section carries one 72x97 frame.
ICON_FRAMES = [(72, 97), (102, 128)]
ICON_TILE_BYTES = 72 * (((97 - 1) >> 3) + 1)     # 936


def crc32_zd2(data: bytes) -> int:
    """CRC recipe re-expressed from mungewell/zoom-zt2 decode_effect.py (MIT).
    Spans data[12:-16]: covers neither magic/length/checksum nor trailer."""
    c = crcmod.Crc(0x104C11DB7, rev=True, initCrc=0x00000000, xorOut=0xFFFFFFFF)
    c.update(data[12:-16])
    return c.crcValue ^ 0xFFFFFFFF


def build_zic(frames) -> bytes:
    """A complete ZIC, from scratch. frames = [(width, height, bitmap), ...].

    Layout (fully decoded, per zoom-zt2's convert_zic.py):
        "ZBMP" | u32 descriptor-block length | per frame: u16 w, u16 h
               | zero entries padding the block to 24 bytes
               | then each frame's 1-bit bitmap, w * ceil(h/8) bytes

    The descriptor block is always the stock 24-byte table (length 0x18 in
    every stock ZIC): the real entries first, zero entries after. The first
    zero entry is not just padding, it is the terminator the convert_zic.py
    parser stops at. Without it the parser reads on into bitmap data and
    fails on any drawn icon (all-zero blank bitmaps mask the bug, which is
    how it once slipped through this file's selftest).
    """
    desc = b"".join(w.to_bytes(2, "little") + h.to_bytes(2, "little")
                    for w, h, _ in frames)
    if len(desc) > 20:
        raise ValueError("more than 5 frames leaves no room for the zero "
                         "terminator entry in the 24-byte descriptor table")
    desc = desc.ljust(24, b"\x00")
    out = b"ZBMP" + len(desc).to_bytes(4, "little") + desc
    for w, h, bmp in frames:
        stripes = ((h - 1) >> 3) + 1
        want = w * stripes
        if len(bmp) != want:
            raise ValueError(f"frame {w}x{h} needs {want} bytes, got {len(bmp)}")
        out += bmp
    return out


def blank_zic() -> bytes:
    """The standard two-frame DIY ZIC with blank bitmaps, ready to draw on."""
    return build_zic([(w, h, bytes(w * (((h - 1) >> 3) + 1)))
                      for w, h in ICON_FRAMES])


def build_zd2(*, blob: bytes, name: str, groupname: str, group: int, eid: int,
              version: str = "1.00", target: int = 0x0090,
              icon: bytes = b"", txe1: str = "", txj1: bytes = b"",
              info: bytes = bytes(16), dspload: float = 8.0,
              prme: bytes = b"", prmj: bytes = b"",
              header73: bytes = OPAQUE_HEADER_73,
              category3: bytes = OPAQUE_CATEGORY_3,
              trailer16: bytes = OPAQUE_TRAILER_16) -> bytes:
    """A complete ZD2 container, from scratch. No stock file is read."""
    c = zoomzt2.Container()
    c.length = 0                      # patched below
    c.checksum = 0                    # patched below
    c.target = target
    c.unknown = header73
    c.version = version
    c.group = group
    c.id = eid
    c.name = name
    c.namepad = bytes(10 - len(name))
    c.groupname = groupname
    # the build pads the name to its 11 bytes; an 11-character name
    # ("PITCH SHIFT" on the MS-60B+) fills them with no NUL, as in stock
    c.grouppad = bytes(max(0, 10 - len(groupname)))
    c.unknown4 = category3

    # TXE1's description is an IfThenElse gated on a Peek. On BUILD a Peek
    # yields None, so it takes the Bytes branch; pass bytes, not str.
    txe1_b = txe1.encode("ascii") if isinstance(txe1, str) else txe1
    c.ICON = zoomzt2.Container(length=len(icon), data=icon)
    c.TXJ1 = zoomzt2.Container(length=len(txj1), data=txj1)
    c.TXE1 = zoomzt2.Container(length=len(txe1_b), description=txe1_b)
    c.INFO = zoomzt2.Container(length=len(info) + 4, data=info,
                               dspload=dspload)
    c.DATA = zoomzt2.Container(length=len(blob), data=blob)
    c.INF2 = None
    c.CCOE = None
    # grammar field names differ: PRMJ carries bytes in "data"; PRME carries
    # a str in "xml" (PaddedString: building it with bytes raises inside
    # the grammar's Optional(), which silently DROPS the whole section, so
    # normalize to str here).
    prme_s = prme.decode("ascii") if isinstance(prme, bytes) else prme
    c.PRMJ = (zoomzt2.Container(length=len(prmj), data=prmj) if prmj else None)
    c.PRME = (zoomzt2.Container(length=len(prme_s), xml=prme_s)
              if prme_s else None)
    c.unknown5 = trailer16

    raw = zoomzt2.ZD2.build(c)
    raw = bytearray(raw)
    # @4 is NOT a file length: every stock ZD2 across five pedal models
    # carries the constant 120 here. This builder used to stamp the built
    # size instead, and because the pipeline packs sections into a template
    # afterwards, shipped files carried a stale template size in this
    # field. No stock file ever carries anything but 120; write 120.
    raw[4:8] = (120).to_bytes(4, "little")
    raw[8:12] = crc32_zd2(bytes(raw)).to_bytes(4, "little")   # checksum
    return bytes(raw)


def verify_envelope(raw: bytes, model: Optional[str] = None,
                    target: Optional[int] = None,
                    group: Optional[int] = None) -> list:
    """Assert the stock-corpus envelope invariants on a built container;
    raises ValueError on violation, and returns the warnings to print.

    With `model`, the file must also carry exactly that model's target word
    (model_target: the manifest's `target` if it gives one, else
    MODEL_TARGETS), the group name that model's table gives its group
    byte, and the bytes @122 category_tag() gives it. A file built for the
    MS-80IR+ that says 0x0090, or "MODULATION" for its group 6, says it is
    for another pedal, and fails the build.

    `group` is the header group byte the build asked for (a manifest with
    "one_id", or its own "group"); the file must carry exactly it. Without
    it the file's group byte must equal its id's top byte.

    The target must have bit 0x0080, 0x0200 or 0x0100 set, as the installer
    requires; for a model with no MODEL_OWN_BIT row that is a warning
    (target_warnings), not an error.

    Every stock ZD2 satisfies the model-free checks, and the installer
    refuses to upload a file that does not (pedal_diy check_envelope).
    Checking at build time too catches a builder regression the moment it
    happens, not at the pedal.
    """
    errs, warns = [], []
    unruled = model is not None and model.lower() not in MODEL_OWN_BIT
    if model is not None:
        warns += target_warnings(model)
    if len(raw) < 144 or raw[:4] != b"ZDLF":
        errs.append("bad magic or truncated")
    else:
        if int.from_bytes(raw[4:8], "little") != 120:
            errs.append("header @4 is %d, not the stock constant 120"
                        % int.from_bytes(raw[4:8], "little"))
        if int.from_bytes(raw[8:12], "little") != crc32_zd2(raw):
            errs.append("checksum does not validate")
        if not int.from_bytes(raw[12:16], "little") & TARGET_ANY_MODEL_BIT:
            msg = ("target 0x%04x has none of the bits 0x0080, 0x0200 and "
                   "0x0100, so the installer refuses it"
                   % int.from_bytes(raw[12:16], "little"))
            (warns if unruled else errs).append(msg)
        if model is not None:
            try:
                want_t = model_target(model, target)
                want_g = group_name(raw[95], model)
            except ValueError as e:
                errs.append(str(e))
            else:
                got_t = int.from_bytes(raw[12:16], "little")
                if got_t != want_t:
                    errs.append("target 0x%04x is not the %s's 0x%04x"
                                % (got_t, model, want_t))
                got_g = raw[111:122].split(b"\x00", 1)[0].decode(
                    "ascii", "replace")
                if got_g != want_g:
                    errs.append("group name %r is not the %s's %r for "
                                "group %d" % (got_g, model, want_g, raw[95]))
                want_c = category_tag(raw[95], model)
                if raw[122:125] != want_c:
                    errs.append("bytes @122 are %s, not the %s's %s for "
                                "group %d" % (raw[122:125].hex(), model,
                                              want_c.hex(), raw[95]))
        if raw[93:95] != b"\x00\x00" or raw[125:128] != b"\x00\x00\x00":
            errs.append("constant-zero header bytes (@93..94 / @125..127) "
                        "are not zero")
        if group is None:
            if raw[95] != raw[99]:
                errs.append("group byte @95 (the browser group) does not "
                            "match the id's top byte @99, and the build "
                            "named no group")
        elif raw[95] != group:
            errs.append("group byte @95 is %d, the build asked for %d"
                        % (raw[95], group))
        nm = raw[100:111]
        if nm[0] == 0 or not all(0x20 <= b < 0x7F
                                 for b in nm.split(b"\x00", 1)[0]):
            errs.append("effect name is empty or not printable ASCII")
        if not all(0x20 <= b < 0x7F for b in raw[89:93]):
            errs.append("version @89 is not 4 printable ASCII bytes")
        off = 128
        while off + 8 <= len(raw) - 16:
            tag = raw[off:off + 4]
            if not tag.isalnum():
                errs.append("section walk hit a non-tag at offset %d" % off)
                break
            off += 8 + int.from_bytes(raw[off + 4:off + 8], "little")
        else:
            if off != len(raw) - 16:
                errs.append("sections end at %d but the trailer starts at "
                            "%d" % (off, len(raw) - 16))
    if errs:
        raise ValueError("container envelope out of invariant: "
                         + "; ".join(errs))
    return warns


def verify_zic(raw: bytes) -> None:
    """Assert the stock-corpus structural invariants on a built ZIC icon;
    raises ValueError on violation. Every stock icon satisfies these
    (verified across the stock corpus): ZBMP magic, a sane descriptor
    block, at least one leading frame, bitmaps tiling the file exactly.
    The pedal parses the icon too, so the installer refuses one that
    fails; checking at build time catches the regression at the desk."""
    errs = []
    if len(raw) < 12 or raw[:4] != b"ZBMP":
        errs.append("bad magic or truncated")
    else:
        dlen = int.from_bytes(raw[4:8], "little")
        if dlen % 4 != 0 or not 8 <= dlen <= 64 or len(raw) < 8 + dlen:
            errs.append("descriptor block length %d is out of range" % dlen)
        else:
            frames = []
            for i in range(dlen // 4):
                w = int.from_bytes(raw[8 + 4 * i:10 + 4 * i], "little")
                h = int.from_bytes(raw[10 + 4 * i:12 + 4 * i], "little")
                if w == 0 or h == 0:
                    break
                frames.append((w, h))
            if not frames or any(w > 256 or h > 256 for w, h in frames):
                errs.append("no frames, or a frame dimension out of range")
            else:
                total = 8 + dlen + sum(w * (((h - 1) >> 3) + 1)
                                       for w, h in frames)
                if total != len(raw):
                    errs.append("bitmaps end at %d but the file is %d "
                                "bytes" % (total, len(raw)))
    if errs:
        raise ValueError("icon structure out of invariant: "
                         + "; ".join(errs))


def build_template(*, name: str, eid: int, version: str = "1.00",
                   model: str = DEFAULT_MODEL,
                   target: Optional[int] = None,
                   group: Optional[int] = None) -> bytes:
    """The container template zd2_make_effect.py packs a build into.

    Every section the finalize step later rewrites (identity, PRME/PRMJ,
    TXE1/TXJ1, ICON pixels, INFO, DATA) is present with a placeholder, so
    the pipeline's existing pack-and-finalize flow works unchanged; it
    just starts from a container that contains nothing from Zoom. `model`
    picks the group name (MODEL_GROUP_NAMES), the target word
    (MODEL_TARGETS) and the bytes at offset 122 (MODEL_CATEGORY_TAGS); the
    finalize step keeps all three. An unknown model, a group the model
    lacks, or a model with no target row raises ValueError. `target` is the
    manifest's own choice (model_target).

    `group` is the header group byte, for an effect that keeps one id on
    every model while its group follows the model. Without it the group is
    the id's top byte, so a caller that names none gets the same bytes as
    before.
    """
    asked = group is not None
    if not asked:
        group = (eid >> 24) & 0xFF
    try:
        groupname = group_name(group, model)
        target = model_target(model, target)
    except ValueError as e:
        raise ValueError((f"group {group}" if asked else f"id 0x{eid:08x}")
                         + f": {e}") from None
    placeholder = b'{  \r\n\t"Parameters":[  \r\n\r\n\t]\r\n}'
    return build_zd2(
        blob=b"\x7fELF" + bytes(60),          # stand-in; the pack replaces it
        name=name[:10], groupname=groupname, group=group, eid=eid,
        version=version, target=target,
        category3=category_tag(group, model),
        icon=bytes(ICON_TILE_BYTES),          # blank tile; finalize swaps in
        txe1="-",                             # the drawn frame by size match
        txj1=b"-\0",
        prme=placeholder, prmj=placeholder)


def recontainer(src: pathlib.Path, dst: pathlib.Path) -> int:
    """Zero the 3 opaque fields of an existing effect and recompute the CRC.

    Byte surgery on the original file, not a reconstruction: by
    construction it changes ONLY the 92 opaque bytes plus the CRC that
    covers them. The result is the hardware-proven zeroed configuration.

    The three field offsets are fixed: the header is a constant length
    because the name and groupname regions are always 11 bytes each.
      unknown   @16   73 bytes  (flag block)
      unknown4  @122   3 bytes  (effect-category tag)
      unknown5  last  16 bytes  (trailer; not covered by the CRC)
    """
    a = bytearray(src.read_bytes())
    orig = bytes(a)

    # sanity-check the fixed offsets against the grammar before touching bytes
    p = zoomzt2.ZD2.parse(orig)
    assert bytes(a[16:89]) == bytes(p.unknown), "unknown@16 offset mismatch"
    assert bytes(a[122:125]) == bytes(p.unknown4), "unknown4@122 offset mismatch"
    assert bytes(a[-16:]) == bytes(p.unknown5), "trailer offset mismatch"

    a[16:89] = OPAQUE_HEADER_73          # unknown
    a[122:125] = OPAQUE_CATEGORY_3       # unknown4 (category tag)
    a[-16:] = OPAQUE_TRAILER_16          # unknown5 (trailer)
    a[8:12] = crc32_zd2(bytes(a)).to_bytes(4, "little")   # recompute checksum
    dst.write_bytes(bytes(a))

    diffs = [i for i in range(len(orig)) if orig[i] != a[i]]
    expected = (set(range(8, 12)) | set(range(16, 89))
                | set(range(122, 125)) | set(range(len(a) - 16, len(a))))
    stray = [i for i in diffs if i not in expected]
    back = zoomzt2.ZD2.parse(bytes(a))
    crc_ok = int.from_bytes(a[8:12], "little") == crc32_zd2(bytes(a))
    code_ok = (not p.DATA) or bytes(back.DATA.data) == bytes(p.DATA.data)

    print(f"re-containered {src.name} -> {dst.name}")
    print(f"  size unchanged: {len(orig)} B")
    print(f"  bytes changed: {len(diffs)} (92 opaque + up to 4 CRC), "
          f"all expected: {'YES' if not stray else f'NO, STRAY {stray[:8]}'}")
    print(f"  DSP code byte-identical: {'YES' if code_ok else 'NO'}")
    print(f"  CRC validates: {'YES' if crc_ok else 'NO'}")
    print(f"  parses back:   YES (id 0x{back.id:08x}, name {back.name!r})")
    ok = crc_ok and code_ok and not stray
    print(f"\n  {'READY' if ok else 'FAILED: do not install'}")
    return 0 if ok else 1


def selftest() -> int:
    print("== ZD2 / ZIC from-scratch selftest (no stock file is opened) ==\n")
    ok = True

    # --- ZIC ---------------------------------------------------------------
    # Two cases: blank bitmaps, and drawn bitmaps (0xff fill, like the
    # inverted frame the pipeline draws). The drawn case is the one that
    # catches a missing zero terminator in the descriptor table: the parser
    # reads entries until it meets a zero width, so without the terminator
    # it runs into bitmap data. All-zero blank bitmaps stop it by luck,
    # which is exactly how the bug once passed this selftest.
    import convert_zic
    for label, fill in (("blank", 0x00), ("drawn", 0xFF)):
        frames = [(72, 97, bytes([fill]) * (72 * 13)),
                  (102, 128, bytes([fill]) * (102 * 16))]
        zic = build_zic(frames)
        back = convert_zic.ZIC.parse(zic)
        got = [(i.width, i.height) for i in back.icons]
        bmps_ok = all(bytes(back.datas[i].data) == frames[i][2]
                      for i in range(len(frames)))
        desc_ok = zic[4:8] == (24).to_bytes(4, "little")
        zic_ok = got == [(72, 97), (102, 128)] and bmps_ok and desc_ok
        print(f"ZIC   built {len(zic):5d} B from scratch ({label} bitmaps) "
              f"-> reparsed frames {got}")
        print(f"      {'PASS' if zic_ok else 'FAIL'}: parses back, bitmaps "
              "intact, stock 24-byte descriptor\n")
        ok &= zic_ok

    # --- ZD2 ---------------------------------------------------------------
    blob = b"\x7fELF" + bytes(60)        # a synthetic stand-in payload
    zd2 = build_zd2(blob=blob, name="Scratch", groupname="SFX", group=7,
                    eid=0x07000F7F, txe1="Built from scratch.",
                    prme=b'{"Parameters":[]}')
    parsed = zoomzt2.ZD2.parse(zd2)
    crc_ok = int.from_bytes(zd2[8:12], "little") == crc32_zd2(zd2)
    rt_ok = zoomzt2.ZD2.build(parsed) == zd2
    data_ok = bytes(parsed.DATA.data) == blob
    id_ok = parsed.id == 0x07000F7F and parsed.name == "Scratch"
    opaque_zero = (bytes(parsed.unknown) == bytes(73)
                   and bytes(parsed.unknown4) == bytes(3)
                   and bytes(parsed.unknown5) == bytes(16))
    env_ok = (int.from_bytes(zd2[4:8], "little") == 120
              and int.from_bytes(zd2[12:16], "little") == 0x0090)

    print(f"ZD2   built {len(zd2):5d} B from scratch")
    for label, good in (("parses back", True), ("CRC validates", crc_ok),
                        ("round-trips byte-exact", rt_ok),
                        ("payload preserved", data_ok),
                        ("identity preserved", id_ok),
                        ("the 3 opaque fields are all zero", opaque_zero),
                        ("@4 = 120 and target = 0x0090, the stock-corpus "
                         "constants", env_ok)):
        print(f"      {'PASS' if good else 'FAIL'}: {label}")
        ok &= good

    # --- the pipeline template ----------------------------------------------
    tpl = build_template(name="Gain", eid=0x07000F0A, version="1.00")
    tp = zoomzt2.ZD2.parse(tpl)
    t_crc = int.from_bytes(tpl[8:12], "little") == crc32_zd2(tpl)
    t_rt = zoomzt2.ZD2.build(tp) == tpl
    missing = [s for s in ("ICON", "TXJ1", "TXE1", "INFO", "DATA",
                           "PRMJ", "PRME") if tp.get(s) is None]
    t_sects = not missing
    if missing:
        print(f"      (missing sections: {missing})")
    t_zero = (bytes(tp.unknown) == bytes(73)
              and bytes(tp.unknown4) == bytes(3)
              and bytes(tp.unknown5) == bytes(16))
    t_grp = tp.group == 7 and tp.groupname == "SFX"
    t_env = (int.from_bytes(tpl[4:8], "little") == 120
             and int.from_bytes(tpl[12:16], "little") == 0x0090)
    print(f"\nTPL   built {len(tpl):5d} B pipeline template (build_template)")
    for label, good in (("CRC validates", t_crc),
                        ("round-trips byte-exact", t_rt),
                        ("every finalize-rewritten section present", t_sects),
                        (f"ICON placeholder is the {ICON_TILE_BYTES}-byte "
                         "tile", tp.ICON.length == ICON_TILE_BYTES),
                        ("group derived from the id (7 -> SFX)", t_grp),
                        ("the 3 opaque fields are all zero", t_zero),
                        ("@4 = 120 and target = 0x0090, the stock-corpus "
                         "constants", t_env)):
        print(f"      {'PASS' if good else 'FAIL'}: {label}")
        ok &= good

    # --- group names and target words per model -----------------------------
    def refused(fn):
        try:
            fn()
            return False
        except ValueError:
            return True

    def env_refused(raw, model, target=None):
        try:
            verify_envelope(raw, model, target)
            return False
        except ValueError:
            return True

    def retarget(raw: bytes, target: int) -> bytes:
        b = bytearray(raw)
        b[12:14] = target.to_bytes(2, "little")
        b[8:12] = crc32_zd2(bytes(b)).to_bytes(4, "little")
        return bytes(b)

    def retag(raw: bytes, tag: bytes) -> bytes:
        b = bytearray(raw)
        b[122:125] = tag
        b[8:12] = crc32_zd2(bytes(b)).to_bytes(4, "little")
        return bytes(b)

    g4 = zoomzt2.ZD2.parse(build_template(name="G4", eid=0x04001000,
                                          model="ms-50g+"))
    tdef = build_template(name="Tdef", eid=0x06001000)
    t80 = build_template(name="T80", eid=0x06001000, model="ms-80ir+")
    a80 = build_template(name="A80", eid=0x04001000, model="ms-80ir+")
    o80 = build_template(name="O80", eid=0x06001000, model="ms-80ir+",
                         target=0x0200)
    p80 = zoomzt2.ZD2.parse(t80)
    print("\nMODEL group names and target words per pedal model")
    for label, good in (
            ("group 4 is PREAMP on the MS-50G+ (never AMP)",
             group_name(4, "ms-50g+") == "PREAMP"
             and g4.groupname == "PREAMP"),
            ("DRIVE (3) and PREAMP (4) are groups on the MS-70CDR+ too",
             group_name(3) == "DRIVE" and group_name(4) == "PREAMP"),
            ("a group the model lacks is refused (5 and 11 on the "
             "MS-70CDR+)",
             refused(lambda: group_name(5))
             and refused(lambda: group_name(11))),
            ("an unknown model is refused, in the template too",
             refused(lambda: group_name(4, "ms-9z+"))
             and refused(lambda: build_template(name="X", eid=0x06001000,
                                                model="ms-9z+"))),
            ("the default template says target 0x0090 and MODULATION for "
             "group 6",
             int.from_bytes(tdef[12:16], "little") == 0x0090
             and zoomzt2.ZD2.parse(tdef).groupname == "MODULATION"),
            ("an MS-80IR+ template says target 0x0290 and TOOL for group 6, "
             "AMP for group 4",
             int.from_bytes(t80[12:16], "little") == 0x0290
             and p80.groupname == "TOOL"
             and zoomzt2.ZD2.parse(a80).groupname == "AMP"),
            ("a group the MS-80IR+ lacks is refused (7 is SFX elsewhere)",
             refused(lambda: build_template(name="S", eid=0x07001000,
                                            model="ms-80ir+"))),
            ("both pass the model-free envelope check; each passes its own "
             "model's",
             not env_refused(t80, None) and not env_refused(tdef, None)
             and not env_refused(t80, "ms-80ir+")
             and not env_refused(tdef, "ms-70cdr+")),
            ("a 0x0090 file is refused as an MS-80IR+ build, and a 0x0290 "
             "file as an MS-70CDR+ build",
             env_refused(tdef, "ms-80ir+") and env_refused(t80, "ms-70cdr+")),
            ("an MS-80IR+ file whose target lost 0x0200 is refused by the "
             "model check (its checksum is valid)",
             not env_refused(retarget(t80, 0x0090), None)
             and env_refused(retarget(t80, 0x0090), "ms-80ir+")),
            ("a manifest target 0x0200 builds an MS-80IR+-only file that "
             "passes the model-free check and its own model's (with that "
             "target), with no warning",
             int.from_bytes(o80[12:16], "little") == 0x0200
             and not env_refused(o80, None)
             and verify_envelope(o80, "ms-80ir+", 0x0200) == []),
            ("that file is refused as an MS-80IR+ build without the target "
             "(0x0290 expected) and as an MS-70CDR+ build",
             env_refused(o80, "ms-80ir+") and env_refused(o80, "ms-70cdr+")),
            ("a manifest target without the model's own bit is refused "
             "(0x0090 for the MS-80IR+, 0x0200 for the MS-70CDR+), and so "
             "is 0 and a value above 0xffff",
             refused(lambda: build_template(name="X", eid=0x06001000,
                                            model="ms-80ir+", target=0x0090))
             and refused(lambda: build_template(name="X", eid=0x06001000,
                                                target=0x0200))
             and refused(lambda: model_target("ms-80ir+", 0))
             and refused(lambda: model_target("ms-80ir+", 0x10200))),
            ("a model the installer has no rule for gets a warning",
             target_warnings("ms-80ir+") == []
             and target_warnings("ms-200d+") == []
             and len(target_warnings("ms-9z+")) == 1)):
        print(f"      {'PASS' if good else 'FAIL'}: {label}")
        ok &= good

    # --- the MS-60B+: its own target, group table and @122 tags --------------
    f60 = build_template(name="F60", eid=0x02001000, model="ms-60b+")
    p60 = build_template(name="P60", eid=0x07001000, model="ms-60b+")
    a60 = build_template(name="A60", eid=0x05001000, model="ms-60b+")
    f70 = build_template(name="F70", eid=0x02001000)
    print("\nMS-60B+ target, group names and @122 tags")
    for label, good in (
            ("an MS-60B+ template says target 0x00a0, FILTER for group 2, "
             "and carries 6b1687 @122",
             int.from_bytes(f60[12:16], "little") == 0x00a0
             and zoomzt2.ZD2.parse(f60).groupname == "FILTER"
             and f60[122:125] == bytes.fromhex("6b1687")),
            ("it round-trips byte-exact and its CRC validates",
             zoomzt2.ZD2.build(zoomzt2.ZD2.parse(f60)) == f60
             and int.from_bytes(f60[8:12], "little") == crc32_zd2(f60)),
            ("group 7 is PITCH SHIFT, its 11 bytes unterminated as in "
             "stock, and carries 00 00 00 (two stock values); group 5 is "
             "BASS AMP and carries f80040",
             zoomzt2.ZD2.parse(p60).groupname == "PITCH SHIFT"
             and p60[111:122] == b"PITCH SHIFT"
             and zoomzt2.ZD2.parse(a60).groupname == "BASS AMP"
             and p60[122:125] == bytes(3)
             and a60[122:125] == bytes.fromhex("f80040")),
            ("every other model's builds keep @122 zero",
             all(category_tag(g, mdl) == bytes(3)
                 for mdl in ("ms-50g+", "ms-70cdr+", "ms-80ir+")
                 for g in range(256))
             and f70[122:125] == bytes(3) and t80[122:125] == bytes(3)),
            ("every tag is a row of the nine-value category table",
             all(t in ("3d258e", "6b1687", "ae0158", "d3014c", "f80040",
                       "ff8c00", "ffe500", "b2db11", "1b9850")
                 for tags in MODEL_CATEGORY_TAGS.values()
                 for t in tags.values())),
            ("it passes the model-free check and its own model's",
             not env_refused(f60, None) and not env_refused(f60, "ms-60b+")
             and not env_refused(a60, "ms-60b+")),
            ("an MS-60B+ file is refused as an MS-70CDR+ build, and a "
             "guitar file as an MS-60B+ build",
             env_refused(f60, "ms-70cdr+") and env_refused(f70, "ms-60b+")),
            ("an MS-60B+ file whose @122 tag was zeroed, or a guitar file "
             "given one, is refused by the model check (checksum valid)",
             env_refused(retag(f60, bytes(3)), "ms-60b+")
             and not env_refused(retag(f60, bytes(3)), None)
             and env_refused(retag(f70, bytes.fromhex("6b1687")),
                             "ms-70cdr+"))):
        print(f"      {'PASS' if good else 'FAIL'}: {label}")
        ok &= good

    # --- the MS-200D+: its own target bit, group table and @122 tags ---------
    t200 = build_template(name="T200", eid=0x06001000, model="ms-200d+")
    d200 = build_template(name="D200", eid=0x03001000, model="ms-200d+")
    a200 = build_template(name="A200", eid=0x05001000, model="ms-200d+")
    b200 = build_template(name="B200", eid=0x01001000, model="ms-200d+")
    print("\nMS-200D+ target, group names and @122 tags")
    for label, good in (
            ("an MS-200D+ template says target 0x0100, TOOL for group 6, "
             "and carries 3d258e @122",
             int.from_bytes(t200[12:16], "little") == 0x0100
             and zoomzt2.ZD2.parse(t200).groupname == "TOOL"
             and t200[122:125] == bytes.fromhex("3d258e")),
            ("it round-trips byte-exact and its CRC validates",
             zoomzt2.ZD2.build(zoomzt2.ZD2.parse(t200)) == t200
             and int.from_bytes(t200[8:12], "little") == crc32_zd2(t200)),
            ("group 3 is DISTORTION with ae0158, group 5 PREAMP with "
             "f80040, group 1 BOOSTER with 00 00 00",
             zoomzt2.ZD2.parse(d200).groupname == "DISTORTION"
             and d200[122:125] == bytes.fromhex("ae0158")
             and zoomzt2.ZD2.parse(a200).groupname == "PREAMP"
             and a200[122:125] == bytes.fromhex("f80040")
             and zoomzt2.ZD2.parse(b200).groupname == "BOOSTER"
             and b200[122:125] == bytes(3)),
            ("a group the MS-200D+ lacks is refused (7, and 29, the engine "
             "files' group)",
             refused(lambda: build_template(name="S", eid=0x07001000,
                                            model="ms-200d+"))
             and refused(lambda: build_template(name="S", eid=0x1D001000,
                                                model="ms-200d+"))),
            ("it passes the model-free check (bit 0x0100, no 0x0080) and "
             "its own model's",
             not env_refused(t200, None) and not env_refused(t200, "ms-200d+")
             and not env_refused(d200, "ms-200d+")
             and not env_refused(a200, "ms-200d+")),
            ("an MS-200D+ file is refused as an MS-70CDR+ or MS-80IR+ "
             "build, and a guitar or MS-80IR+ file as an MS-200D+ build",
             env_refused(t200, "ms-70cdr+") and env_refused(t200, "ms-80ir+")
             and env_refused(tdef, "ms-200d+")
             and env_refused(t80, "ms-200d+")),
            ("an MS-200D+ file whose @122 tag was zeroed is refused by the "
             "model check (checksum valid)",
             env_refused(retag(t200, bytes(3)), "ms-200d+")
             and not env_refused(retag(t200, bytes(3)), None)),
            ("a manifest target without bit 0x0100 is refused for the "
             "MS-200D+; 0x0100 itself is taken",
             refused(lambda: model_target("ms-200d+", 0x0090))
             and model_target("ms-200d+", 0x0100) == 0x0100)):
        print(f"      {'PASS' if good else 'FAIL'}: {label}")
        ok &= good

    print("\n" + ("SELFTEST PASSED" if ok else "SELFTEST FAILED"))
    return 0 if ok else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--demo", metavar="OUT.ZD2")
    ap.add_argument("--recontainer", nargs=2, metavar=("IN.ZD2", "OUT.ZD2"),
                    help="rebuild an effect's container with the 3 opaque "
                         "fields zeroed (CRC recomputed, code untouched)")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(selftest())
    if a.recontainer:
        sys.exit(recontainer(pathlib.Path(a.recontainer[0]),
                             pathlib.Path(a.recontainer[1])))
    if a.demo:
        out = pathlib.Path(a.demo)
        out.write_bytes(build_zd2(blob=b"\x7fELF" + bytes(60), name="Scratch",
                                  groupname="SFX", group=7, eid=0x07000F7F))
        out.with_suffix(".ZIC").write_bytes(blank_zic())
        print(f"wrote {out} and {out.with_suffix('.ZIC')}; no stock file "
              "opened")
        sys.exit(0)
    ap.print_help()


if __name__ == "__main__":
    main()
