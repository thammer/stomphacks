#!/usr/bin/env python3
"""Build a ZD2 effect for an MS Plus pedal from a C kernel and a manifest.json.

The manifest's "model" line picks the pedal model the file is for:
"ms-70cdr+" (the default) and "ms-50g+" share one file; "ms-60b+" and
"ms-80ir+" each get their own (docs/building-effects.md). A "models" list
instead builds one file per model into build/<model>/, each with that
model's group number as the id's top byte, or, with "one_id": true, with
one id on every model and the group number in the header only
(expand_models below; the offline checks: --selftest).

You write the audio kernel in C and describe the effect (name, id, knobs,
defaults) in a manifest.json; this tool compiles the kernel with the TI
C6000 compiler, assembles a complete ZD2 container and a ZIC icon, verifies
the result, and writes a build/REPORT.md. The container and the icon are
synthesized from scratch (tools/zd2_from_scratch.py); nothing from a stock
effect file enters the build. Local build and verification only: it talks to
no pedal and opens no MIDI port.

Usage (from the repo root):
    .venv/bin/python3 tools/zd2_make_effect.py effects/gain/manifest.json

The default and recommended scaffold is "cleanroom": the whole DSP blob is
generated from assembly written to the documented ABI
(tools/zd2_scaffold.py, docs/zd2-abi.md). Its output contains no Zoom code
and is MIT-shareable. This is the path the gain example uses and the one
this repo supports out of the box.

What the cleanroom path does:
  1. Generates sh_params.h (a param -> coefficient-slot map) and compiles
     the kernel C.
  2. Generates the whole blob: the entry points, the parameter table, one
     edit handler per knob (get-param -> scale by 1/max -> coeff[slot]), the
     coefficient table seeded with the manifest defaults, and the init state
     memset sized to the manifest (up to 192 bytes).
  3. Synthesizes a from-scratch container template (tools/zd2_from_scratch.py)
     and assembles, links and packs via tools/build_zd2_from_asm.sh.
  4. Verifies: the loader accepts only ABS32/ABS_L16/ABS_H16 relocations, the
     parameter table matches the manifest, the compiled .audio passes the
     safe-DSP checks, the container CRC is valid and the file round-trips.
  5. Stamps identity (id/name), writes the PRME/PRMJ parameter JSON and the
     TXE1/TXJ1 description, strips DWARF/.symtab/.strtab from the shipped
     blob (manifest "strip", default true; the intermediates keep symbols),
     recomputes the CRC.
  6. Draws a fresh icon (all pixels drawn here) into a ZIC.
  7. Writes build/REPORT.md.

Coefficient slot policy (docs/zd2-abi.md): coeff[0] and coeff[1] are the
firmware bypass crossfade pair and coeff[4] is the host master scale, so
none of those are assigned to a knob. coeff[3] is zeroed by the firmware
every time the tuner closes and coeff[2] is the stock output-level
convention, so neither is handed out by default either (an explicit "slot"
can still ask for them, with a warning). Knobs without a "slot" get [5],
[6], ... [14] in order: up to 10.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
# TI C6000 install root: the ZOOM_TI_CGT env var overrides it; else the
# newest install in the platform's standard location (tools/ti_cgt_root.py:
# /Applications/ti, /opt/ti or $HOME/ti, C:/programs or C:/ti). The root
# found is handed to build_zd2_from_asm.sh as its --ti-cgt= argument.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ti_cgt_root import ti_cgt_root  # noqa: E402
TI = ti_cgt_root() / "bin"
# venv interpreter differs by OS: Scripts/python.exe on Windows, bin/python3
# elsewhere.
PY = ROOT / (".venv/Scripts/python.exe" if os.name == "nt"
             else ".venv/bin/python3")

sys.path.insert(0, str(ROOT / "zoom-zt2"))

# Loader-accepted relocation types (docs/zd2-abi.md): the loader accepts
# only these three, so anything else must fail the build.
OK_RELOC_TYPES = {0x01: "R_C6000_ABS32",
                  0x09: "R_C6000_ABS_L16",
                  0x0A: "R_C6000_ABS_H16"}

# Free coefficient slots, in assignment order, for params that carry no
# explicit "slot". coeff[0]/[1] = the bypass crossfade pair (host ramps),
# coeff[4] = the host master scale; all three are off limits. coeff[3] is
# also kept out of the default order: the pedal firmware writes a zero into
# it every time the tuner closes, so a knob living there silently loses its
# setting after any tuner use. coeff[2] is the stock output-level convention
# and is likewise not handed out by default. Both stay reachable through an
# explicit "slot" (the build prints a warning). The default order is
# therefore [5..14]: up to 10 params. The scaffold's _Coe/init-memcpy are
# 16 words / 64 B.
FREE_COEFF_SLOTS = [5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
UNSAFE_DEFAULT_SLOTS = {2: "the stock output-level convention slot",
                        3: "the slot the firmware zeroes at tuner close"}

# Selector value-label tables (manifest "values"). The generated GetString
# function copies one fixed-stride entry to the host's display buffer, so the
# stride bounds the label length: 8 bytes = up to 7 chars + NUL. The pedal's
# own UI truncates names/values past 5 chars unless the parameter is
# selected, so 5 is the practical ceiling and longer labels only warn. Stock
# effects use the same fixed-stride idiom.
VALUE_STRIDE = 8          # bytes per label; 2 word-copies, word-aligned
VALUE_MAX_CHARS = VALUE_STRIDE - 1
VALUE_UI_CHARS = 5        # past this the pedal truncates the on-screen text

STATE_BYTES_FLOOR = 16    # stock init zeroes this much regardless
STATE_BYTES_MAX = 192     # proven floor of the firmware per-slot scratch
AUDIO_MAX_BYTES = 1472    # largest stock .audio (corpus census)
AUDIO_ADDR = 0x7800

CALLEE_SAVED = ["A10", "A11", "A12", "A13", "A14", "A15",
                "B10", "B11", "B12", "B13", "B14"]

# The host smoothing service rate stock VOL/Bal register (docs/zd2-abi.md
# ctx word 4): 0x3a77c5f5 ~= 9.456e-4 as float32.
SMOOTH_RATE_HEX = 0x3A77C5F5
# Stock int32/Q31 smooth rate (ctx+24 / word 6 smooth_i32; docs/zd2-abi.md).
SMOOTH_I32_RATE_HEX = 0x003DEB7D

# Generated per-param edit handler, host-smoothed variant: instead of
# writing coeff[slot] directly (which zipper-clicks on fast sweeps of
# level-like params), register the target with the host smoothing service at
# ctx word 4, the stock VOL/Bal mechanism (docs/zd2-abi.md). Serial code;
# the delay slots are audited like the direct variant.
SMOOTH_HANDLER_TEMPLATE = """
; --- generated edit handler: param '{pname}' (index {k}) -> coeff[{slot}]
;     HOST-SMOOTHED (ctx word 4 service, stock VOL/Bal mechanism)
\t.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B5             ; B5 = ctx (survives __call_stub)
           MVK.S2        160,B4
           ADD.L2        B5,B4,B4
           LDW.D2T2      *B4[0],B0         ; host get-param function
           LDW.D1T1      *A4[1],A6         ; A6 = coefficient table
           MV.L1X        B3,A1             ; save the return address
           LDW.D1T1      *A4[0],A4         ; host-call arg (as stock handlers)
           MVK.L2        {k},B4            ; parameter index {k} = '{pname}'
           NOP           1
           CALLP.S2      __call_stub,B3
 ||        MV.L2         B0,B31            ; A4 = get-param(obj, {k})
           INTSP.L1      A4,A0             ; returned value 0..{pmax} -> float
           MVKL.S1       0x{scale:08x},A3
           MVKH.S1       0x{scale:08x},A3  ; 1/{pmax} as float32
           LDW.D2T2      *+B5[{svc}],B0        ; host smooth/ramp fn (ctx word {svc})
           MPYSP.M1      A0,A3,A0          ; target = value/{pmax} -> 0..1
           MVKL.S1       0x{rate:08x},A3
           MVKH.S1       0x{rate:08x},A3   ; smoothing rate
           MVK.S1        {off},A5          ; byte offset of coeff[{slot}]
           MV.L2X        A0,B4             ; arg2 = target (float)
           ADD.L1        A6,A5,A4          ; arg1 = &coeff[{slot}]
           MV.L1         A3,A6             ; arg3 = rate
           MV.L2         B0,B31
           CALLP.S2      __call_stub,B3    ; smooth(&coeff[{slot}], target, rate)
           BNOP.S2X      A1,5              ; return
"""

SMOOTH_INT32_HANDLER_TEMPLATE = """
; --- generated int32 edit handler: param '{pname}' (index {k}) -> coeff[{slot}]
;     HOST-SMOOTHED (ctx word {svc} integer smooth/ramp service)
\t.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B5             ; B5 = ctx (survives __call_stub)
           MVK.S2        160,B4
           ADD.L2        B5,B4,B4
           LDW.D2T2      *B4[0],B0         ; host get-param function
           LDW.D1T1      *A4[1],A6         ; A6 = coefficient table
           MV.L1X        B3,A1             ; save the return address
           LDW.D1T1      *A4[0],A4         ; host-call arg (as stock handlers)
           MVK.L2        {k},B4            ; parameter index {k} = '{pname}'
           NOP           1
           CALLP.S2      __call_stub,B3
 ||        MV.L2         B0,B31            ; A4 = get-param(obj, {k})
           LDW.D2T2      *+B5[{svc}],B0    ; host int32 smooth/ramp fn (ctx word {svc})
           MVKL.S1       0x{rate:08x},A3
           MVKH.S1       0x{rate:08x},A3   ; int32 smoothing rate
           MVK.S1        {off},A5          ; byte offset of coeff[{slot}]
           MV.L2X        A4,B4             ; arg2 = target (raw int32)
           ADD.L1        A6,A5,A4          ; arg1 = &coeff[{slot}]
           MV.L1         A3,A6             ; arg3 = rate (int32)
           MV.L2         B0,B31
           CALLP.S2      __call_stub,B3    ; smooth_i32(&coeff[{slot}], target, rate)
           BNOP.S2X      A1,5              ; return
"""

# Generated value-display function for a selector param (manifest "values").
# The param-table w9 slot points here; the host calls it to render a click as
# on-screen text. The ABI (confirmed by disassembly and a corpus check):
#   A4 = the raw parameter value (click)     B4 = destination buffer
#   A6 = destination buffer length (unused here: the copy is a fixed
#        {stride} bytes, well inside the >=16-byte buffer stock functions write)
#   return via B3. Pure function: no ctx, no host services, no other params.
# It uses the fixed-stride string-table idiom.
# The value is clamped to the last entry before indexing, so a stale or
# out-of-range click can never read past the table (the host should never send
# one; this is belt-and-braces, and it is free: this runs on the UI thread,
# not in the audio loop).
GETSTRING_TEMPLATE = """
; --- generated value-display fn: param '{pname}' (index {k}), w9 -> here
;     renders click 0..{vmax} as {labels}
\t.def Aw_P{k}_str
Aw_P{k}_str:
           MVK.S1        {vmax},A0         ; A0 = last valid click
           CMPGTU.L1     A4,A0,A1          ; A1 = (click > last), unsigned
           MVKL.S2       Aw_P{k}_tab,B5
           MVKH.S2       Aw_P{k}_tab,B5    ; B5 = &label table
 [A1]      MV.L1         A0,A4             ; clamp out-of-range to the last
           SHL.S1        A4,{shift},A4     ; A4 = click * {stride} (byte offset)
           ADD.L2X       A4,B5,B5          ; B5 = &table[click]
           LDW.D2T1      *+B5[0],A5        ; the label, {stride} bytes,
           LDW.D2T1      *+B5[1],A7        ; NUL-padded in the table
           NOP           5
           STW.D2T1      A5,*+B4[0]        ; -> host display buffer
           STW.D2T1      A7,*+B4[1]
           BNOP.S2       B3,5              ; return
"""

SYNC_STR_TEMPLATE = """
; --- generated dual {unit}/note value-display fn: param '{pname}' (index {k}), w9 -> here
;     click 0..{num_max_click} -> {range_desc} (via {helper})
;     click {note_start}..{vmax} -> {labels} (from Aw_P{k}_tab)
\t.def Aw_P{k}_str
Aw_P{k}_str:
           MVK.S1        {num_max_click},A0 ; A0 = last {unit} click
           CMPGTU.L1     A4,A0,A1          ; A1 = (click > num_max_click)
   [ A1]   BNOP.S1       Aw_P{k}_str_note,5
{scale_step}           MVK.S1        {min_val},A0
           BNOP.S1       {helper},4        ; tail-call {helper}(val, B4) -> B3
           ADD.L1        A4,A0,A4          ; A4 = {min_val}..{max_val}
Aw_P{k}_str_note:
           SUB.L1        A4,A0,A4
           SUB.L1        A4,1,A4           ; note_idx = click - num_max_click - 1
           MVK.S1        {n_notes_max},A0  ; last valid note_idx
           CMPGTU.L1     A4,A0,A1
           MVKL.S2       Aw_P{k}_tab,B5
           MVKH.S2       Aw_P{k}_tab,B5
   [ A1]   MV.L1         A0,A4             ; clamp out-of-range
           SHL.S1        A4,{shift},A4     ; note_idx * {stride}
           ADD.L2X       A4,B5,B5
           LDW.D2T1      *+B5[0],A5
           LDW.D2T1      *+B5[1],A7
           NOP           5
           STW.D2T1      A5,*+B4[0]
           STW.D2T1      A7,*+B4[1]
           BNOP.S2       B3,5              ; return
"""

SYNC_NUMERIC_STR_TEMPLATE = """
; --- generated {unit} value-display fn (no bpm_sync notes): param '{pname}' (index {k}), w9 -> here
;     click 0..{num_max_click} -> {range_desc} (via {helper})
\t.def Aw_P{k}_str
Aw_P{k}_str:
           MVK.S1        {num_max_click},A0 ; A0 = last valid {unit} click
           CMPGTU.L1     A4,A0,A1
   [ A1]   MV.L1         A0,A4             ; clamp out-of-range
{scale_step}           MVK.S1        {min_val},A0
           BNOP.S1       {helper},4        ; tail-call {helper}(val, B4) -> B3
           ADD.L1        A4,A0,A4          ; A4 = {min_val}..{max_val}
"""

_SYNC_SPECS = {
    "time": {
        "unit": "ms",
        "min_key": "min_ms",
        "max_key": "max_ms",
        "step_key": None,
        "limit": 9999,
        "helper": "Aw_itoa4",
        "default_notes": ["1/16", "1/8T", "1/16.", "1/8", "1/4T", "1/8.", "1/4", "1/4."],
    },
    "rate": {
        "unit": "Hz",
        "min_key": "min_dhz",
        "max_key": "max_dhz",
        "step_key": "step_dhz",
        "limit": 999,
        "helper": "Aw_itoa_dhz",
        "default_notes": [
            "1/32", "1/16", "1/8T", "1/16.", "1/8",
            "1/4T", "1/8.", "1/4", "1/4.", "1/2",
        ],
    },
}


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def param_sync_cfg(p: dict) -> Optional[dict]:
    """Normalized descriptor for a time or rate display param, or None."""
    for kind, spec in _SYNC_SPECS.items():
        raw = p.get(kind)
        if not raw:
            continue
        lo = int(raw[spec["min_key"]])
        hi = int(raw[spec["max_key"]])
        step = int(raw.get(spec["step_key"], 1)) if spec["step_key"] else 1
        range_desc = (
            f"{lo}..{hi}ms" if kind == "time"
            else f"{lo / 10:.1f}..{hi / 10:.1f}Hz"
        )
        return {
            "kind": kind,
            "unit": spec["unit"],
            "min_val": lo,
            "max_val": hi,
            "step": step,
            "num_max_click": (hi - lo) // step,
            "helper": spec["helper"],
            "notes": raw["notes"],
            "range_desc": range_desc,
        }
    return None


def param_has_display_fn(p: dict) -> bool:
    """True if this param emits a w9 Aw_P<k>_str display function."""
    return bool(p.get("values") or param_sync_cfg(p))


def param_display_labels(p: dict) -> Optional[list]:
    """Table labels for a param with a .const Aw_P<k>_tab table (selector
    values or bpm_sync note divisions), or None if no label table is emitted."""
    if p.get("values"):
        return p["values"]
    sync = param_sync_cfg(p)
    return sync["notes"] if (sync and sync["notes"]) else None


def _validate_sync_param(m: dict, p: dict, nm: str, kind: str, problems: list) -> None:
    """Validate and normalize a time or rate display block on param p."""
    cfg = p[kind]
    spec = _SYNC_SPECS[kind]
    has_bpm = bool(p.get("bpm_sync"))
    if not isinstance(cfg, dict):
        problems.append(f"param '{nm}': {kind} must be an object")
        return
    if m.get("scaffold") != "cleanroom":
        problems.append(f"param '{nm}': {kind} requires the cleanroom scaffold")
        return
    if "max" in p:
        problems.append(f"param '{nm}': max is not supported with {kind} (derived automatically)")
        return
    if p.get("values") is not None:
        problems.append(f"param '{nm}': {kind} and values are mutually exclusive")
        return
    if kind == "rate" and p.get("time") is not None:
        problems.append(f"param '{nm}': rate and time are mutually exclusive")
        return
    if p.get("curve") is not None:
        problems.append(f"param '{nm}': {kind} and curve are mutually exclusive")
        return
    if has_bpm and p.get("smooth_hex") is not None:
        problems.append(
            f"param '{nm}': {kind} with bpm_sync and smooth are mutually exclusive "
            f"({kind} steps between {spec['unit']} and note divisions)")
        return

    lo_k, hi_k, step_k = spec["min_key"], spec["max_key"], spec["step_key"]
    lo, hi = cfg.get(lo_k), cfg.get(hi_k)
    step = cfg.get(step_k, 1) if step_k else 1

    if not (_is_int(lo) and _is_int(hi) and _is_int(step)):
        keys = f"{lo_k}, {hi_k}, {step_k}" if step_k else f"{lo_k} and {hi_k}"
        problems.append(f"param '{nm}': {kind} {keys} must be integers")
        return
    if lo < 0 or hi > spec["limit"] or lo > hi or step < 1:
        extra = f" and {step_k} ({step}) >= 1" if step_k else ""
        problems.append(
            f"param '{nm}': {kind} requires 0 <= {lo_k} ({lo}) <= "
            f"{hi_k} ({hi}) <= {spec['limit']}{extra}")
        return
    if step_k and (hi - lo) % step != 0:
        problems.append(
            f"param '{nm}': {kind} ({hi_k} - {lo_k}) must be divisible by {step_k}")
        return

    if has_bpm:
        notes = (list(spec["default_notes"])
                 if "notes" not in cfg or cfg["notes"] is None
                 else cfg["notes"])
        if not isinstance(notes, list) or not notes or not all(isinstance(n, str) and n for n in notes):
            problems.append(f"param '{nm}': {kind} notes must be a non-empty list of strings")
            return
        import zd2_scaffold
        for n in notes:
            raw = zd2_scaffold.ZOOM_NOTE_GLYPHS.get(n)
            if raw is None:
                if not n.isascii() or not n.isprintable():
                    problems.append(
                        f"param '{nm}': {kind} note {n!r} must be printable ASCII or a known glyph")
                    continue
                raw = n.encode("ascii")
            if len(raw) > VALUE_MAX_CHARS:
                problems.append(
                    f"param '{nm}': {kind} note {n!r} encodes to {len(raw)} bytes; "
                    f"{VALUE_STRIDE}-byte stride allows {VALUE_MAX_CHARS} + NUL")
        p["value_stride"] = VALUE_STRIDE
    else:
        if cfg.get("notes") is not None:
            problems.append(f"param '{nm}': {kind} notes require bpm_sync: true")
            return
        if hi == lo:
            problems.append(
                f"param '{nm}': {kind} without bpm_sync requires {hi_k} ({hi}) > {lo_k} ({lo})")
            return
        notes = []

    if step_k:
        cfg[step_k] = step
    cfg["notes"] = notes
    p["max"] = ((hi - lo) // step) + len(notes)
    if _is_int(p.get("default")) and not (0 <= p["default"] <= p["max"]):
        problems.append(
            f"param '{nm}': default {p['default']} out of {kind} range 0..{p['max']}")

# Generated per-param edit handler: the hardware-proven edit-handler pattern
# (get-param -> int-to-float -> scale -> store) with three holes: param index,
# 1/max scale, coeff slot.
HANDLER_TEMPLATE = """
; --- generated edit handler: param '{pname}' (index {k}) -> coeff[{slot}] ---
; the hardware-proven edit-handler pattern
	.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B0             ; B0 = ctx
           MVK.S2        160,B4
           ADD.L2        B0,B4,B4
           LDW.D2T2      *B4[0],B0         ; host get-param function
           LDW.D1T1      *A4[1],A6         ; A6 = coefficient table
           MV.L1X        B3,A1             ; save the return address
           LDW.D1T1      *A4[0],A4         ; host-call arg (as stock handlers)
           MVK.L2        {k},B4            ; parameter index {k} = '{pname}'
           NOP           1
           CALLP.S2      __call_stub,B3
 ||        MV.L2         B0,B31
           INTSP.L1      A4,A0             ; returned value 0..{pmax} -> float
           MVKL.S1       0x{scale:08x},A3
           MVKH.S1       0x{scale:08x},A3  ; 1/{pmax} as float32
           NOP           1
           MPYSP.M1      A0,A3,A0          ; value/{pmax} -> 0..1
           NOP           3
           BNOP.S2X      A1,4              ; return (STW rides the last slot)
           STW.D1T1      A0,*+A6[{slot}]   ; coeff[{slot}] = 0.0 .. 1.0
"""

HANDLER_INT32_TEMPLATE = """
; --- generated int32 edit handler: param '{pname}' (index {k}) -> coeff[{slot}] ---
\t.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B0             ; B0 = ctx
           MVK.S2        160,B4
           ADD.L2        B0,B4,B4
           LDW.D2T2      *B4[0],B0         ; host get-param function
           LDW.D1T1      *A4[1],A6         ; A6 = coefficient table
           MV.L1X        B3,A1             ; save the return address
           LDW.D1T1      *A4[0],A4         ; host-call arg (as stock handlers)
           MVK.L2        {k},B4            ; parameter index {k} = '{pname}'
           NOP           1
           CALLP.S2      __call_stub,B3
 ||        MV.L2         B0,B31
           BNOP.S2X      A1,4              ; return (STW rides the last slot)
           STW.D1T1      A4,*+A6[{slot}]   ; coeff[{slot}] = raw int32 0..{pmax}
"""

HANDLER_C_TEMPLATE = """
; --- generated C edit-handler trampoline: param '{pname}' (index {k}, slot {slot}) ---
\t.ref Aw_P{k}_edit_c
\t.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B5             ; B5 = ctx (survives __call_stub)
           MVK.S2        160,B4
           ADD.L2        B5,B4,B4
           LDW.D2T2      *B4[0],B0         ; B0 = host get_param (ctx+160)
           LDW.D1T1      *A4[1],A7         ; A7 = coeff (instance[1]; survives __call_stub)
           MV.L1X        B3,A1             ; A1 = return address (survives __call_stub)
           LDW.D1T1      *A4[0],A4         ; A4 = host param obj (instance[0])
           MVK.L2        {k},B4            ; B4 = param index k
           NOP           1
           CALLP.S2      __call_stub,B3    ; A4 = click = get_param(obj, k)
 ||        MV.L2         B0,B31
           MVKL.S2       Aw_P{k}_edit_c,B31
           MVKH.S2       Aw_P{k}_edit_c,B31 ; B31 = C edit handler
           MV.L2X        A7,B4             ; B4 = coeff (arg 2)
           MV.L1X        B5,A6             ; A6 = ctx   (arg 3)
           MVK.L2        {slot},B6         ; B6 = coeff slot (arg 4)
           CALLP.S2      __call_stub,B3    ; Aw_P{k}_edit_c(click, coeff, ctx, slot)
           BNOP.S2X      A1,5              ; return
"""

# Stock VOL curve handler (decoded stock behavior, independent implementation):
# Level-like knobs adopt the decoded stock curve:
# target = v/80 for v <= 80, 1 + (v-80)/40 above (VOLUME_0_80_100 replica,
# hardware-confirmed end-to-end via AwCrvPrb). Unity at the stock default
# 80, +3.52 dB (1.5x) ceiling at 100, mute at 0. The kernel consumes the
# coeff DIRECTLY as an amplitude (no 2x scaling, no kernel one-pole for
# these params). Branchless: predicated select, serial, delay slots
# audited line-by-line like the proven templates.
CURVE_HEAD = """
; --- generated edit handler: param '{pname}' (index {k}) -> coeff[{slot}]
;     STOCK VOL CURVE (unity at 80, 1.5x at 100) {tail_kind}
\t.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B5             ; B5 = ctx (survives __call_stub)
           MVK.S2        160,B4
           ADD.L2        B5,B4,B4
           LDW.D2T2      *B4[0],B0         ; host get-param function
           LDW.D1T1      *A4[1],A6         ; A6 = coefficient table
           MV.L1X        B3,A1             ; save the return address
           LDW.D1T1      *A4[0],A4         ; host-call arg (as stock handlers)
           MVK.L2        {k},B4            ; parameter index {k} = '{pname}'
           NOP           1
           CALLP.S2      __call_stub,B3
 ||        MV.L2         B0,B31            ; A4 = get-param(obj, {k})
"""

CURVE_COMPUTE_SECTION = """\
; stock VOL curve: target = v<=80 ? v/80 : 1 + (v-80)/40 (zd2-abi.md, hw ok)
           INTSP.L1      A4,A7             ; f = (float)v            (+4)
           MVK.S1        81,A8
           CMPLT.L1      A4,A8,A0          ; A0 = (v < 81)
           MVKL.S1       0x3c4ccccd,A3
           MVKH.S1       0x3c4ccccd,A3     ; 1/80
           NOP           1
           MPYSP.M1      A7,A3,A9          ; a = f/80                (+4)
           MVKL.S1       0x42a00000,A3
           MVKH.S1       0x42a00000,A3     ; 80.0f
           SUBSP.L1      A7,A3,A7          ; f - 80                  (+4)
           MVKL.S1       0x3ccccccd,A3
           MVKH.S1       0x3ccccccd,A3     ; 1/40
           NOP           1
           MPYSP.M1      A7,A3,A7          ; (f-80)/40               (+4)
           MVKL.S1       0x3f800000,A3
           MVKH.S1       0x3f800000,A3     ; 1.0f
           NOP           1
           ADDSP.L1      A7,A3,A7          ; b = 1 + (f-80)/40       (+4)
           NOP           3
   [!A0]   MV.L1         A7,A9             ; target = b when v >= 81
"""

CURVE_SMOOTH_TAIL = """\
; register with the host smooth/ramp service (ctx word {svc}; REQUIRES the
; init edit CALLPs, enforced by load_manifest; docs/zd2-abi.md words 3/4)
           LDW.D2T2      *+B5[{svc}],B0    ; host smooth/ramp fn (ctx word {svc})
           MVKL.S1       0x{rate:08x},A3
           MVKH.S1       0x{rate:08x},A3   ; smoothing rate
           MVK.S1        {off},A5          ; byte offset of coeff[{slot}]
           MV.L2X        A9,B4             ; arg2 = target (curved amplitude)
           ADD.L1        A6,A5,A4          ; arg1 = &coeff[{slot}]
           MV.L1         A3,A6             ; arg3 = rate
           MV.L2         B0,B31
           CALLP.S2      __call_stub,B3    ; smooth(&coeff[{slot}], target, rate)
           BNOP.S2X      A1,5              ; return
"""

SMOOTH_INT32_HANDLER_TEMPLATE = """
; --- generated int32 edit handler: param '{pname}' (index {k}) -> coeff[{slot}]
;     HOST-SMOOTHED (ctx word {svc} integer smooth/ramp service)
\t.def Aw_P{k}_edit
Aw_P{k}_edit:
           MV.L2         B4,B5             ; B5 = ctx (survives __call_stub)
           MVK.S2        160,B4
           ADD.L2        B5,B4,B4
           LDW.D2T2      *B4[0],B0         ; host get-param function
           LDW.D1T1      *A4[1],A6         ; A6 = coefficient table
           MV.L1X        B3,A1             ; save the return address
           LDW.D1T1      *A4[0],A4         ; host-call arg (as stock handlers)
           MVK.L2        {k},B4            ; parameter index {k} = '{pname}'
           NOP           1
           CALLP.S2      __call_stub,B3
 ||        MV.L2         B0,B31            ; A4 = get-param(obj, {k})
           LDW.D2T2      *+B5[{svc}],B0    ; host int32 smooth/ramp fn (ctx word {svc})
           MVKL.S1       0x{rate:08x},A3
           MVKH.S1       0x{rate:08x},A3   ; int32 smoothing rate
           MVK.S1        {off},A5          ; byte offset of coeff[{slot}]
           MV.L2X        A4,B4             ; arg2 = target (raw int32)
           ADD.L1        A6,A5,A4          ; arg1 = &coeff[{slot}]
           MV.L1         A3,A6             ; arg3 = rate (int32)
           MV.L2         B0,B31
           CALLP.S2      __call_stub,B3    ; smooth_i32(&coeff[{slot}], target, rate)
           BNOP.S2X      A1,5              ; return
"""

CURVE_DIRECT_TAIL = """\
           BNOP.S2X      A1,4              ; return (STW rides the last slot)
           STW.D1T1      A9,*+A6[{slot}]   ; coeff[{slot}] = curved amplitude
"""


def f32_hex(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", x))[0]


def die(msg: str) -> None:
    sys.exit(f"zd2_make_effect: ERROR: {msg}")


def warn(msg: str) -> None:
    print(f"  !! WARNING: {msg}")


def run(cmd, **kw):
    print(f"  $ {' '.join(str(c) for c in cmd)}")
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def _bash():
    """Resolve a POSIX bash for build_zd2_from_asm.sh. On Windows prefer Git
    Bash (NOT the WSL `bash.exe` on PATH, which runs a Linux userland that
    can't see the Windows-side venv/toolchain paths); override with ZOOM_BASH.
    On macOS/Linux this is just `bash`."""
    if os.name == "nt":
        override = os.environ.get("ZOOM_BASH")
        if override:
            return override
        for cand in (r"C:\Program Files\Git\bin\bash.exe",
                     r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(cand).exists():
                return cand
    return "bash"



# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------

# Filename-uniqueness convention, enforced at build time. The pedal stores
# effects by their 8-character flash filename, a namespace separate from
# the numeric id, and an install over an existing same-name file silently
# keeps the old file. So filenames need the same collision discipline as
# ids: every author gets a unique 2-letter prefix together with their id
# range, and a filename is the prefix plus up to 6 name characters.
# Playground ids may use the "XX" marker instead of the author prefix, and
# a manifest without an "author" line must: such a build belongs to nobody,
# so it is a playground build by definition. The registry
# [ids/effect-authors.json](../ids/effect-authors.json) is the source of
# truth; this table mirrors it so the tool also works standalone. The
# convention is described in docs/id-scheme.md.
#
# The id rule, by low16 (with byte98 = 0 and a group byte of 1 to 29, the
# byte98 and group part of the installer's rule; the installer itself
# accepts the whole of 0x1000 and up, so that a reserved-range file stays
# removable):
#   0x1000..0x13ff  playground: own pedal only, reusable, never distributed
#   0x1400..0x1fff  reserved: refused
#   0x2000..0xffff  author ranges: one per author, assigned by issue
# plus the older group-7 page 0x07000f07..0x07000fff, also playground.
# Below that is stock territory and is refused. "allow_any_id" lifts the
# id rule (not the filename rule) for experiments.
PLAYGROUND_PREFIX = "XX"
PLAYGROUND_LOW16 = (0x1000, 0x13FF)
RESERVED_LOW16 = (0x1400, 0x1FFF)
AUTHOR_LOW16_MIN = 0x2000
LEGACY_PAGE = (0x07000F07, 0x07000FFF)
AUTHOR_PREFIXES = {
    "waveformer": ("WF", ()),        # (prefix, alias prefixes)
}


def id_class(eid: int) -> str:
    """'playground', 'reserved', 'author' or 'stock' for an effect id, by
    the rule above."""
    if LEGACY_PAGE[0] <= eid <= LEGACY_PAGE[1]:
        return "playground"
    group, byte98, low16 = (eid >> 24) & 0xFF, (eid >> 16) & 0xFF, eid & 0xFFFF
    if byte98 != 0 or not 0x01 <= group <= 0x1D:
        return "stock"
    if PLAYGROUND_LOW16[0] <= low16 <= PLAYGROUND_LOW16[1]:
        return "playground"
    if RESERVED_LOW16[0] <= low16 <= RESERVED_LOW16[1]:
        return "reserved"
    if low16 >= AUTHOR_LOW16_MIN:
        return "author"
    return "stock"


def author_prefix_table() -> dict:
    """author (lowercase nickname) -> (prefix, aliases). The built-in
    mirror, overlaid by the live registry when one sits next to this tool
    (tools/ and ids/effect-authors.json as siblings)."""
    table = dict(AUTHOR_PREFIXES)
    reg = Path(__file__).resolve().parent.parent / "ids" / "effect-authors.json"
    if reg.is_file():
        try:
            data = json.loads(reg.read_text())
        except ValueError as e:
            die(f"author registry {reg} does not parse: {e}")
        for a in data.get("authors", []):
            nick, pref = a.get("nickname"), a.get("prefix")
            if isinstance(nick, str) and isinstance(pref, str):
                table[nick.lower()] = (
                    pref.upper(),
                    tuple(str(x).upper()
                          for x in a.get("prefix_aliases", [])))
    return table


# --------------------------------------------------------------------------
# Stock display-NAME collision rule, enforced at build time. Described in
# docs/id-scheme.md next to the filename convention above.
#
# The effect name is the 11-byte ASCII field at container offset 100, which
# this tool stamps from the manifest "name". tools-pedal/pedal_diy.py
# refuses to INSTALL a DIY effect whose name matches a stock one, so the
# two can never be confused at install time or in a patch. But that gate
# fires at the pedal, long after the effect has been built, given an icon,
# given an id and written up. This is the same rule at the first moment it
# is cheap to obey.
#
# SCOPE: the MS Plus SERIES-WIDE union of stock names, which is exactly the
# set pedal_diy refuses on (tools-pedal/stock_catalog.py). Matching that set
# is the point; a check covering one model only would still pass effects the
# install gate rejects, which is the failure this exists to prevent.
#
# WHY A CONSTANT: this repository ships no stock Zoom binaries, so a build
# tool that scanned a local effect corpus for names would find nothing here
# and then disagree with the install gate. Effect NAMES are catalog facts,
# the same identity metadata any pedal reports over MIDI, so they travel
# with the tool exactly as tools-pedal/stock_catalog.py does.
#
# 479 stock effect files across the MS-200D+, MS-50G+, MS-60B+, MS-70CDR+
# and MS-80IR+; 268 distinct names. Machine-generated from a stock-effect
# catalog scan; do not edit by hand.
STOCK_EFFECT_NAMES = frozenset([
    '1073 Pre', '1176 LMT', '160 Comp', '7 HEAVEN', 'A-Filter',
    'A-Pan DLY', 'AC 370', 'AG 750', 'AMPG SVT', 'Ac TpEcho',
    'Aco.Sim', 'AirReverb', 'Ambience', 'AnalogCho', 'AnalogDly',
    'Arena', 'AutoPan', 'AutoWah', 'B-MAN100', 'BBB Pre',
    'BF_Flanger2', 'BG GRID', 'BG MARK1', 'BG MARK3', 'BPM',
    'Ba AnaOct', 'Ba Chorus', 'Ba Detune', 'BaFlanger', 'BaFzSmile',
    'BaMnPitch', 'BaOctaver', 'BaTalkSyn', 'BaVinFLNG', 'Ba_Ensmbl',
    'Bass Cry', 'Bass DRV', 'Bass OD', 'BassA-Wah', 'BassGEQ',
    'BassMetal', 'BassOctFZ', 'BassPEQ', 'BassPhase', 'BassStCho',
    'BassSynth', 'BassTsDRV', 'BendCho', 'BitCrush', 'BlackOpt',
    'BlueB DRV', 'Bomber', 'Bottom B', 'BrghtHall', 'BrghtRoom',
    'C. Hall', 'CE_Cho5', 'CMN 0', 'CMN DRV0', 'CMN DRV1',
    'CMN DRV2', 'CMN DRV3', 'CMN DRV4', 'CMN DRV5', 'Cave Reverb',
    'Chamber', 'Chorus', 'ChorusOne', 'ChurchREV', 'Clear DRV',
    'CloneCho', 'Comb Filter', 'Comp', 'CoronaCho', 'CryFilter',
    'D.I Plus', 'DI-5 Pre', 'DIST One', 'DYN Comp', 'DYN Drive',
    'DZ DRIVE', 'Dark OD', 'Dark Pre', 'Delay', 'Detune',
    'Dirty Gate', 'DjentPre', 'DriveEcho', 'Dual Reverb', 'DualComp',
    'DualDelay', 'Duo Phase', 'DuoTrem', 'Dyna Reverb', 'DynaDelay',
    'DynaFLNGR', 'EBH360', 'EG Filter', 'EP Drive', 'EarlyRef',
    'Echo Reverb', 'Ensemble', 'EnvFilter', 'Exciter', 'FD B-MAN',
    'FD DLX-R', 'FD MASTER', 'FD Spring', 'FD TWIN-R', 'FilterDly',
    'FilterPPD', 'Flanger', 'FlipTop', 'Fretless', 'GEMINOS',
    'GateRevrb', 'Glam Comp', 'GoldDrive', 'Governor', 'GrayComp',
    'Gt GEQ', 'Gt GEQ 7', 'HD Hall', 'HG THRTTL', 'HPS',
    'HW 100', 'Hall REV', 'High EQ', 'HoldDelay', 'HoldRevrb',
    'Holy Reverb', 'ICE Delay', 'KRAMPUS', 'Kick FLNG', 'L Chapel',
    'LFO FLTR', 'LO-FI Rever', 'Lead', 'Limiter', 'LineSel',
    'LoFiDelay', 'LoopRoll', 'Low EQ', 'LowPassFL', 'MATCH30',
    'MB Comp', 'MONOTONE', 'MS 1959', 'MS 45os', 'MS 800',
    'MUDDY', 'Mangled Spa', 'MetalWRLD', 'MiniMarkB', 'MirageCho',
    'ModDelay', 'ModDelay2', 'ModReverb', 'MonoSynth', 'MultiTapD',
    'MusicClub', 'MuteSW', 'NYC Muff', 'NoiseGate', 'ORG Trem',
    'ORG120', 'OctFuzz', 'Octaver', 'OptComp', 'Orange Limi',
    'OutputBST', 'Over Drive', 'OverDriveOn', 'P-P Delay', 'PH+Dist',
    'POLLEX', 'ParaEQ', 'ParticleR', 'PhaseDly', 'Phaser',
    'Pitch DLY', 'Plate REV', 'Plus DIST', 'PolyOct', 'PolyShift',
    'RC Drive', 'REDLOOM', 'RackComp', 'Razor DRV', 'RectiDual',
    'RedCR+BST', 'RedCrunch', 'Reso FLTR', 'Reverse Rev', 'ReverseDL',
    'RingMod', 'RndmFLTR', 'RoomREV', 'RtCloset', 'SB Preamp',
    'SMR400', 'SUN CB', 'SeqFLTR', 'Shimmer Rev', 'Shimmer2',
    'SilkyCho', 'Sitar Sim', 'Slap Back R', 'SlapBackD', 'Slicer',
    'SlowATTCK', 'SlowFLTR', 'SlwAtkDly', 'SmoothDly', 'SoftEcho',
    'SolidPre', 'SpLoPre', 'SpaceHole', 'Splitter', 'SpotBoost',
    'Spring Reve', 'SpringREV', 'SqueakDST', 'St Ba GEQ', 'St Gt GEQ',
    'St GtGEQ7', 'St HighEQ', 'St Low EQ', 'St ParaEQ', 'StepFLTR',
    'StereoCho', 'StereoDly', 'StompDly', 'StonePha', 'SweetDrv',
    'SwellVibe', 'TB MK1.5', 'TE400SMX', 'TS Drive', 'TS+Boost',
    'TapeEcho', 'TapeEcho3', 'TheVibe', 'TiledRoom', 'TremDelay',
    'Tremolo', 'Tremolo Rev', 'TrgHldDly', 'TriChorus', 'UK 30A',
    'UpOctBSTR', 'UrbanStd.', 'VELVET', 'Vibrato', 'VinFLNGR',
    'VintageCE', 'VioletDST', 'VooDoo-B', 'WH CANVAS', 'WarpPhase',
    'WaveSHPR', 'WoodyStd.', 'XtasyBlue', 'Z TronFLT', 'Z-Organ',
    'Z-Synth', 'ZNR', 'Zen O.DRV',
])


def stock_name_key(name: str) -> str:
    """The comparison key for a stock display-name collision: outer
    whitespace stripped, case folded.

    Deliberately a SUPERSET of the exact-match install gate in
    tools-pedal/pedal_diy.py, so anything the pedal refuses is refused here
    first: ' Tremolo' and 'TREMOLO' are indistinguishable from 'Tremolo' on
    the pedal's screen. INTERNAL spacing stays significant, so 'Tremolo AW'
    is a visibly different name and builds fine (stock itself ships DuoTrem,
    ORG Trem, TremDelay and Tremolo Rev alongside Tremolo without any of
    them colliding)."""
    return name.strip().casefold()


STOCK_NAME_INDEX = {stock_name_key(n): n for n in STOCK_EFFECT_NAMES}


def load_manifest(path: Path, data: Optional[dict] = None) -> dict:
    """The checked manifest. `data` is the manifest already read (one
    model's manifest from expand_models); without it, `path` is read."""
    m = json.loads(path.read_text()) if data is None else data
    problems = []

    def need(key, typ):
        if key not in m or not isinstance(m[key], typ):
            problems.append(f"missing or mistyped field '{key}'")

    need("name", str); need("filename", str); need("id", str)
    need("kernel", str); need("params", list)
    if problems:
        die("; ".join(problems))

    m.setdefault("scaffold", "cleanroom")
    if m["scaffold"] != "cleanroom":
        problems.append("scaffold must be 'cleanroom' (the default)")
    # symbol stem for the generated code (cleanroom names its own symbols)
    m["sym"] = re.sub(r"[^A-Za-z0-9]", "", m["name"])
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", m["sym"]):
        problems.append(f"name '{m['name']}' must start with a letter "
                        "(symbol stem)")

    if not isinstance(m.setdefault("allow_any_id", False), bool):
        problems.append("allow_any_id must be true or false")
    if not re.fullmatch(r"[0-9a-fA-F]{8}", m["id"]):
        problems.append(f"id '{m['id']}' must be 8 hex digits")
    elif not m["allow_any_id"]:
        cls = id_class(int(m["id"], 16))
        if cls == "reserved":
            problems.append(
                f"id {m['id']} is in the reserved range (low16 "
                "0x1400-0x1fff): pick a playground id (low16 "
                "0x1000-0x13ff) or an id in your author range "
                "(docs/id-scheme.md)")
        elif cls == "stock":
            problems.append(
                f"id {m['id']} is outside the DIY ranges (stock effects "
                "live there): use a playground id (low16 0x1000-0x13ff) or "
                "an id in your author range (docs/effect-ids.md, "
                "docs/id-scheme.md); allow_any_id overrides this")
    if not re.fullmatch(r"[A-Z0-9_]{1,8}", m["filename"]):
        problems.append("filename must be 1-8 chars of A-Z 0-9 _")
    # The 2-letter prefix rule (see AUTHOR_PREFIXES above). Only judged once
    # filename and id are individually well-formed, so a broken manifest
    # reports its real problem instead of a spurious prefix one. Without an
    # "author" line the build belongs to nobody: playground id, XX filename.
    author = m.setdefault("author", None)
    if author is not None and not isinstance(author, str):
        problems.append("author must be a string (registry nickname)")
    elif (re.fullmatch(r"[A-Z0-9_]{1,8}", m["filename"])
            and re.fullmatch(r"[0-9a-fA-F]{8}", m["id"])
            and (m["allow_any_id"] or id_class(int(m["id"], 16))
                 in ("playground", "author"))):
        # (a reserved or stock id has already been reported above; the
        # filename rule is judged against a valid id only)
        playground = id_class(int(m["id"], 16)) == "playground"
        if author is None:
            if not playground:
                problems.append(
                    f"id {m['id']} is not a playground id, so the manifest "
                    "needs an \"author\" line with your row in "
                    "ids/effect-authors.json; without one, use a playground "
                    "id (low16 0x1000-0x13ff) (docs/id-scheme.md)")
            elif not m["filename"].startswith(PLAYGROUND_PREFIX):
                problems.append(
                    f"filename '{m['filename']}' must start with "
                    f"{PLAYGROUND_PREFIX}: a build without an \"author\" "
                    "line is a playground build (docs/id-scheme.md)")
        else:
            entry = author_prefix_table().get(author.lower())
            if entry is None:
                problems.append(
                    f"author '{author}' has no registered filename prefix; "
                    "register a 2-letter prefix in ids/effect-authors.json "
                    "(docs/id-scheme.md)")
            else:
                prefix, aliases = entry
                accepted = {prefix, *aliases}
                if playground:
                    accepted.add(PLAYGROUND_PREFIX)
                if not m["filename"].startswith(tuple(accepted)):
                    problems.append(
                        f"filename '{m['filename']}' must start with one of "
                        f"{sorted(accepted)} for "
                        + ("a playground id" if playground
                           else "an id in an author range")
                        + f" by author '{author}' (filename-uniqueness "
                        "convention, docs/id-scheme.md)")
    # "model": the pedal model the container is built FOR. It picks the
    # header's category name (that model's own group table) and its target
    # word (zd2_from_scratch.MODEL_TARGETS). Default: the MS-70CDR+, which
    # builds byte for byte what a manifest without the line always built.
    # The MS-50G+ shares that table and target. The group (the id's top byte,
    # or the manifest's "group") must be a category of the model.
    # "target": the container's target word, when the model's default is
    # not what you want, e.g. "0x0200" for a file only an MS-80IR+ takes
    # (the default for that model, 0x0290, also carries the 0x0080 bit of
    # the other three). It must keep the model's own bit
    # (zd2_from_scratch.MODEL_OWN_BIT).
    target = m.get("target")
    if target is not None:
        if isinstance(target, str) and re.fullmatch(r"0x[0-9a-fA-F]{1,4}",
                                                     target):
            target = int(target, 16)
        if not isinstance(target, int) or isinstance(target, bool):
            problems.append("target must be a hex string, e.g. \"0x0200\"")
            target = None
        m["target"] = target
    model = m.setdefault("model", "ms-70cdr+")
    if not isinstance(model, str):
        problems.append("model must be a string, e.g. \"ms-80ir+\"")
    else:
        m["model"] = model = model.lower()
        import zd2_from_scratch as _zfs
        try:
            _zfs.model_target(model, target)
            if (re.fullmatch(r"[0-9a-fA-F]{8}", m["id"])
                    and m.get("group") is None):
                _zfs.group_name(int(m["id"], 16) >> 24, model)
        except ValueError as e:
            problems.append(f"model: {e}")
    # "group": the header group byte, a JSON integer, for an effect that
    # keeps ONE id on every model while its group follows the model (a
    # "models" manifest with "one_id": true sets it for each model, see
    # expand_models). Without the key the group is the id's top byte, so a
    # manifest without it builds byte for byte what it built before. With
    # it the id's top byte need not be a category of the model (the other id
    # checks still apply), and the group must be one.
    group = m.get("group")
    if group is not None:
        if (not isinstance(group, int) or isinstance(group, bool)
                or not 0 < group < 256):
            problems.append("group must be an integer from 1 to 255, the "
                            "header group byte, e.g. 6")
            m["group"] = None
        elif isinstance(m.get("model"), str):
            import zd2_from_scratch as _zfs
            try:
                _zfs.group_name(group, m["model"])
            except ValueError as e:
                problems.append(f"group: {e}")
    # "icon_frames": the author's own icon, as PNG or PBM files (paths
    # relative to the manifest; Pillow names any netpbm file "PPM"), one per
    # frame of the standard DIY geometry and in its
    # order (zd2_from_scratch.ICON_FRAMES: the 72x97 browser tile, then the
    # 102x128 edit view). Without the key the build draws its own icon from
    # "display" and "badge". The builder never runs code a manifest names,
    # so an icon renderer script is refused: render the icon to image files
    # and list them here. Only the image headers are read at this point;
    # make_icon converts the pixels. "icon_invert": true marks the frames
    # as a dark design: the icon file's flag word at offset 16 becomes 1,
    # as in Zoom's own dark icons, and the pedal then draws its knob
    # overlay in the matching polarity. The pixels are stored as drawn.
    if "icon_renderer" in m:
        problems.append(
            '"icon_renderer" is not supported: this builder never runs code '
            "a manifest names. Render the icon to PNG or PBM files and list "
            'them in "icon_frames" (docs/building-effects.md)')
    if not isinstance(m.setdefault("icon_invert", False), bool):
        problems.append("icon_invert must be true or false")
    elif m["icon_invert"] and "icon_frames" not in m:
        problems.append("icon_invert needs icon_frames: the drawn default "
                        "icon is a light design")
    frames = m.setdefault("icon_frames", None)
    m["icon_frame_paths"] = None
    if frames is not None:
        import zd2_from_scratch as _zfs
        geo = _zfs.ICON_FRAMES
        want = ", ".join(f"{w}x{h}" for w, h in geo)
        if (not isinstance(frames, list) or len(frames) != len(geo)
                or not all(isinstance(f, str) for f in frames)):
            problems.append(f"icon_frames must list {len(geo)} image paths "
                            f"(PNG or PBM), one per frame, in this order: "
                            f"{want}")
        else:
            from PIL import Image
            paths = []
            for f, (w, h) in zip(frames, geo):
                fp = (path.parent / f).resolve()
                if not fp.is_file():
                    problems.append(f"icon_frames: not found: {fp}")
                    continue
                try:
                    with Image.open(fp) as im:
                        fmt, size = im.format, im.size
                except OSError as e:
                    problems.append(f"icon_frames: {f} is not a readable "
                                    f"image ({e})")
                    continue
                if fmt not in ("PNG", "PPM"):
                    problems.append(f"icon_frames: {f} is {fmt}, not PNG "
                                    f"or PBM")
                elif size != (w, h):
                    problems.append(f"icon_frames: {f} is "
                                    f"{size[0]}x{size[1]}; that frame is "
                                    f"{w}x{h} (the frames: {want})")
                else:
                    paths.append(str(fp))
            if len(paths) == len(geo):
                m["icon_frame_paths"] = paths
    if not (1 <= len(m["name"]) <= 10) or not m["name"].isascii():
        problems.append("name must be 1-10 ascii chars")
    # Stock display-NAME collision (see STOCK_EFFECT_NAMES above). The escape
    # hatch is an EXPLICIT manifest opt-out, shaped like allow_any_id:
    # "allow_stock_name_collision": true builds the effect anyway and warns.
    if not isinstance(m.setdefault("allow_stock_name_collision", False), bool):
        problems.append("allow_stock_name_collision must be true or false")
    stock_hit = STOCK_NAME_INDEX.get(stock_name_key(m["name"]))
    if stock_hit is not None:
        if m.get("allow_stock_name_collision") is True:
            warn(f"name '{m['name']}' collides with the stock effect "
                 f"'{stock_hit}'; building anyway because the manifest sets "
                 "allow_stock_name_collision. An EXACT stock-name match is "
                 "still refused at install time by tools-pedal/pedal_diy.py")
        else:
            problems.append(
                f"name '{m['name']}' collides with the stock effect "
                f"'{stock_hit}': tools-pedal/pedal_diy.py refuses to "
                "install an effect named like a stock one. Rename it "
                "(a distinguishing suffix is enough: 'Tremolo AW' does not "
                'collide), or set "allow_stock_name_collision": true to '
                "build it anyway (docs/id-scheme.md)")
    # param cap: 10 on cleanroom (the default order [5..14] inside the
    # 16-word _Coe; slots 2 and 3 are only reachable explicitly).
    free_slots = FREE_COEFF_SLOTS
    if not (1 <= len(m["params"]) <= len(free_slots)):
        problems.append(f"1..{len(free_slots)} params supported on the "
                        f"{m['scaffold']} scaffold")
    for p in m["params"]:
        nm = p.get("name", "")
        if not (1 <= len(nm) <= 12) or not nm.isascii():
            problems.append(f"param name '{nm}' must be 1-12 ascii chars")
        # a selector's max IS its label count - 1; derive it before the range
        # check so the manifest never has to repeat itself (and cannot disagree
        # with the list). An explicit max is still honoured + cross-checked in
        # the "values" block below.
        if (isinstance(p.get("values"), list) and p["values"]
                and p.get("max") is None):
            p["max"] = len(p["values"]) - 1
        if p.get("time") is None and p.get("rate") is None:
            if not _is_int(p.get("max")) or not (1 <= p["max"] <= 1000):
                problems.append(f"param '{nm}': integer max 1..1000 required")
            if not _is_int(p.get("default")) or not (0 <= p["default"] <= p.get("max", 0)):
                problems.append(f"param '{nm}': integer default 0..max required")
        elif not _is_int(p.get("default")):
            problems.append(f"param '{nm}': integer default required")
        ct = p.setdefault("coeff_type", "float32")
        if ct not in ("float32", "int32"):
            problems.append(
                f"param '{nm}': coeff_type must be 'float32' or 'int32', got {ct!r}")
        elif ct == "int32" and m.get("scaffold") != "cleanroom":
            problems.append(
                f"param '{nm}': coeff_type 'int32' requires the cleanroom scaffold")
        # "smooth": true -> host-smoothed handler at the stock rate;
        # a number -> host-smoothed at that rate (probe/tuning use);
        # absent/false -> direct write (right for discrete params).
        sm = p.get("smooth", False)
        if sm is True:
            p["smooth_hex"] = (SMOOTH_I32_RATE_HEX if ct == "int32"
                               else SMOOTH_RATE_HEX)
        elif sm is False or sm is None:
            p["smooth_hex"] = None
        elif ct == "int32":
            if isinstance(sm, int) and not isinstance(sm, bool) and 1 <= sm <= 0x7FFFFFFF:
                p["smooth_hex"] = sm
            else:
                problems.append(
                    f"param '{nm}': smooth for coeff_type 'int32' must be "
                    "true/false or a positive 32-bit integer rate")
        elif isinstance(sm, (int, float)) and 0 < sm < 1e6:
            p["smooth_hex"] = f32_hex(float(sm))
        else:
            problems.append(f"param '{nm}': smooth must be true/false or a "
                            "positive rate number")
        # "slot": explicit coefficient slot (normally one of the scaffold's
        # free slots; default = fill order, which starts at [5]). Slots 2
        # and 3 are outside the default order on the cleanroom scaffold but
        # can be asked for explicitly, with a warning: 3 is zeroed by the
        # firmware at tuner close, 2 is the stock output-level convention.
        sl = p.get("slot")
        if sl is not None and sl in UNSAFE_DEFAULT_SLOTS \
                and sl not in free_slots:
            warn(f"param '{nm}': explicit slot {sl} is "
                 f"{UNSAFE_DEFAULT_SLOTS[sl]}; building anyway because the "
                 "manifest asked for it. A real user param belongs at slot 5 "
                 "or above.")
        elif sl is not None and sl not in free_slots:
            problems.append(f"param '{nm}': slot must be one of "
                            f"{free_slots} (or an explicit 2 or 3, which "
                            "warns)")
        # "smooth_service": which ctx service word the smoothed handler
        # calls: for float32, 4 = smooth (default) or 3 = ramp; for int32,
        # 6 = smooth_i32 (default) or 5 = ramp_i32 (docs/zd2-abi.md).
        default_svc = 6 if ct == "int32" else 4
        valid_svcs = (5, 6) if ct == "int32" else (3, 4)
        svc = p.get("smooth_service", default_svc)
        if svc not in valid_svcs:
            problems.append(
                f"param '{nm}': smooth_service for coeff_type '{ct}' must be "
                f"{valid_svcs[0]} or {valid_svcs[1]}")
        elif "smooth_service" in p and p.get("smooth_hex") is None:
            problems.append(f"param '{nm}': smooth_service requires smooth")
        p["smooth_svc"] = svc
        # "handler_asm": "<file>" -> splice a hand-written edit handler for
        # this param instead of the generated template (an experiment escape
        # hatch). The file (path relative to the manifest) must define
        # Aw_P<index>_edit and honor the handler register contract (never
        # write A2/B2, and touch B5 only with ctx; the init keeps state
        # there across its CALLPs). Several params may share one file; it is
        # spliced once. Cleanroom scaffold only; the template landmark
        # verification is skipped for these params, so hand-review the
        # build's .text.dis before any upload.
        # "curve": "stock_vol" -> the handler maps the knob through the
        # decoded stock VOL curve (v/80 below 80, 1+(v-80)/40 above; unity
        # at 80, 1.5x at 100) and the kernel consumes coeff[slot] directly as
        # an amplitude. Combine with "smooth" for the full stock output-level
        # architecture.
        # "values": ["DUAL","COPY",...] -> a selector: the on-screen text for
        # each click, rendered by a generated GetString function hung off the
        # param-table w9 slot (the stock mechanism). Without it the pedal
        # shows the raw integer.
        # The DSP value is still the plain integer, so `max` is fixed by the
        # list length and the coefficient is knob/max as for any plain param.
        vals = p.get("values")
        if vals is not None:
            if (not isinstance(vals, list) or len(vals) < 2
                    or not all(isinstance(v, str) for v in vals)):
                problems.append(f"param '{nm}': values must be a list of 2+ "
                                "strings")
            elif m.get("scaffold") != "cleanroom":
                problems.append(f"param '{nm}': values requires the cleanroom "
                                "scaffold")
            else:
                want_max = len(vals) - 1
                if p.get("max", want_max) != want_max:
                    problems.append(
                        f"param '{nm}': max must be {want_max} (= len(values) "
                        f"- 1), got {p['max']}")
                p["max"] = want_max
                p["value_stride"] = VALUE_STRIDE   # gen_const_data reads this
                for v in vals:
                    if not v.isascii() or not v.isprintable() or not v:
                        problems.append(f"param '{nm}': value {v!r} must be "
                                        "non-empty printable ASCII")
                    elif len(v) > VALUE_MAX_CHARS:
                        problems.append(
                            f"param '{nm}': value {v!r} is {len(v)} chars; the "
                            f"{VALUE_STRIDE}-byte table stride allows "
                            f"{VALUE_MAX_CHARS} + NUL")
                    elif len(v) > VALUE_UI_CHARS:
                        warn(f"param '{nm}': value {v!r} is {len(v)} chars; "
                             f"the pedal truncates past {VALUE_UI_CHARS} unless "
                             "the parameter is selected")
                if p.get("curve") is not None:
                    problems.append(f"param '{nm}': values and curve are "
                                    "mutually exclusive")
                if p.get("smooth_hex") is not None:
                    problems.append(f"param '{nm}': values and smooth are "
                                    "mutually exclusive (a selector must step, "
                                    "not ramp, between values)")
        if ct == "int32" and p.get("curve") is not None:
            problems.append(
                f"param '{nm}': coeff_type 'int32' and curve are mutually exclusive")
        bs = p.setdefault("bpm_sync", False)
        if not isinstance(bs, bool):
            problems.append(f"param '{nm}': bpm_sync must be true or false")
        for sync_kind in _SYNC_SPECS:
            if p.get(sync_kind) is not None:
                _validate_sync_param(m, p, nm, sync_kind, problems)
        if len(nm) > VALUE_UI_CHARS:
            warn(f"param '{nm}': the NAME is {len(nm)} chars; the pedal "
                 f"truncates past {VALUE_UI_CHARS} unless selected")

        # "footswitch_toggle": this param is the firmware's LATCH/UNLATCH
        # footswitch-mode toggle (docs/building-effects.md "Footswitch").
        # Its table entry gets the stock EXCITER/KKFLNG1U flags (w12 |=
        # 0x8000 shown | 0x100000 marker, w13 = 0x02); the firmware reads
        # the mode via the MultiFswTbl the top-level "footswitch" block
        # emits. "trailing": true places it AFTER the UI stop (a pure
        # firmware toggle, EXACTLY EXCITER-shaped), the only placement
        # hardware has validated; a non-trailing footswitch_toggle (a UI
        # selector carrying the flags) is hardware-DISPROVEN (the firmware
        # ignores footswitch mode on a UI knob and the flags mis-parse into
        # a phantom param), so use trailing: true.
        if p.get("footswitch_toggle"):
            if m.get("scaffold") != "cleanroom":
                problems.append(f"param '{nm}': footswitch_toggle requires the "
                                "cleanroom scaffold")
            if not p.get("values"):
                problems.append(f"param '{nm}': footswitch_toggle requires "
                                "'values' (the LATCH/UNLATCH-style labels)")
            if "footswitch" not in m:
                problems.append(f"param '{nm}': footswitch_toggle requires a "
                                "top-level 'footswitch' block")
        if p.get("trailing") and not p.get("footswitch_toggle"):
            problems.append(f"param '{nm}': 'trailing' only applies to a "
                            "footswitch_toggle param")

        cv = p.get("curve")
        if cv is not None:
            if cv != "stock_vol":
                problems.append(f"param '{nm}': unknown curve '{cv}' "
                                "(supported: 'stock_vol')")
            elif p.get("max") != 100:
                problems.append(f"param '{nm}': curve 'stock_vol' requires "
                                "max == 100 (the stock VOL knob range)")
            elif m.get("scaffold") != "cleanroom":
                problems.append(f"param '{nm}': curve requires the "
                                "cleanroom scaffold")
        ha = p.get("handler_asm")
        p["handler_asm_path"] = None
        if ha is not None and cv is not None:
            problems.append(f"param '{nm}': curve and handler_asm are "
                            "mutually exclusive")
        if ha is not None:
            if not isinstance(ha, str):
                problems.append(f"param '{nm}': handler_asm must be a path")
            elif p.get("smooth_hex") is not None:
                problems.append(f"param '{nm}': handler_asm and smooth are "
                                "mutually exclusive")
            elif m.get("scaffold") != "cleanroom":
                problems.append(f"param '{nm}': handler_asm requires the "
                                "cleanroom scaffold")
            else:
                hp = (path.parent / ha).resolve()
                if not hp.is_file():
                    problems.append(f"param '{nm}': handler_asm not found: "
                                    f"{hp}")
                else:
                    p["handler_asm_path"] = str(hp)
        p["edit_c"] = False   # populated after cl6x by detect_edit_c_handlers()
    expl_slots = [p.get("slot") for p in m["params"]
                  if p.get("slot") is not None]
    if len(set(expl_slots)) != len(expl_slots):
        problems.append("duplicate explicit param 'slot' values")
    sb = m.setdefault("state_bytes", STATE_BYTES_FLOOR)
    if not isinstance(sb, int) or not (0 <= sb <= STATE_BYTES_MAX):
        problems.append(f"state_bytes must be 0..{STATE_BYTES_MAX} "
                        "(proven floor of the firmware scratch area)")
    elif m.get("scaffold") == "cleanroom" and sb > STATE_BYTES_MAX - 4:
        problems.append(f"state_bytes must be <= {STATE_BYTES_MAX - 4} on the "
                        "cleanroom scaffold: the init-written state guard "
                        "lives in the word after the declared state")
    # "init_edit_calls": stock-style init-time edit-handler CALLPs so the
    # user's params survive the _init re-run the host does on every chain
    # edit. Default ON.
    iec = m.setdefault("init_edit_calls", m.get("scaffold") == "cleanroom")
    if not isinstance(iec, bool):
        problems.append("init_edit_calls must be true or false")
    elif iec and m.get("scaffold") != "cleanroom":
        problems.append("init_edit_calls requires the cleanroom scaffold")
    # host smoothing depends on init_edit_calls: without the init-time edit
    # CALLPs the ctx[4] service degrades to instant writes (docs/zd2-abi.md
    # ctx word 4). Refuse the silent footgun.
    if not iec and any(p.get("smooth_hex") is not None for p in m["params"]):
        problems.append('"smooth" requires init_edit_calls: true (the '
                        "ctx[4] host smoothing service only ramps for "
                        "coeffs whose handler was CALLPed at init)")
    # Optional "dll_fields": {"<byte-offset>": <value>}: extra caller-
    # struct writes in the Dll stub (cleanroom scaffold only). Stock
    # delays/reverbs write +20/+24 (+28/+8 for some); the meaning is under
    # investigation, and probe effects use this hook to mimic them.
    # Offsets 0/4/12 are the documented fields and are banned.
    df_in = m.get("dll_fields", {})
    df = {}
    if not isinstance(df_in, dict):
        problems.append("dll_fields must be an object of offset -> value")
    else:
        for k, v in df_in.items():
            try:
                off = int(k, 0) if isinstance(k, str) else int(k)
                val = int(v, 0) if isinstance(v, str) else int(v)
            except (TypeError, ValueError):
                problems.append(f"dll_fields entry {k!r}: {v!r} not integers")
                continue
            if off in (0, 4, 12) or off % 4 or not (8 <= off <= 60):
                problems.append(f"dll_fields offset {off}: must be a word "
                                "offset in 8..60, not 0/4/12")
            if not (0 <= val <= 0xffffffff):
                problems.append(f"dll_fields +{off}: value out of u32 range")
            df[off] = val
        if df and m.get("scaffold") != "cleanroom":
            problems.append("dll_fields requires the cleanroom scaffold")
    m["dll_fields"] = df
    # Optional "footswitch": {"sub_word": <u32>, "slot": <0..3>}: emit the
    # firmware footswitch-config (a 4-slot MultiFswTbl + a 1-word sub-table)
    # and wire it into the Dll caller-struct at +8, replicating the stock
    # EXCITER/BOMBER layout (docs/building-effects.md "Footswitch"; the
    # effect code never reads it; the firmware does). Required for a
    # `footswitch_toggle` param to actually change footswitch behavior.
    # Hardware-validated 2026-07-25 (WfMerge v2.04 on an MS-70CDR+): the
    # default sub_word 0x100 gives a working LATCH/UNLATCH (momentary)
    # footswitch; other sub_word bitfields are stock-observed (LOOPROLL
    # 0x104) but not decoded.
    fsw = m.get("footswitch")
    if fsw is not None:
        if m.get("scaffold") != "cleanroom":
            problems.append("footswitch requires the cleanroom scaffold")
        elif not isinstance(fsw, dict):
            problems.append("footswitch must be an object")
        else:
            sw = fsw.setdefault("sub_word", 0x00000100)
            slot = fsw.setdefault("slot", 0)
            if not isinstance(sw, int) or not (0 <= sw <= 0xFFFFFFFF):
                problems.append("footswitch.sub_word must be a u32")
            if not isinstance(slot, int) or not (0 <= slot <= 3):
                problems.append("footswitch.slot must be 0..3 (the "
                                "footswitch number)")
            if not any(p.get("footswitch_toggle") for p in m["params"]):
                problems.append("footswitch block requires a param with "
                                "footswitch_toggle: true")
    # Optional big-kernel keys (cleanroom only). "kernel_section": "text"
    # places the kernel in .text instead of the 1472-B .audio convention,
    # stock-precedented (DELAY_C's audio fn is in .text; the big reverbs run
    # entirely from .text, up to 72 KB). "allow_stack": true relaxes the
    # SAFE-DSP no-stack/no-callee-saved rule for the kernel, also stock-
    # precedented (B_CHORUS's audio fn opens with ADDK -264,B15). Both are
    # hardware-proven (docs/zd2-abi.md).
    ks = m.setdefault("kernel_section", "audio")
    if ks not in ("audio", "text"):
        problems.append('kernel_section must be "audio" or "text"')
    elif ks == "text" and m.get("scaffold") != "cleanroom":
        problems.append('kernel_section "text" requires the cleanroom scaffold')
    ast = m.setdefault("allow_stack", False)
    if not isinstance(ast, bool):
        problems.append("allow_stack must be true or false")
    elif ast and m.get("scaffold") != "cleanroom":
        problems.append("allow_stack requires the cleanroom scaffold")
    # "info_word0": <int> overrides the container INFO chunk's leading
    # u32 (finalize_container patches it). Across the stock corpus this word
    # is a UI/effect-class enum: 0 = normal (144 effects), 1 = graphic-EQ
    # slider bank (the 4 GEQ effects), 2 = LINE SEL alone. Leave it 0 for an
    # ordinary effect.
    iw0 = m.get("info_word0")
    if iw0 is not None and not (isinstance(iw0, int)
                                and 0 <= iw0 <= 0xFFFFFFFF):
        problems.append("info_word0 must be a u32 integer (0..0xFFFFFFFF)")
    # "init_onf_call": have _init also tail-call the _onf handler on every
    # re-init (chain edit). A word0=2 router's ctx[2]->amp gate can go stale
    # across a chain edit; re-running _onf at init re-asserts the
    # router/bypass state. Defaults true for word0=2 routers (they need it),
    # false otherwise (ordinary effects do not have the quirk). Cleanroom
    # only; register-safe (A2/B5/B2 survive the edit CALLPs).
    ionf = m.setdefault("init_onf_call", m.get("info_word0") == 2)
    if not isinstance(ionf, bool):
        problems.append("init_onf_call must be true or false")
    elif ionf and m.get("scaffold") != "cleanroom":
        problems.append("init_onf_call requires the cleanroom scaffold")
    # "descriptor_w10": the effect-descriptor (param-table entry 1) word
    # 10. Across the stock corpus this is a per-effect DSP quantity that
    # tracks reverb/delay tail magnitude; it is 0 in 68 of the 149 stock
    # effects. Default 0 (correct for a non-reverb effect); a reverb/delay
    # may set a real value.
    w10 = m.setdefault("descriptor_w10", 0)
    if not (isinstance(w10, int) and 0 <= w10 <= 0xFFFFFFFF):
        problems.append("descriptor_w10 must be a u32 integer (0..0xFFFFFFFF)")
    # "pic_geometry": [w, h] of the in-blob effectTypeImageInfo pic. Blank
    # on cleanroom builds (the pedal renders the .ZIC), so [w, h] is a
    # cosmetic interop dimension; the stock corpus uses several geometries,
    # 23x30 most common. Default [24,30] (loads fine); the blank pic buffer
    # is sized round_up_to_4(ceil(w/8)*h).
    pg = m.setdefault("pic_geometry", [24, 30])
    if not (isinstance(pg, list) and len(pg) == 2
            and all(isinstance(v, int) and 1 <= v <= 256 for v in pg)):
        problems.append("pic_geometry must be [w, h], each an int 1..256")
    else:
        m["pic_bytes"] = ((((pg[0] + 7) // 8) * pg[1]) + 3) & ~3
    # "dspload": the INFO chunk trailing float32. The pedal gates patch
    # composition on the DECLARED value against a budget of 270 raw; Guitar
    # Lab displays raw/2.7 as a % (the pedal shows no numbers). Default None
    # keeps the template default (8.0 raw = 3.0%); set it to declare an
    # honest load. finalize_container patches it.
    dl = m.get("dspload")
    if dl is not None and not (isinstance(dl, (int, float))
                               and 0 <= dl <= 270):
        problems.append("dspload must be a number 0..270 raw "
                        "(the proven budget; Guitar Lab shows raw/2.7 %)")
    # "strip": ship the container blob with .debug_*/.symtab/.strtab
    # removed (loader-safe, hardware-proven). Default ON so DIY effects ship
    # stripped; set false only when the shipped file itself must carry
    # symbols. Intermediates (.out, _rebuilt.ZD2) always keep their symbols
    # for the verify stages and debugging.
    if not isinstance(m.setdefault("strip", True), bool):
        problems.append("strip must be a boolean")
    # "const_blob": {"symbol": .., "words": .., "init": <file, optional>}
    # declares a named const data reserve (lookup tables, wavetables, patch
    # blobs) the cleanroom scaffold emits at the END of its own .const
    # input section. Rationale: a large kernel-C const
    # array forms its own .const input section and lnk6x packs same-name
    # input sections by DESCENDING SIZE, so anything bigger than the
    # scaffold's .const lands AHEAD of the param table, breaking the
    # loader contract (verify_cleanroom "table not first"). Inside the
    # scaffold's single input section, content is file-ordered: table
    # first, any blob size. The kernel declares
    # `extern const uint32_t <symbol>[];`. "init" (path relative to the
    # manifest) preloads the leading words little-endian (padded to a
    # word boundary); the remainder is zero-filled.
    CONST_BLOB_MAX_WORDS = 16384          # 64 KB, below the stock 72-KB
    cb_in = m.get("const_blob")           # reverb blobs, far above need
    if cb_in is not None:
        cb_problems = []
        if m.get("scaffold") != "cleanroom":
            cb_problems.append("const_blob requires the cleanroom scaffold")
        if not isinstance(cb_in, dict):
            cb_problems.append("const_blob must be an object")
            cb_in = {}
        sym = cb_in.get("symbol")
        words = cb_in.get("words")
        init = cb_in.get("init")
        if not (isinstance(sym, str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", sym)):
            cb_problems.append("const_blob.symbol must be a C identifier")
        elif (sym.startswith(("Aw_P", "Fx_SFX_", "_Fx_SFX_", "__",
                              "picEffectType_"))
              or sym in ("effectTypeImageInfo", m["sym"])):
            cb_problems.append(f"const_blob.symbol '{sym}' collides with "
                               "generated scaffold symbols")
        if not (isinstance(words, int)
                and 1 <= words <= CONST_BLOB_MAX_WORDS):
            cb_problems.append("const_blob.words must be an int "
                               f"1..{CONST_BLOB_MAX_WORDS}")
        init_words = []
        if init is not None and not cb_problems:
            if not isinstance(init, str):
                cb_problems.append("const_blob.init must be a file path")
            else:
                ip = (path.parent / init).resolve()
                if not ip.is_file():
                    cb_problems.append(f"const_blob.init not found: {ip}")
                elif ip.stat().st_size > words * 4:
                    cb_problems.append(
                        f"const_blob.init is {ip.stat().st_size} B > "
                        f"words*4 = {words * 4} B")
                else:
                    raw = ip.read_bytes()
                    raw += b"\0" * (-len(raw) % 4)   # pad to word boundary
                    init_words = list(
                        struct.unpack(f"<{len(raw) // 4}I", raw))
        if cb_problems:
            problems.extend(cb_problems)
        else:
            m["const_blob"] = {"symbol": sym, "words": words,
                               "init_words": init_words,
                               "init_name": init}
    m.setdefault("version", "1.00")
    m.setdefault("display", m["name"])
    # Defaults name nobody: the badge is the author's registered prefix (or
    # XX for a build without an author), the description just the name.
    if "badge" not in m:
        entry = (author_prefix_table().get(m["author"].lower())
                 if isinstance(m.get("author"), str) else None)
        m["badge"] = entry[0] if entry else PLAYGROUND_PREFIX
    m.setdefault("description", f"{m['name']}, a DIY effect.")
    if problems:
        die("; ".join(problems))

    free = [s for s in free_slots if s not in expl_slots]
    for i, p in enumerate(m["params"]):
        p["index"] = i + 2                      # table entry / host param idx
        if p.get("slot") is None:
            p["slot"] = free.pop(0)             # coefficient slot (fill order)
        p.setdefault("explanation", f"Sets {p['name']}.")
    return m


# "models": one manifest, one file per pedal model. The list names the
# models; the FIRST one is the model the manifest's "id" is written for, so
# the id's top byte names a group there (for example 07, SFX, on the
# MS-70CDR+). For every other model the build looks that group's NAME up in
# the model's own table and puts that model's number for it in the id's top
# byte; the rest of the id stays the same. A model without a group of that
# name needs "per_model": {"<model>": {"group": "<a group it has>"}}; without
# it the build refuses (it never picks a group itself). "per_model" may also
# give a model its own "filename", "description" or "target". Each model's
# files go to build/<model>/.
# "one_id": true keeps the manifest's id, all 32 bits, on EVERY model: the
# group is found the same way, but it goes into the file's header group byte
# only (the manifest "group"), and the id's top byte stays the first
# model's. Such a file's group byte and id top byte differ on a model that
# numbers the group differently; the installer and the effect list take
# that only with the zoom-zt2 group patch (docs/effect-ids.md).
PER_MODEL_KEYS = ("group", "filename", "description", "target")


def expand_models(raw: dict) -> list:
    """[(model, manifest)] for a manifest with a "models" list: one
    single-model manifest per model, in the list's order, each then checked
    by load_manifest like any manifest. [] for a manifest without the key.
    Raises ValueError with every problem found."""
    if "models" not in raw:
        if "per_model" in raw:
            raise ValueError('"per_model" needs a "models" list')
        if "one_id" in raw:
            raise ValueError('"one_id" needs a "models" list (a manifest '
                             'for one model names its "group" instead)')
        return []
    from model_groups import MODEL_GROUP_NAMES
    problems = []
    models = raw["models"]
    if (not isinstance(models, list) or not models
            or not all(isinstance(x, str) for x in models)):
        raise ValueError('"models" must be a list of model names, e.g. '
                         '["ms-70cdr+", "ms-60b+", "ms-80ir+"]')
    models = [x.lower() for x in models]
    for x in models:
        if x not in MODEL_GROUP_NAMES:
            problems.append(f"unknown model {x!r} in \"models\" (known: "
                            f"{sorted(MODEL_GROUP_NAMES)})")
    if len(set(models)) != len(models):
        problems.append('"models" names a model twice')
    if "model" in raw:
        problems.append('"model" and "models" do not go together: list '
                        'every model in "models"')
    if "target" in raw:
        problems.append('"target" and "models" do not go together: give a '
                        'model its own target in "per_model"')
    if "group" in raw:
        problems.append('"group" and "models" do not go together: the '
                        'group comes from the id and "per_model"')
    one_id = raw.get("one_id", False)
    if not isinstance(one_id, bool):
        problems.append('"one_id" must be true or false')
    per = raw.get("per_model", {})
    if not isinstance(per, dict):
        problems.append('"per_model" must map a model name to its settings')
        per = {}
    per = {str(k).lower(): v for k, v in per.items()}
    for x, settings in per.items():
        if x not in models:
            problems.append(f'"per_model" names {x!r}, which is not in '
                            f'"models"')
        elif not isinstance(settings, dict):
            problems.append(f'"per_model" {x!r} must be an object')
        else:
            for k in settings:
                if k not in PER_MODEL_KEYS:
                    problems.append(f'"per_model" {x!r}: {k!r} cannot be '
                                    f'set per model (only '
                                    f'{", ".join(PER_MODEL_KEYS)})')
    eid_text = raw.get("id")
    if not (isinstance(eid_text, str)
            and re.fullmatch(r"[0-9a-fA-F]{8}", eid_text)):
        problems.append(f"id {eid_text!r} must be 8 hex digits")
    if problems:
        raise ValueError("; ".join(problems))

    eid = int(eid_text, 16)
    base = models[0]
    base_name = MODEL_GROUP_NAMES[base].get(eid >> 24)
    if base_name is None:
        raise ValueError(
            f"the id's top byte {eid >> 24:02x} is not a group on the "
            f"{base}, the first model in \"models\" (its groups: "
            f"{sorted(MODEL_GROUP_NAMES[base].items())})")
    if "group" in per.get(base, {}):
        raise ValueError(
            f'"per_model" {base!r} sets a group, but the id gives the first '
            f"model's group ({base_name})")
    out = []
    for x in models:
        settings = per.get(x, {})
        want = settings.get("group", base_name)
        if not isinstance(want, str):
            raise ValueError(f'"per_model" {x!r}: group must be a name, '
                             f'e.g. "TOOL"')
        found = [n for n, nm in MODEL_GROUP_NAMES[x].items()
                 if nm == want.upper()]
        if not found:
            raise ValueError(
                f"the {x} has no group named {want.upper()} (its groups: "
                f"{', '.join(MODEL_GROUP_NAMES[x][n] for n in sorted(MODEL_GROUP_NAMES[x]))}); "
                f"name one for it: \"per_model\": {{\"{x}\": {{\"group\": "
                f"\"...\"}}}}")
        m = json.loads(json.dumps(raw))
        m.pop("models")
        m.pop("per_model", None)
        m.pop("one_id", None)
        m["model"] = x
        if one_id:
            m["id"] = f"{eid:08x}"
            m["group"] = found[0]
        else:
            m["id"] = f"{(found[0] << 24) | (eid & 0xFFFFFF):08x}"
        for k in ("filename", "description", "target"):
            if k in settings:
                m[k] = settings[k]
        out.append((x, m))
    return out


def selftest() -> int:
    """Offline checks of expand_models (no compiler, no pedal)."""
    fails = []

    def check(label, ok):
        print(f"{'ok  ' if ok else 'FAIL'}  {label}")
        if not ok:
            fails.append(label)

    def refused(raw, word):
        try:
            expand_models(raw)
        except ValueError as e:
            return word in str(e)
        return False

    gain = {"name": "DIY Gain", "filename": "XXGAIN", "id": "07001000",
            "kernel": "gain.c", "params": []}
    check("no \"models\": nothing to expand", expand_models(gain) == [])
    three = dict(gain, models=["ms-70cdr+", "ms-60b+", "ms-80ir+"],
                 per_model={"ms-80ir+": {"group": "TOOL",
                                         "filename": "XXGAIN80"}})
    got = {x: m for x, m in expand_models(three)}
    check("three models, in order",
          [x for x, _ in expand_models(three)]
          == ["ms-70cdr+", "ms-60b+", "ms-80ir+"])
    check("MS-70CDR+ keeps the id 07001000",
          got["ms-70cdr+"]["id"] == "07001000")
    check("MS-60B+ SFX is group 9: 09001000",
          got["ms-60b+"]["id"] == "09001000")
    check("MS-80IR+ TOOL is group 6: 06001000, its own filename",
          got["ms-80ir+"]["id"] == "06001000"
          and got["ms-80ir+"]["filename"] == "XXGAIN80"
          and got["ms-60b+"]["filename"] == "XXGAIN")
    check("each manifest names its model, no models/per_model left",
          all(m["model"] == x and "models" not in m and "per_model" not in m
              for x, m in got.items()))
    check("the input manifest is not changed",
          three["per_model"]["ms-80ir+"]["group"] == "TOOL"
          and "model" not in three)
    check("MS-50G+ from an MS-70CDR+ id: same id",
          dict(expand_models(dict(gain, models=["ms-70cdr+", "ms-50g+"])))
          ["ms-50g+"]["id"] == "07001000")
    one = {x: m for x, m in expand_models(dict(three, one_id=True))}
    check("one_id: every model keeps the id 07001000",
          all(m["id"] == "07001000" for m in one.values()))
    check("one_id: the group goes into \"group\": 7, 9 (SFX), 6 (TOOL)",
          [one[x]["group"] for x in ("ms-70cdr+", "ms-60b+", "ms-80ir+")]
          == [7, 9, 6])
    check("one_id: no one_id key left, per-model filename kept",
          all("one_id" not in m for m in one.values())
          and one["ms-80ir+"]["filename"] == "XXGAIN80")
    check("without one_id no manifest carries a group",
          all("group" not in m for m in got.values()))
    check("one_id without \"models\": refused",
          refused(dict(gain, one_id=True), "needs a \"models\" list"))
    check("one_id that is not true or false: refused",
          refused(dict(three, one_id="yes"), "must be true or false"))
    check("\"group\" beside \"models\": refused",
          refused(dict(three, group=9), "do not go together"))
    check("SFX on the MS-80IR+ without a per_model group: refused",
          refused(dict(gain, models=["ms-70cdr+", "ms-80ir+"]),
                  "has no group named SFX"))
    check("a group the model lacks, named per model: refused",
          refused(dict(gain, models=["ms-70cdr+", "ms-80ir+"],
                       per_model={"ms-80ir+": {"group": "REVERB"}}),
                  "has no group named REVERB"))
    check("a group for the first model: refused",
          refused(dict(gain, models=["ms-70cdr+"],
                       per_model={"ms-70cdr+": {"group": "SFX"}}),
                  "the id gives the first model's group"))
    check("an id whose top byte is no group on the first model: refused",
          refused(dict(gain, id="05001000", models=["ms-70cdr+"]),
                  "is not a group on the ms-70cdr+"))
    check("\"model\" beside \"models\": refused",
          refused(dict(gain, model="ms-60b+", models=["ms-60b+"]),
                  "do not go together"))
    check("\"target\" beside \"models\": refused",
          refused(dict(gain, target="0x0090", models=["ms-60b+"]),
                  "per_model"))
    check("an unknown model: refused",
          refused(dict(gain, models=["ms-70cdr+", "ms-200d+"]),
                  "unknown model"))
    check("a model twice: refused",
          refused(dict(gain, models=["ms-60b+", "MS-60B+"]), "twice"))
    check("per_model for a model not listed: refused",
          refused(dict(gain, models=["ms-70cdr+"],
                       per_model={"ms-60b+": {}}), "not in"))
    check("per_model sets the id: refused",
          refused(dict(gain, models=["ms-70cdr+", "ms-60b+"],
                       per_model={"ms-60b+": {"id": "09001001"}}),
                  "cannot be set per model"))
    check("per_model without models: refused",
          refused(dict(gain, per_model={}), "needs a \"models\" list"))
    check("an empty models list: refused",
          refused(dict(gain, models=[]), "must be a list"))
    print(f"selftest: FAIL ({len(fails)} cases)" if fails
          else "selftest: PASS")
    return 1 if fails else 0


def macro_name(pname: str) -> str:
    return "SH_PARAM_" + re.sub(r"[^A-Za-z0-9]", "_", pname).upper()


def edit_macro_name(pname: str) -> str:
    return "SH_EDIT_" + re.sub(r"[^A-Za-z0-9]", "_", pname).upper()


# --------------------------------------------------------------------------
# generation
# --------------------------------------------------------------------------

def gen_params_header(m: dict) -> str:
    import zd2_scaffold
    audio_fn = f"Fx_SFX_{m['sym']}"
    lines = [
        "/* generated by tools/zd2_make_effect.py; do not edit.",
        f" * effect: {m['name']} (id {m['id']})",
        " * ABI: docs/zd2-abi.md. */",
        "#ifndef SH_PARAMS_H",
        "#define SH_PARAMS_H",
        "#include <stdint.h>",
        "",
        "/* the scaffold param table points at this symbol; the pragma places",
        " * the kernel in the dedicated .audio section (vaddr 0x7800), unless",
        ' * the manifest says "kernel_section": "text" (big kernels;',
        " * stock-precedented, see docs/zd2-abi.md) */",
        f"#define SH_AUDIO_FN {audio_fn}",
    ] + ([f'#pragma CODE_SECTION({audio_fn}, ".audio")']
         if m["kernel_section"] == "audio" else []) + [
        f"void {audio_fn}(void **instance, void **ctx);",
        "",
        "/* block geometry: 16 float32 frames per channel per call,",
        " * channel A at eff[0..15], channel B at eff[16..31], in place */",
        "#define SH_FRAMES        16",
        "#define SH_CH_B_OFFSET   16",
        "",
        "/* coeff[0] = firmware bypass crossfade, ramps 0..1 (docs/zd2-abi.md);",
        " * kernels should mix dry*(1-fade) + wet*fade for click-free bypass */",
        "#define SH_COEFF_BYPASS  0",
        "",
        "/* ctx word indices: the chain buses. EFF is hardware-proven",
        " * (every port). GTRIN is the pedal-input buffer that stock N_GATE",
        " * and ZNR read for DETCT=GTRIN: mono, 16 words, READ-ONLY here.",
        " * LEGACY_IN (ctx[8]) reads as ZEROS on hardware and its +64 region",
        " * is live firmware state; never use it. OUT/SHUTTLE are G-series",
        " * decode lore, unverified on the plus. */",
        "#define SH_CTX_GTRIN     0  /* pedal-input buffer (float32[16]) */",
        "#define SH_CTX_EFF       1  /* effect bus, in-place (float32[32]) */",
        "#define SH_CTX_OUT       2  /* pedal-output accumulator (unverified) */",
        "#define SH_CTX_SHUTTLE   7  /* -> current-sample word (reported) */",
        "#define SH_CTX_LEGACY_IN 8  /* zeros on MS-70CDR+; do not use */",
        "",
        f"#define SH_SAMPLE_RATE   44100.0f  /* confirmed: stock DELAY_C "
        f"computes samples = ms*441/10 (docs/zd2-abi.md) */",
        f"#define SH_STATE_BYTES   {max(m['state_bytes'], STATE_BYTES_FLOOR)}"
        "  /* zeroed at init; instance[2] */",
        "",
    ] + ([
        "/* init-written state guard: _init stores the magic at state word",
        " * SH_STATE_GUARD_WORD after zeroing. A kernel that dereferences ctx",
        " * slots beyond SH_CTX_EFF must verify it and fail closed to exact",
        " * pass-through: during chain edits the audio fn can run against a",
        " * not-yet-initialized instance. */",
        f"#define SH_STATE_GUARD       0x{zd2_scaffold.STATE_GUARD:08x}u",
        f"#define SH_STATE_GUARD_WORD  {m['state_bytes'] // 4}",
        "",
    ] if m["scaffold"] == "cleanroom" and m["state_bytes"] > 0 else []) + [
        f"#define SH_NUM_PARAMS    {len(m['params'])}",
    ]
    for p in m["params"]:
        if p.get("curve") == "stock_vol":
            rng = "stock VOL curve amplitude 0..1.5 (unity at 80)"
        elif p.get("coeff_type") == "int32":
            rng = f"int32 0..{p['max']}"
        else:
            rng = "coeff 0..1"
        lines.append(
            f"#define {macro_name(p['name'])} {p['slot']}"
            f"  /* '{p['name']}' knob 0..{p['max']} -> {rng},"
            f" default {p['default']} */")
    lines += [
        "",
        "/* host parameter ramp/smoothing helpers (ctx[3..6]; docs/zd2-abi.md) */",
        "typedef void (*sh_ramp_f32_fn)(float *dest, float target, float rate);",
        "typedef void (*sh_ramp_i32_fn)(int32_t *dest, int32_t target, int32_t rate);",
        "",
        "static inline void sh_ramp_f32(void **ctx, float *dest, float target, float rate) {",
        "    sh_ramp_f32_fn fn = ctx ? (sh_ramp_f32_fn)ctx[3] : (sh_ramp_f32_fn)0;",
        "    if (fn) fn(dest, target, rate); else *dest = target;",
        "}",
        "",
        "static inline void sh_smooth_f32(void **ctx, float *dest, float target, float rate) {",
        "    sh_ramp_f32_fn fn = ctx ? (sh_ramp_f32_fn)ctx[4] : (sh_ramp_f32_fn)0;",
        "    if (fn) fn(dest, target, rate); else *dest = target;",
        "}",
        "",
        "static inline void sh_ramp_i32(void **ctx, int32_t *dest, int32_t target, int32_t rate) {",
        "    sh_ramp_i32_fn fn = ctx ? (sh_ramp_i32_fn)ctx[5] : (sh_ramp_i32_fn)0;",
        "    if (fn) fn(dest, target, rate); else *dest = target;",
        "}",
        "",
        "static inline void sh_smooth_i32(void **ctx, int32_t *dest, int32_t target, int32_t rate) {",
        "    sh_ramp_i32_fn fn = ctx ? (sh_ramp_i32_fn)ctx[6] : (sh_ramp_i32_fn)0;",
        "    if (fn) fn(dest, target, rate); else *dest = target;",
        "}",
        "",
        "/* host BPM sync helper: ctx[34] (ctx+136) = note_to_ms(note_idx, max_ms);",
        " * returns duration in ms (1..max_ms) or 0 if unavailable / out of range */",
        "typedef int (*sh_note_to_ms_fn)(int note_idx, int max_ms);",
        "",
        "static inline int sh_note_to_ms(void **ctx, int note_idx, int max_ms) {",
        "    sh_note_to_ms_fn fn = ctx ? (sh_note_to_ms_fn)ctx[34] : (sh_note_to_ms_fn)0;",
        "    if (!fn) return 0;",
        "    int ms = fn(note_idx, max_ms);",
        "    return (ms > 0 && ms <= max_ms) ? ms : 0;",
        "}",
        "",
        "/* bind a SH_EDIT_<NAME> hook to a shared static C helper */",
        "#define SH_BIND_EDIT(target, fn) \\",
        "    void target(int click, float *coeff, void **ctx, int slot) { \\",
        "        fn(click, coeff, ctx, slot); \\",
        "    }",
        "",
        "/* optional C edit-handler hooks: define void SH_EDIT_<NAME>(...) in your",
        " * .c file (or bind with SH_BIND_EDIT) and the builder auto-wires it */",
    ]
    for p in m["params"]:
        k = p["index"]
        lines.append(f"#define {edit_macro_name(p['name'])} Aw_P{k}_edit_c")
        lines.append(
            f"void Aw_P{k}_edit_c(int click, float *coeff, void **ctx, int slot);")
    lines += ["", "#endif /* SH_PARAMS_H */", ""]
    return "\n".join(lines)


PARAM_W12_UI_STOP         = 0x000002  # Last UI-visible knob (stops the UI knob-page walk)
PARAM_W12_PHYSICAL_END    = 0x000004  # Physical end of the param table (must sit on final entry)
PARAM_W12_UI_KNOB         = 0x000010  # Standard UI-visible knob / selector parameter
PARAM_W12_BPM_SYNC        = 0x000020  # Host BPM / time-sync parameter (paired with PARAM_W13_BPM_SYNC)
PARAM_W12_POST_UI_SHOWN   = 0x008000  # Shown after the UI stop (e.g. trailing footswitch toggle)
PARAM_W12_FOOTSWITCH_MODE = 0x100000  # Footswitch LATCH/UNLATCH mode toggle marker (stock EXCITER)

PARAM_W13_FOOTSWITCH_MODE = 0x02      # Footswitch-mode toggle marker in w13
PARAM_W13_BPM_SYNC        = 0x20      # Host BPM / time-sync parameter flag in w13


def param_table_flags(m: dict, p: dict) -> tuple:
    """(w12, w13) for a param-table entry, accounting for the optional
    footswitch-mode toggle (docs/building-effects.md "Footswitch") and
    bpm_sync flag.

    Normal params: w12 = 0x16 on the LAST UI knob (UI_KNOB | PHYSICAL_END |
    UI_STOP), 0x10 otherwise; w13 = 0.

    A "footswitch_toggle" param carries the stock EXCITER/KKFLNG1U flags
    (w12 |= FOOTSWITCH_MODE | POST_UI_SHOWN; w13 |= FOOTSWITCH_MODE). Two
    placements:
      - "trailing": true  -> post-UI-stop toggle (matches EXCITER's ON/OFF =
        LATCH/UnLATCH, 0x108004); hardware-validated placement.
      - trailing absent   -> UI knob + mode flags (0x118016 when last);
        hardware-DISPROVEN as a footswitch, kept only for expressibility.

    A "bpm_sync" param sets bit 0x20 in both w12 and w13 so the firmware
    re-invokes its edit handler on global BPM changes.
    """
    params = m["params"]
    ui_knobs = [q for q in params if not q.get("trailing")]
    is_ui = not p.get("trailing")
    is_last_ui = bool(ui_knobs) and p is ui_knobs[-1]
    is_last_entry = p is params[-1]
    is_fsw = bool(p.get("footswitch_toggle"))
    is_bpm = bool(p.get("bpm_sync"))

    w12 = (
        (PARAM_W12_UI_KNOB * is_ui)
        | (PARAM_W12_UI_STOP * is_last_ui)
        | (PARAM_W12_PHYSICAL_END * is_last_entry)
        | ((PARAM_W12_FOOTSWITCH_MODE | PARAM_W12_POST_UI_SHOWN) * is_fsw)
        | (PARAM_W12_BPM_SYNC * is_bpm)
    )
    w13 = (
        (PARAM_W13_FOOTSWITCH_MODE * is_fsw)
        | (PARAM_W13_BPM_SYNC * is_bpm)
    )
    return w12, w13


def gen_table_entries(m: dict) -> str:
    out = []
    for p in m["params"]:
        w0, w1, w2 = struct.unpack(
            "<3I", p["name"].encode("ascii").ljust(12, b"\0"))
        w12, w13 = param_table_flags(m, p)
        w13_tags = [tag for bit, tag in (
            (PARAM_W13_FOOTSWITCH_MODE, "footswitch-mode toggle"),
            (PARAM_W13_BPM_SYNC, "bpm_sync"),
        ) if w13 & bit]
        w13_note = f"\t\t; w13 ({' + '.join(w13_tags)})" if w13_tags else ""
        sync = param_sync_cfg(p)
        if p.get("values"):
            w9_line = (f"           .word Aw_P{p['index']}_str"
                       f"\t\t; w9 = value-display fn ({'/'.join(p['values'])})")
        elif sync:
            desc = (f"dual {sync['unit']}/note display fn ({sync['range_desc']} + notes)"
                    if sync["notes"] else f"{sync['unit']} display fn ({sync['range_desc']})")
            w9_line = f"           .word Aw_P{p['index']}_str\t\t; w9 = {desc}"
        else:
            w9_line = ("           .word 0x00000000\t\t; w9 = 0: host renders the"
                       " integer")
        out += [
            f"           .word 0x{w0:08x}\t\t; param '{p['name']}' (user param)",
            f"           .word 0x{w1:08x}",
            f"           .word 0x{w2:08x}",
            f"           .word 0x{p['max']:08x}\t\t; max",
            f"           .word 0x{p['default']:08x}\t\t; default",
            f"           .word 0x{p['max']:08x}\t\t; w5 = max (stock knob convention)",
            "           .word 0x00000000",
            f"           .word Aw_P{p['index']}_edit",
            "           .word 0x00000000",
            w9_line,
            "           .word 0x00000000",
            "           .word 0x00000000",
            f"           .word 0x{w12:08x}\t\t; w12"
            + ("  (footswitch-mode toggle)" if w12 & PARAM_W12_POST_UI_SHOWN
               else "  (0b110 = LAST user param)"
               if (w12 & (PARAM_W12_UI_STOP | PARAM_W12_PHYSICAL_END))
               == (PARAM_W12_UI_STOP | PARAM_W12_PHYSICAL_END)
               else ""),
            f"           .word 0x{w13:08x}{w13_note}",
        ]
    return "\n".join(out)


def param_default_coeff(p: dict) -> float:
    """ROM _Coe default for a param: the value its edit handler would
    compute. Curve params store curve(default) (an AMPLITUDE, so the
    pre-CALLP window and the host smoothing ramp both start from the
    right level); plain params store default/max."""
    d = p["default"]
    if p.get("curve") == "stock_vol":
        return d / 80.0 if d <= 80 else 1.0 + (d - 80) / 40.0
    return d / p["max"]


def param_default_word(p: dict) -> int:
    """ROM _Coe 32-bit word for a param: raw int32 default click when
    coeff_type == 'int32', otherwise IEEE-754 float32 bits."""
    if p.get("coeff_type") == "int32":
        return p["default"] & 0xFFFFFFFF
    return f32_hex(param_default_coeff(p))


def gen_coe_words(m: dict) -> str:
    # the scaffold's _Coe is 16 words
    import zd2_scaffold
    n_words = zd2_scaffold.COE_WORDS
    coe = [0] * n_words
    for p in m["params"]:
        coe[p["slot"]] = param_default_word(p)
    lines = []
    slot_notes = {0: "bypass fade (host)", 1: "bypass fade (host)",
                  2: "reserved", 4: "unknown host writer, keep 0"}
    by_slot = {p["slot"]: p for p in m["params"]}
    for i, w in enumerate(coe):
        note = (f"[{i}] '{by_slot[i]['name']}' default "
                f"{by_slot[i]['default']}/{by_slot[i]['max']}"
                if i in by_slot else f"[{i}] {slot_notes.get(i, 'unused')}")
        lines.append(f"           .word 0x{w:08x}\t\t; {note}")
    return "\n".join(lines)


def gen_handlers(m: dict) -> str:
    out, spliced = [], set()
    for p in m["params"]:
        hp = p.get("handler_asm_path")
        if hp:
            src = Path(hp).read_text()
            # the param table references Aw_P<k>_edit; the custom file must
            # define (and .def, for the verifier's symtab lookup) each label
            for want in (f"Aw_P{p['index']}_edit:",
                         f".def Aw_P{p['index']}_edit"):
                assert want in src, \
                    f"custom handler {hp} must contain '{want}'"
            if hp not in spliced:
                spliced.add(hp)
                out.append(f"\n; --- CUSTOM handler asm ({Path(hp).name}), "
                           "spliced verbatim (manifest handler_asm) ---\n"
                           + src + "\n")
        elif p.get("edit_c"):
            out.append(HANDLER_C_TEMPLATE.format(
                pname=p["name"], k=p["index"], slot=p["slot"]))
        elif p.get("curve") == "stock_vol":
            smoothed = p["smooth_hex"] is not None
            tail = CURVE_SMOOTH_TAIL if smoothed else CURVE_DIRECT_TAIL
            out.append((CURVE_HEAD + CURVE_COMPUTE_SECTION + tail).format(
                pname=p["name"], k=p["index"], slot=p["slot"],
                off=p["slot"] * 4, svc=p["smooth_svc"],
                rate=p["smooth_hex"] if smoothed else 0,
                tail_kind=(f"+ HOST-SMOOTHED (ctx word {p['smooth_svc']}, "
                           "stock Out_Lv architecture)"
                           if smoothed else "+ direct write")))
        elif p["smooth_hex"] is not None:
            if p.get("coeff_type") == "int32":
                out.append(SMOOTH_INT32_HANDLER_TEMPLATE.format(
                    pname=p["name"], k=p["index"], slot=p["slot"],
                    rate=p["smooth_hex"], off=p["slot"] * 4,
                    svc=p["smooth_svc"]))
            else:
                out.append(SMOOTH_HANDLER_TEMPLATE.format(
                    pname=p["name"], k=p["index"], slot=p["slot"],
                    pmax=p["max"], scale=f32_hex(1.0 / p["max"]),
                    rate=p["smooth_hex"], off=p["slot"] * 4,
                    svc=p["smooth_svc"]))
        elif p.get("coeff_type") == "int32":
            out.append(HANDLER_INT32_TEMPLATE.format(
                pname=p["name"], k=p["index"], slot=p["slot"],
                pmax=p["max"]))
        else:
            out.append(HANDLER_TEMPLATE.format(
                pname=p["name"], k=p["index"], slot=p["slot"],
                pmax=p["max"], scale=f32_hex(1.0 / p["max"])))
        # selector, time, and rate params get a w9 value-display function
        sync = param_sync_cfg(p)
        if p.get("values"):
            out.append(GETSTRING_TEMPLATE.format(
                pname=p["name"], k=p["index"], vmax=p["max"],
                stride=VALUE_STRIDE, shift=VALUE_STRIDE.bit_length() - 1,
                labels="/".join(p["values"])))
        elif sync:
            step = sync["step"]
            scale_step = (
                f"           MVK.S1        {step},A5\n"
                f"           MPY32.M1      A4,A5,A4\n"
                f"           NOP           3\n"
                if step != 1 else ""
            )
            if sync["notes"]:
                out.append(SYNC_STR_TEMPLATE.format(
                    pname=p["name"], k=p["index"],
                    unit=sync["unit"], helper=sync["helper"],
                    min_val=sync["min_val"], max_val=sync["max_val"],
                    range_desc=sync["range_desc"],
                    num_max_click=sync["num_max_click"],
                    note_start=sync["num_max_click"] + 1,
                    scale_step=scale_step,
                    vmax=p["max"], n_notes_max=len(sync["notes"]) - 1,
                    stride=VALUE_STRIDE, shift=VALUE_STRIDE.bit_length() - 1,
                    labels="/".join(sync["notes"])))
            else:
                out.append(SYNC_NUMERIC_STR_TEMPLATE.format(
                    pname=p["name"], k=p["index"],
                    unit=sync["unit"], helper=sync["helper"],
                    min_val=sync["min_val"], max_val=sync["max_val"],
                    range_desc=sync["range_desc"],
                    num_max_click=sync["num_max_click"],
                    scale_step=scale_step))
    return "".join(out)


def handler_landmarks(p: dict) -> tuple:
    """dis6x-normalized landmark instructions for one generated handler
    (direct/smooth/curve/edit_c variant), used by verify_cleanroom."""
    if p.get("edit_c"):
        return (f"MVK.L2 {p['index']},B4",
                f"MVK.L2 {p['slot']},B6",
                "CALLP.S2 __call_stub",
                "BNOP.S2X A1,5")
    if p.get("curve") == "stock_vol":
        frags = (f"MVK.L2 {p['index']},B4",
                 "INTSP.L1 A4,A7", "CMPLT.L1 A4,A8,A0",
                 "MVKH.S1 0x3c4c0000,A3",     # 1/80
                 "MVKH.S1 0x42a00000,A3",     # 80.0f
                 "SUBSP.L1 A7,A3,A7",
                 "MVKH.S1 0x3ccc0000,A3",     # 1/40
                 "ADDSP.L1 A7,A3,A7",
                 "[!A0] MV.L1 A7,A9")
        if p["smooth_hex"] is not None:
            return frags + (f"LDW.D2T2 *+B5[{p['smooth_svc']}],B0",
                            f"MVKH.S1 0x{p['smooth_hex'] & 0xFFFF0000:08x},A3",
                            "ADD.L1 A6,A5,A4", "BNOP.S2X A1,5")
        return frags + (f"STW.D1T1 A9,*+A6[{p['slot']}]", "BNOP.S2X A1,4")
    if p["smooth_hex"] is not None:
        mvkh = f"MVKH.S1 0x{p['smooth_hex'] & 0xFFFF0000:04x},A3"
        if p.get("coeff_type") == "int32":
            return (f"MVK.L2 {p['index']},B4",
                    f"LDW.D2T2 *+B5[{p['smooth_svc']}],B0",
                    f"MVK.S1 0x{p['slot'] * 4:04x},A5",
                    "ADD.L1 A6,A5,A4",
                    mvkh, "MV.L2X A4,B4", "BNOP.S2X A1,5")
        return (f"MVK.L2 {p['index']},B4",
                f"LDW.D2T2 *+B5[{p['smooth_svc']}],B0",
                f"MVK.S1 0x{p['slot'] * 4:04x},A5",
                "ADD.L1 A6,A5,A4",
                mvkh, "INTSP.L1 A4,A0", "MPYSP.M1 A0,A3,A0",
                "BNOP.S2X A1,5")
    if p.get("coeff_type") == "int32":
        return (f"MVK.L2 {p['index']},B4",
                f"STW.D1T1 A4,*+A6[{p['slot']}]",
                "CALLP.S2 __call_stub", "BNOP.S2X A1,4")
    return (f"MVK.L2 {p['index']},B4",
            f"STW.D1T1 A0,*+A6[{p['slot']}]",
            "CALLP.S2 __call_stub", "INTSP.L1 A4,A0",
            "MPYSP.M1 A0,A3,A0", "BNOP.S2X A1,4")


# --------------------------------------------------------------------------
# verification
# --------------------------------------------------------------------------

def dis_sections(path: Path) -> dict:
    # dis6x (TI CGT 8.5.0.LTS) prints NOTHING, exit 0, for a path longer
    # than 256 characters. So it runs from the file's own directory with the
    # bare file name, which keeps the argument short whatever the project
    # path is, and the build fails with a clear message when no section
    # parses instead of a KeyError further on.
    path = Path(path)
    r = subprocess.run([str(TI / "dis6x"), "--all", path.name],
                       cwd=str(path.parent or "."), capture_output=True,
                       text=True)
    sects, cur = {}, None
    for l in r.stdout.splitlines():
        mm = re.match(r"\s*(?:TEXT|DATA) Section (\S+)", l)
        if mm:
            cur = sects.setdefault(mm.group(1), [])
            continue
        if cur is not None and l.strip():
            cur.append(l)
    if not sects:
        die(f"dis6x listed no section of {path} (exit {r.returncode}; "
            f"stderr: {r.stderr.strip()[:300] or 'empty'}). The build runs "
            f"dis6x from the file's directory, so the 256-character path "
            f"limit of TI CGT 8.5.0 is not the cause: check that the file "
            f"exists and that the TI tools at {TI} run.")
    return sects


def norm(lines) -> list:
    out = []
    for l in lines:
        l = re.sub(r"^[0-9a-f]{8}\s+(?:[0-9a-f]{4,8}\s+)?", "", l)
        l = re.sub(r"\s*\(PC[+-]\d+ = 0x[0-9a-f]+\)", "", l)
        l = re.sub(r"\s+", " ", l).strip()
        if l:
            out.append(l)
    return out


def verify_cleanroom(m: dict, builddir: Path, report: list) -> None:
    """Verifier for 'scaffold': 'cleanroom' builds: the whole
    blob is generated, so instead of diffing against a baseline it checks
    every structure against the manifest + docs/zd2-abi.md contract."""
    import io
    from elftools.elf.elffile import ELFFile
    import zd2_scaffold as cr
    import zoomzt2

    s = m["sym"]
    built_p = builddir / f"{m['filename']}.out"
    built = ELFFile(open(built_p, "rb"))

    def symdict(secname):
        sec = built.get_section_by_name(secname)
        return {y.name: y["st_value"] for y in sec.iter_symbols() if y.name}

    dm, symtab = symdict(".dynsym"), symdict(".symtab")

    # --- entry + audio placement
    assert built.header["e_entry"] == symtab[f"Dll_{s}"], "e_entry mismatch"
    kaddr = symtab[f"Fx_SFX_{s}"]
    if m["kernel_section"] == "audio":
        assert kaddr == AUDIO_ADDR, ".audio fn not at 0x7800"
    else:
        # the linker may order the kernel before the scaffold; a non-zero
        # e_entry is stock-normal (DELAY_C's is 0xc6c) and the e_entry
        # assert above already pins the Dll symbol
        assert 0 <= kaddr < AUDIO_ADDR, \
            f"text-placed kernel at {kaddr:#x}, expected inside .text"
    report.append(f"entry: e_entry = Dll_{s} @ {symtab[f'Dll_{s}']:#x}; "
                  f"audio fn Fx_SFX_{s} @ {kaddr:#x}"
                  f" ({m['kernel_section']})")
    if m["dll_fields"]:
        report.append("dll_fields (EXPERIMENTAL caller-struct writes): "
                      + "  ".join(f"+{o}=0x{v:x}"
                                  for o, v in sorted(m["dll_fields"].items())))

    # --- relocation census: loader contract
    bad, reloc_count = [], 0
    for sec in built.iter_sections():
        if sec["sh_type"] == "SHT_RELA" and sec["sh_size"]:
            for r in sec.iter_relocations():
                reloc_count += 1
                if r["r_info_type"] not in OK_RELOC_TYPES:
                    bad.append((sec.name, hex(r["r_offset"]),
                                r["r_info_type"]))
    assert not bad, f"relocs outside the loader contract: {bad}"
    report.append(f"relocs: {reloc_count}, all ABS32/ABS_L16/ABS_H16")

    # --- section census: only the expected alloc sections, no uninit data
    UNWANTED = {".bss", ".neardata", ".far", ".fardata", ".cinit", ".stack",
                ".sysmem", ".cio", ".data", ".switch"}
    alloc = {sec.name for sec in built.iter_sections()
             if sec["sh_flags"] & 0x2 and sec["sh_size"]}      # SHF_ALLOC
    assert not (alloc & UNWANTED), f"unexpected data sections: {alloc & UNWANTED}"
    text = built.get_section_by_name(".text")
    text_cap = 768 + 128 * len(m["params"])   # scaffold + per-handler budget
    text_cap += 96 * sum(1 for p in m["params"] if p.get("curve"))
    text_cap += 1024 * sum(1 for p in m["params"] if p.get("edit_c"))
    sync_cfgs = [c for p in m["params"] if (c := param_sync_cfg(p)) is not None]
    text_cap += 256 * len({c["helper"] for c in sync_cfgs})  # Aw_itoa4 / Aw_itoa_dhz (.align 32)
    text_cap += 96 * len(sync_cfgs)
    for hp in sorted({p["handler_asm_path"] for p in m["params"]
                      if p.get("handler_asm_path")}):
        # custom handler asm: budget 4 B per instruction-looking line + slack
        n = sum(1 for l in Path(hp).read_text().splitlines()
                if l.strip() and not l.strip().startswith((";", ".", "*"))
                and not l.strip().endswith(":"))
        text_cap += 4 * n + 256
    if m["kernel_section"] == "text":
        text_cap += 24576                     # big-kernel budget: .audio stays
                                              # at 0x7800 (30,720 B), so .text
                                              # stays below it even with the
                                              # 10 params the build takes
    assert text["sh_addr"] == 0 and text["sh_size"] <= text_cap, \
        f".text at {text['sh_addr']:#x}, {text['sh_size']} B (cap {text_cap})"
    report.append(f"sections: {sorted(alloc)}; .text {text['sh_size']} B")

    # --- param/function table vs manifest (entries 0/1 from the ABI doc)
    const = built.get_section_by_name(".const").data()
    cbase = built.get_section_by_name(".const")["sh_addr"]
    assert symtab[s] == cbase, "table not first in .const"

    def entry(k):
        return struct.unpack_from("<14I", const, symtab[s] - cbase + k * 0x38)

    e0 = entry(0)
    assert e0[0:3] == cr.pack_name_words("OnOff"), "entry 0 name != OnOff"
    assert e0[3] == 1 and e0[7] == symtab[f"Fx_SFX_{s}_onf"], "entry 0 wrong"
    # OnOff w12 = 0x80000 footswitch special-function marker (footswitch
    # effects only); 0 otherwise (docs/building-effects.md "Footswitch")
    onoff_w12 = 0x00080000 if m.get("footswitch") else 0
    assert e0[12] == onoff_w12, f"entry 0 w12 {e0[12]:#x} != {onoff_w12:#x}"
    assert all(v == 0 for i, v in enumerate(e0) if i not in (0, 1, 3, 7, 12))
    e1 = entry(1)
    assert e1[0:3] == cr.pack_name_words(m["name"][:12]), "entry 1 name wrong"
    assert e1[3] == 0xFFFFFFFF and e1[5] == 1, "entry 1 sentinel/w5 wrong"
    assert e1[7] == symtab[f"Fx_SFX_{s}_init"], "entry 1 init ptr wrong"
    assert e1[8] == symtab[f"Fx_SFX_{s}"], "entry 1 audio ptr wrong"
    assert e1[10] == m["descriptor_w10"], \
        f"entry 1 w10 = {e1[10]:#x}, want {m['descriptor_w10']:#x}"
    for p in m["params"]:
        e = entry(p["index"])
        assert e[0:3] == struct.unpack("<3I",
                                       p["name"].encode().ljust(12, b"\0"))
        assert e[3] == p["max"] and e[4] == p["default"] and e[5] == p["max"]
        assert e[7] == symtab[f"Aw_P{p['index']}_edit"], \
            f"{p['name']}: handler pointer wrong"
        want_w12, want_w13 = param_table_flags(m, p)
        assert e[12] == want_w12, f"{p['name']}: w12 {e[12]:#x} != {want_w12:#x}"
        assert e[13] == want_w13, f"{p['name']}: w13 {e[13]:#x} != {want_w13:#x}"
        assert e[6] == e[8] == e[10] == e[11] == 0
        # w9 = value-display fn for a selector, time, or rate param, else 0
        if param_has_display_fn(p):
            assert e[9] == symtab[f"Aw_P{p['index']}_str"], \
                f"{p['name']}: w9 does not point at its value-display fn"
        else:
            assert e[9] == 0, f"{p['name']}: w9 must be 0 for a plain param"
    report.append(f"param table: {2 + len(m['params'])} entries match the "
                  "manifest + ABI doc; end marker on last param")

    # --- selector, time & rate label tables: the bytes the pedal will actually render
    selectors = [p for p in m["params"] if param_display_labels(p)]
    for p in selectors:
        stride = p["value_stride"]
        base = symtab[f"Aw_P{p['index']}_tab"] - cbase
        is_sync = param_sync_cfg(p) is not None
        for v, label in enumerate(param_display_labels(p)):
            got = const[base + v * stride: base + (v + 1) * stride]
            want = cr.encode_param_label(label, stride, use_note_glyphs=is_sync)
            assert got == want, \
                (f"{p['name']}: label {v} in .const is {got!r}, want {want!r}")
            assert got[-1] == 0, f"{p['name']}: label {v} not NUL-term"
    if selectors:
        report.append(
            "selector labels: " + "; ".join(
                f"{p['name']} = {'/'.join(param_display_labels(p))}" for p in selectors)
            + f" (w9 -> Aw_P<k>_str, {selectors[0]['value_stride']}-byte"
              " stride, NUL-terminated)")

    # --- effectTypeImageInfo + pic (304-byte struct, blank pic)
    ii = symtab["effectTypeImageInfo"] - cbase
    pic = symtab[f"picEffectType_{s}"] - cbase
    pic_w, pic_h = m["pic_geometry"]
    pic_bytes = m["pic_bytes"]
    assert struct.unpack_from("<3I", const, ii) == \
        (pic_w, pic_h, symtab[f"picEffectType_{s}"]), "imageinfo wrong"
    assert const[ii + 12: ii + 304] == bytes(292), "imageinfo tail not zero"
    assert const[pic: pic + pic_bytes] == bytes(pic_bytes), "pic not blank"
    report.append(f"imageinfo: {{{pic_w},{pic_h},->pic}} + zero tail; "
                  f"pic blank ({pic_bytes} B, generic geometry)")

    # --- ROM coefficient defaults (16 words, the 12-param maximum;
    # EVERY unassigned slot must be 0, which subsumes the reserved
    # [0]/[1]/[4] check)
    coe = struct.unpack_from(f"<{cr.COE_WORDS}I", const,
                             symtab[f"_Fx_SFX_{s}_Coe"] - cbase)
    assigned = {p["slot"] for p in m["params"]}
    for p in m["params"]:
        want = param_default_word(p)
        assert coe[p["slot"]] == want, \
            f"_Coe[{p['slot']}] = {coe[p['slot']]:#x}, want {want:#x}"
    for i in range(cr.COE_WORDS):
        if i not in assigned:
            assert coe[i] == 0, f"_Coe[{i}] must stay 0"
    report.append(f"_Coe: {cr.COE_WORDS} words; defaults match manifest "
                  "(default/max as float32); unassigned slots zero")

    # --- optional const_blob: in .const, AFTER _Coe (so the table stayed
    # first, asserted above), sized as declared, init words + zero fill
    cb = m.get("const_blob")
    if cb:
        bsym = cb["symbol"]
        assert bsym in symtab, f"const_blob symbol {bsym} not in symtab"
        boff = symtab[bsym] - cbase
        nbytes = cb["words"] * 4
        assert boff >= symtab[f"_Fx_SFX_{s}_Coe"] - cbase + cr.COE_BYTES, \
            f"const_blob at .const+{boff:#x} not after _Coe"
        assert boff + nbytes <= len(const), \
            f"const_blob {nbytes} B overruns .const ({len(const)} B)"
        want_init = b"".join(struct.pack("<I", w) for w in cb["init_words"])
        got = const[boff:boff + nbytes]
        assert got[:len(want_init)] == want_init, \
            "const_blob init words do not match the init file"
        assert got[len(want_init):] == bytes(nbytes - len(want_init)), \
            "const_blob zero-fill region not zero"
        report.append(
            f"const_blob: '{bsym}' {cb['words']} words at .const+{boff:#x} "
            f"(after _Coe; {len(cb['init_words'])} init words from "
            f"{cb['init_name'] or 'none'}, rest zero); table still first")

    # --- .text: landmark instructions of every generated function, dumped
    # for review; immediates as dis6x renders them (S-unit MVK = 0xNNNN)
    stream = norm(dis_sections(built_p)[".text"])
    (builddir / f"{m['filename']}.text.dis").write_text("\n".join(stream) + "\n")
    body = "\n".join(stream)
    landmarks = {
        f"Dll_{s}": [f"MVK.L1 {2 + len(m['params'])},A0",
                     "STB.D1T1 A0,*+A4[0]", "STW.D1T2 B0,*+A4[1]",
                     "STW.D1T1 A1,*+A4[3]"],
        f"Fx_SFX_{s}_init": ["MVK.S2 0x00ac,B4",
                             f"MVK.S1 0x{cr.COE_BYTES:04x},A6"],
        # dis6x renders MVKL/MVKH halves separately (low / high-shifted)
        f"Fx_SFX_{s}_onf": ["MVK.S2 0x00a0,B4", "MVK.S1 0x6666,A6",
                            "MVKH.S1 0x44300000,A6",
                            "MVKH.S2 0x3f800000,B7"],
        "__call_stub": ["B.S2 B31", "ADDKPC.S2"],
    }
    if m["state_bytes"] > 0:
        import zd2_scaffold
        g = zd2_scaffold.STATE_GUARD
        sb = m["state_bytes"]
        # guard write (MVKL/MVKH halves as dis6x renders them). For a guard word
        # beyond 31 the scaffold forms the address explicitly (STW *+base[ucst5]
        # only encodes word offset 0..31), so match that 3-instruction form.
        if (sb // 4) <= 31:
            guard_frags = [f"STW.D1T1 A5,*+A1[{sb // 4}]"]
        else:
            guard_frags = ["MV.L1 A1,A6", f"ADDK.S1 {sb},A6", "STW.D1T1 A5,*+A6[0]"]
        landmarks[f"Fx_SFX_{s}_init"] += [
            "MVK.S2 0x00b0,B4", f"MVK.S1 0x{sb:04x},A6",
            f"MVK.S1 0x{g & 0xffff:04x},A5",
            f"MVKH.S1 0x{g & 0xffff0000:08x},A5"] + guard_frags
    if m["init_edit_calls"]:
        landmarks[f"Fx_SFX_{s}_init"] += [
            f"CALLP.S2 Aw_P{p['index']}_edit,B3" for p in m["params"]]
    for off, val in m["dll_fields"].items():
        # MVKL/MVKH halves as dis6x renders them: the MVKH immediate is
        # high16 << 16 with a 4-hex-digit minimum (0 -> "0x0000")
        landmarks[f"Dll_{s}"] += [
            f"MVK.S1 0x{val & 0xffff:04x},A2",
            f"MVKH.S1 0x{val & 0xffff0000:04x},A2",
            f"STW.D1T1 A2,*+A4[{off // 4}]"]
    for fn, frags in landmarks.items():
        i = stream.index(f"{fn}:")
        # init needs a wider window: guard write + one CALLP block per param
        # (+2 more instructions when the guard word is beyond 31, the explicit
        # address form; see the state-guard landmark branch above)
        win = 40 + (3 * len(m["params"]) + 6 if fn.endswith("_init") else 0)
        if fn.endswith("_init") and m["state_bytes"] > 0 and (m["state_bytes"] // 4) > 31:
            win += 2
        block = "\n".join(stream[i:i + win])
        for frag in frags:
            assert frag in block, f"{fn} missing '{frag}':\n{block}"
    n_custom = 0
    for p in m["params"]:
        lbl = f"Aw_P{p['index']}_edit:"
        if p.get("handler_asm_path"):
            # hand-written handler: no template to match; the param-table
            # check above already pinned e[7] == symtab[Aw_P<k>_edit] (two
            # params may share one handler address, so the label may appear
            # only once in the dis6x stream); flag for hand review
            assert f"Aw_P{p['index']}_edit" in symtab, f"{lbl} not in symtab"
            n_custom += 1
            report.append(f"param '{p['name']}': CUSTOM handler asm "
                          f"({Path(p['handler_asm_path']).name}): template "
                          "landmark check SKIPPED; hand-review "
                          f"{m['filename']}.text.dis before upload")
            continue
        if p.get("edit_c"):
            csym = f"Aw_P{p['index']}_edit_c"
            assert csym in symtab, f"edit_c handler symbol {csym} not in symtab"
        i = stream.index(lbl)
        block = "\n".join(stream[i:i + (50 if p.get("curve") else 26)])
        for frag in handler_landmarks(p):
            assert frag in block, f"handler {lbl} missing '{frag}':\n{block}"
    # the generated w9 value-display functions (selector + time/rate params)
    for p in [q for q in m["params"] if q.get("values")]:
        lbl = f"Aw_P{p['index']}_str:"
        i = stream.index(lbl)
        block = "\n".join(stream[i:i + 20])
        shift = p["value_stride"].bit_length() - 1
        for frag in (f"MVK.S1 0x{p['max']:04x},A0",   # last valid click
                     "CMPGTU.L1 A4,A0,A1",            # range clamp
                     "[ A1] MV.L1 A0,A4",             # ...applied
                     f"SHL.S1 A4,0x{shift:x},A4",     # click -> byte offset
                     "ADD.L2X B5,A4,B5",              # -> &table[click]
                     "LDW.D2T1 *+B5[0],A5", "LDW.D2T1 *+B5[1],A7",
                     "STW.D2T1 A5,*+B4[0]", "STW.D2T1 A7,*+B4[1]",
                     "BNOP.S2 B3,5"):
            assert frag in block, f"display fn {lbl} missing '{frag}':\n{block}"
    for p in m["params"]:
        sync = param_sync_cfg(p)
        if not sync:
            continue
        helper = sync["helper"]
        assert helper in symtab, f"sync helper symbol {helper} not in symtab"
        lbl = f"Aw_P{p['index']}_str:"
        i = stream.index(lbl)
        block = "\n".join(stream[i:i + (28 if sync["notes"] else 14)])
        frags = ("CMPGTU.L1 A4,A0,A1", f"BNOP.S1 {helper}")
        if sync["notes"]:
            frags += ("LDW.D2T1 *+B5[0],A5", "STW.D2T1 A5,*+B4[0]", "BNOP.S2 B3,5")
        else:
            frags += ("[ A1] MV.L1 A0,A4",)
        for frag in frags:
            assert frag in block, f"sync display fn {lbl} missing '{frag}':\n{block}"
    n_str = sum(1 for p in m["params"] if param_has_display_fn(p))
    report.append(f".text: all {4 + len(m['params']) - n_custom + n_str} "
                  "generated functions carry their landmark instructions "
                  f"(full dump: {m['filename']}.text.dis)")

    # --- provenance: nothing stock enters this build. The blob is the
    # generated scaffold plus your compiled kernel, and the container is
    # synthesized from scratch (tools/zd2_from_scratch.py), so there is no
    # stock input anywhere in the chain to diff against.
    report.append("provenance: generated blob + from-scratch container; "
                  "no stock file enters the build")

    # --- kernel SAFE-DSP checks (same discipline as the scaffold path).
    # audio placement: check the whole .audio section. text placement: slice
    # the kernel function out of the .text disassembly (label to next label).
    if m["kernel_section"] == "audio":
        a = built.get_section_by_name(".audio")
        assert a["sh_addr"] == AUDIO_ADDR, ".audio not at 0x7800"
        assert a["sh_size"] <= AUDIO_MAX_BYTES, \
            f".audio {a['sh_size']} B exceeds stock max {AUDIO_MAX_BYTES}"
        kernel = dis_sections(built_p).get(".audio", [])
        ksize, kwhere = a["sh_size"], "at 0x7800"
    else:
        tstream = norm(dis_sections(built_p)[".text"])
        # function boundaries = real symbol labels ($C$... are local branch
        # targets inside a function and must not end the slice)
        starts = [i for i, l in enumerate(tstream)
                  if re.match(r"^[A-Za-z_]\S*:$", l)]
        k0 = tstream.index(f"Fx_SFX_{s}:")
        k1 = min((i for i in starts if i > k0), default=len(tstream))
        kernel = tstream[k0:k1]
        ksize, kwhere = len(kernel) * 4, "in .text (upper size bound)"
    body = "\n".join(kernel)
    (builddir / f"{m['filename']}.audio.dis").write_text(body + "\n")
    calls = [l for l in kernel if "CALL" in l]
    assert not calls, f"kernel makes calls: {calls}"
    if m["allow_stack"]:
        # stack + callee-saved use allowed (stock-precedented: B_CHORUS's
        # audio fn uses B15; the compiler pairs every save with a restore)
        safe_note = "SAFE-DSP relaxed: leaf, stack ALLOWED (allow_stack)"
    else:
        assert "B15" not in body, \
            "kernel uses the stack (B15); set allow_stack to permit"
        for reg in CALLEE_SAVED:
            assert not re.search(rf"\b{reg}\b", body), \
                f"kernel touches callee-saved {reg}"
        safe_note = "SAFE-DSP ok (leaf, no stack, no callee-saved regs)"
    report.append(f"kernel: ~{ksize} B {kwhere}; {safe_note}")


# --------------------------------------------------------------------------
# container finalization
# --------------------------------------------------------------------------

def finalize_container(m: dict, builddir: Path, report: list) -> Path:
    import crcmod
    import zoomzt2

    src = builddir / f"{m['filename']}_rebuilt.ZD2"
    dst = builddir / f"{m['filename']}.ZD2"
    config = zoomzt2.ZD2.parse_file(str(src))

    config["id"] = int(m["id"], 16)
    # the header group byte: the manifest's "group" when it names one, else
    # the id's top byte
    config["group"] = (m["group"] if m.get("group") is not None
                       else int(m["id"], 16) >> 24)
    # name is CString + namepad filling to 11 bytes (decode_effect.py's
    # --force-name recipe)
    config["name"] = m["name"][:11]
    config["namepad"] = (b"\x00" * (10 - len(m["name"]))
                         if len(m["name"]) < 11 else None)
    config["version"] = m["version"]

    # PRME/PRMJ parameter JSON, regenerated wholesale in the stock format.
    # Grammar quirk: PRMJ carries bytes in 'data', PRME an ascii str in 'xml'.
    entries = b",\r\n".join(
        b'\t\t{  \r\n'
        b'\t\t   "name":"' + p["name"].encode("ascii") + b'",\r\n'
        b'\t\t   "explanation":"' + p["explanation"].encode("ascii") + b'",\r\n'
        b'\t\t   "blackback":false,\r\n'
        b'\t\t   "pedal":false\r\n'
        b'\t\t}' for p in m["params"])
    body = b'{  \r\n\t"Parameters":[  \r\n' + entries + b'\r\n\t]\r\n}'
    json.loads(body.decode("ascii"))          # must stay valid JSON
    for sect, field in (("PRME", "xml"), ("PRMJ", "data")):
        config[sect][field] = (body.decode("ascii") if field == "xml"
                               else body)
        config[sect]["length"] = len(body)

    # TXE1/TXJ1 effect description (ascii is valid Shift-JIS for TXJ1)
    desc = m["description"]
    assert desc.isascii(), "description must be ascii"
    config["TXE1"]["description"] = desc
    config["TXE1"]["peekdescription"] = desc
    config["TXE1"]["length"] = len(desc) + 1     # keep a trailing NUL
    config["TXJ1"]["data"] = desc.encode("ascii") + b"\0"
    config["TXJ1"]["length"] = len(desc) + 1

    # The template's container ICON is a blank placeholder; put the frame
    # make_icon wrote into the ZIC there (it runs first), matched by section
    # size, or leave it blank if no ZIC frame matches.
    if m["scaffold"] == "cleanroom":
        import convert_zic
        zicp = builddir / f"{m['filename']}.ZIC"
        assert zicp.exists(), "ICON swap requires the ZIC to be built first"
        zic = convert_zic.ZIC.parse(zicp.read_bytes())
        ilen = config["ICON"]["length"]
        frame = next((bytes(d.data) for ic, d in zip(zic.icons, zic.datas)
                      if ic.bytes == ilen), None)
        config["ICON"]["data"] = frame if frame is not None else bytes(ilen)
        report.append("container ICON: "
                      + (f"the ZIC's {ilen} B frame placed"
                         if frame is not None
                         else f"left blank, {ilen} B (no size match)"))

    # Optional INFO chunk leading-word override (manifest "info_word0").
    # The container default is word0 = 0; a routing effect may declare a
    # different class here (see the info_word0 notes in load_manifest).
    iw0 = m.get("info_word0")
    if iw0 is not None:
        d = bytearray(config["INFO"]["data"])
        struct.pack_into("<I", d, 0, int(iw0))
        config["INFO"]["data"] = bytes(d)
        report.append(f"container INFO word0 overridden to 0x{int(iw0):08x} "
                      f"(default 0)")

    # Optional honest DSP-load declaration (manifest "dspload"). The pedal
    # composes patches against the DECLARED value (budget 270 raw, Guitar
    # Lab displays raw/2.7 %); a build otherwise inherits the container
    # default.
    dl = m.get("dspload")
    if dl is not None:
        config["INFO"]["dspload"] = float(dl)
        report.append(f"container INFO dspload set to {float(dl):.2f} raw "
                      f"= {float(dl) / 2.7:.1f}% of the 270 budget "
                      f"(container default kept otherwise)")

    # Strip DWARF + static symbols from the shipped blob (manifest "strip",
    # default ON; loader-safe, hardware-proven). The .out and _rebuilt.ZD2
    # intermediates
    # keep their symbols for the verify stages; only the final container
    # ships stripped. strip_elf self-checks; verify_strip is the
    # independent controlled diff.
    if m["strip"]:
        import zd2_strip
        blob = bytes(config["DATA"]["data"])
        stripped, srep = zd2_strip.strip_elf(blob)
        zd2_strip.verify_strip(blob, stripped)
        config["DATA"]["data"] = stripped
        config["DATA"]["length"] = len(stripped)
        report.append(
            f"blob stripped (verified): {srep['old_size']} -> "
            f"{srep['new_size']} B "
            f"(-{100 * srep['stripped_bytes'] / srep['old_size']:.1f}%), "
            f"removed {', '.join(srep['stripped'])}")
    else:
        report.append('blob NOT stripped (manifest "strip": false): '
                      "the shipped file carries DWARF/symtab")

    built = zoomzt2.ZD2.build(config)
    # CRC recipe (poly/init/xorOut over data[12:-16]) re-expressed from
    # mungewell/zoom-zt2 decode_effect.py (MIT).
    crc32 = crcmod.Crc(0x104C11DB7, rev=True, initCrc=0x00000000,
                       xorOut=0xFFFFFFFF)
    crc32.update(built[12:-16])
    config["checksum"] = crc32.crcValue ^ 0xFFFFFFFF
    dst.write_bytes(zoomzt2.ZD2.build(config))
    # The shipped file must satisfy the stock-corpus envelope invariants
    # (header @4 = 120, valid checksum, MS Plus target bit, sections tiling
    # exactly to the trailer). The installer refuses uploads that fail this;
    # failing the build here catches a regression at the desk instead.
    import zd2_from_scratch
    # The file must also carry its model's target word, category name and
    # @122 bytes: a file for the MS-80IR+ that says 0x0090 fails the build
    # here, and so does an MS-60B+ file whose @122 tag the pack lost.
    warns = zd2_from_scratch.verify_envelope(dst.read_bytes(), m["model"],
                                             m.get("target"), m.get("group"))
    raw = dst.read_bytes()
    report.append(f"container: id 0x{m['id']}, name '{m['name']}', "
                  f"{len(m['params'])}-param PRME/PRMJ, TXE1/TXJ1 set, "
                  f"CRC 0x{config['checksum']:08x}, envelope invariants OK")
    for w in warns:
        print(f"   WARNING: {w}")
        report.append(f"WARNING: {w}")
    report.append(
        f"model: built for the {m['model']}, target "
        f"0x{int.from_bytes(raw[12:16], 'little'):04x}, category "
        f"'{raw[111:122].split(bytes(1), 1)[0].decode('ascii')}', "
        f"@122 {raw[122:125].hex()}")
    return dst


def make_icon(m: dict, builddir: Path, report: list) -> Path:
    """1-bit icon frames in a ZIC built from scratch (the standard two-frame
    DIY geometry, tools/zd2_from_scratch.py): the manifest's icon_frames
    PNGs when it lists them, else frames drawn here (border, display
    words, badge)."""
    from PIL import Image, ImageDraw
    import zd2_from_scratch

    zic = builddir / f"{m['filename']}.ZIC"
    zic.write_bytes(zd2_from_scratch.blank_zic())
    for old in builddir.glob("icon_*.png"):
        old.unlink()
    run([PY, ROOT / "zoom-zt2" / "convert_zic.py", "-p", "icon", zic.name],
        cwd=builddir)

    frames = sorted(builddir.glob("icon_*.png"))
    assert frames, "convert_zic produced no frames"
    own = m.get("icon_frame_paths")
    if own:
        # The author's frames (load_manifest checked count, format and
        # sizes): transparency flattened over white, then a hard threshold
        # at mid-grey, so the frame the pedal shows is exactly the PNG's
        # dark pixels. No border, name or badge is added.
        assert len(own) == len(frames), (len(own), len(frames))
        for p, src in zip(frames, own):
            size = Image.open(p).size
            with Image.open(src) as im:
                rgba = im.convert("RGBA")
            flat = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            flat.alpha_composite(rgba)
            img = flat.convert("L").point(lambda v: 255 if v >= 128 else 0)
            assert img.size == size, (src, img.size, size)
            img.convert("1").save(p)
        run([PY, ROOT / "zoom-zt2" / "convert_zic.py", "-r", "-p", "icon",
             zic.name], cwd=builddir)
        polarity = "light"
        if m["icon_invert"]:
            # The flag word follows the frame entries; the re-import above
            # writes it as zero, so it is set afterwards.
            raw = bytearray(zic.read_bytes())
            assert raw[16:18] == b"\0\0", raw[16:18].hex()
            raw[16] = 1
            zic.write_bytes(bytes(raw))
            polarity = "dark (icon_invert, flag @16 = 1)"
        zd2_from_scratch.verify_zic(zic.read_bytes())
        names = ", ".join(Path(s).name for s in own)
        report.append(f"icon: {len(frames)} frames from the manifest's "
                      f"icon_frames ({names}), thresholded to 1 bit, "
                      f"{polarity}, structure invariants OK")
        return zic
    for p in frames:
        w, h = Image.open(p).size
        img = Image.new("L", (w, h), 255)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, w - 1, h - 1], outline=0, width=2)
        # effect name, one word per line, centered
        words = m["display"].split()
        ys = h // 2 - 7 * len(words)
        for j, word in enumerate(words):
            tw = d.textlength(word)
            d.text(((w - tw) // 2, ys + 14 * j), word, fill=0)
        # badge, bottom-right (the DIY-effect convention)
        bw, bh = max(18, w // 4), 14
        d.rectangle([w - bw - 2, h - bh - 2, w - 2, h - 2],
                    fill=0)
        d.text((w - bw + 2, h - bh), m["badge"], fill=255)
        img.convert("1").save(p)
    run([PY, ROOT / "zoom-zt2" / "convert_zic.py", "-r", "-p", "icon",
         zic.name], cwd=builddir)
    # The pedal parses the icon too; assert its structure here so a
    # regression fails the build, not the install (the installer refuses
    # a malformed icon independently).
    zd2_from_scratch.verify_zic(zic.read_bytes())
    report.append(f"icon: {len(frames)} fresh frames (drawn here), "
                  f"'{m['display']}' + {m['badge']} badge, "
                  f"structure invariants OK")
    return zic


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def detect_edit_c_handlers(m: dict, obj_path: Path) -> None:
    """Inspect kernel_c.obj's .symtab to auto-detect defined Aw_P<k>_edit_c
    C edit handlers (from void SH_EDIT_<NAME>(...) or SH_BIND_EDIT). Also
    fails loudly on unexpanded SH_EDIT_* typo symbols or conflicts with
    handler_asm / curve / smooth."""
    from elftools.elf.elffile import ELFFile

    with open(obj_path, "rb") as f:
        elf = ELFFile(f)
        symtab = elf.get_section_by_name(".symtab")
        syms = [
            s for s in (symtab.iter_symbols() if symtab else ())
            if s.name and s["st_shndx"] != "SHN_UNDEF"
        ]
        defined = {s.name for s in syms if s["st_info"]["bind"] == "STB_GLOBAL"}
        local_defined = {s.name for s in syms if s["st_info"]["bind"] != "STB_GLOBAL"}

    bad_typos = sorted(s for s in (defined | local_defined)
                       if s.startswith("SH_EDIT_"))
    if bad_typos:
        valid = ", ".join(edit_macro_name(p["name"]) for p in m["params"])
        die(f"kernel defines unexpanded edit-handler symbol(s) {bad_typos} "
            f"(likely a typo); valid macros for this manifest: {valid}")

    problems = []
    for p in m["params"]:
        csym = f"Aw_P{p['index']}_edit_c"
        if csym not in defined:
            if csym in local_defined:
                problems.append(
                    f"param '{p['name']}': {edit_macro_name(p['name'])} "
                    "must have external linkage (remove 'static')")
            p["edit_c"] = False
            continue
        nm = p["name"]
        if p.get("handler_asm_path") is not None:
            problems.append(f"param '{nm}': {edit_macro_name(nm)} and handler_asm are mutually exclusive")
        if p.get("curve") is not None:
            problems.append(f"param '{nm}': {edit_macro_name(nm)} and curve are mutually exclusive")
        if p.get("smooth_hex") is not None:
            problems.append(f"param '{nm}': {edit_macro_name(nm)} and smooth are mutually exclusive")
        p["edit_c"] = True
        print(f"   auto-wired C edit handler: {edit_macro_name(nm)} ({csym})")
    if problems:
        die("; ".join(problems))


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build a ZD2 effect from a C kernel + manifest "
                    "(pedal-safe, local only)")
    ap.add_argument("manifest", type=Path, nargs="?")
    ap.add_argument("--selftest", action="store_true",
                    help="offline checks of the \"models\" expansion")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())
    if args.manifest is None:
        ap.error("give a manifest.json")

    mpath = args.manifest.resolve()
    raw = json.loads(mpath.read_text())
    try:
        expanded = expand_models(raw)
    except ValueError as e:
        die(f"models: {e}")
    # Every model's manifest is checked before anything is built.
    if expanded:
        builds = [(mpath.parent / "build" / x, load_manifest(mpath, md))
                  for x, md in expanded]
    else:
        builds = [(mpath.parent / "build", load_manifest(mpath, raw))]
    if (mpath.parent / "build").exists():
        shutil.rmtree(mpath.parent / "build")
    for builddir, m in builds:
        if expanded:
            print(f"\n######## {m['model']}: {m['filename']}.ZD2, "
                  f"id 0x{m['id']} ########")
        build_effect(m, mpath, builddir)
    if expanded:
        print("\n== all models built ==")
        for builddir, m in builds:
            print(f"   {m['model']:10s} 0x{m['id']}  "
                  f"{builddir.relative_to(mpath.parent).as_posix()}/"
                  f"{m['filename']}.ZD2")


def build_effect(m: dict, mpath: Path, builddir: Path) -> None:
    """Build one checked manifest `m` (from `mpath`) into `builddir`."""
    effect_dir = mpath.parent
    builddir.mkdir(parents=True)
    rel = builddir.relative_to(effect_dir).as_posix()

    name, fname = m["name"], m["filename"]
    print(f"== zd2_make_effect: {name} (0x{m['id']}, {fname}.ZD2) ==")
    print(f"   params: " + ", ".join(
        f"{p['name']}[{p['index']}]->coeff[{p['slot']}]"
        f" 0..{p['max']} def {p['default']}" for p in m["params"]))

    report = []
    cleanroom = m["scaffold"] == "cleanroom"
    if not cleanroom:
        # load_manifest already refuses any other scaffold; this is the
        # second lock on the same door.
        sys.exit('"scaffold" must be "cleanroom"')

    print("== 1. clean-room scaffold ==")
    import zd2_scaffold
    (builddir / "ZD2.cmd").write_text(zd2_scaffold.ZD2_CMD)

    print("== 2. generate sh_params.h + compile the kernel ==")
    (builddir / "sh_params.h").write_text(gen_params_header(m))
    kernel = (effect_dir / m["kernel"]).resolve()
    assert kernel.exists(), f"kernel not found: {kernel}"
    includes = [builddir, effect_dir, effect_dir.parent / "common",
                TI.parent / "include"]
    # opt_for_space=3 is the ZoomMultistompZDL-proven recipe; without it
    # -O2 unrolls e.g. PurestDrive to 3648 B (over the 1472 B .audio cap),
    # with it 672 B. Override per manifest if an effect needs the cycles.
    ofs = m.get("opt_for_space", 3)
    # opt_level defaults to 2. A large kernel can exceed the caller-saved register
    # file at -O2 (aggressive allocation + software pipelining keep many loop-
    # carried/invariant values live at once), spilling to callee-saved regs ->
    # __c6xabi_push_rts -> a stack frame, which is NOT SAFE-DSP. -O1 uses less
    # aggressive allocation and stays leaf/frame-free (Pressure5). Also accepts a
    # manifest "kernel_cflags" list for any other one-off cl6x flags.
    olvl = m.get("opt_level", 2)
    extra_cflags = m.get("kernel_cflags", [])
    assert isinstance(extra_cflags, list), "kernel_cflags must be a list of strings"
    run([TI / "cl6x", "--c99", f"--opt_level={olvl}", "--silicon_version=6740",
         "--abi=eabi", "--endian=little", "--object_format=elf",
         "--symdebug:none", "--mem_model:const=data",
         "--mem_model:data=far_aggregates"]
        + ([f"--opt_for_space={ofs}"] if ofs is not None else [])
        + list(extra_cflags)
        + [f"--include_path={d}" for d in includes if d.is_dir()]
        + ["-c", kernel, f"--output_file={builddir / 'kernel_c.obj'}"],
        cwd=builddir)
    detect_edit_c_handlers(m, builddir / "kernel_c.obj")

    print("== 3. generate the clean-room asm ==")
    (builddir / f"{fname}.asm").write_text(
        zd2_scaffold.gen_cleanroom_asm(
            m, gen_handlers(m), gen_table_entries(m), gen_coe_words(m)))
    entry, soname = f"Dll_{m['sym']}", f"ZDL_SFX_{m['sym']}.out"

    print("== 4. assemble + link + pack (from-scratch container) ==")
    # The container the blob gets packed into is synthesized from scratch:
    # the three undecoded header fields ship zeroed (hardware-proven; see
    # tools/zd2_from_scratch.py), so nothing from a stock effect file enters
    # the build.
    import zd2_from_scratch
    template = builddir / f"{fname}_template.ZD2"
    template.write_bytes(zd2_from_scratch.build_template(
        name=m["name"], eid=int(m["id"], 16),
        version=m.get("version", "1.00"), model=m["model"],
        target=m.get("target"), group=m.get("group")))
    # --no-strip here: the verify stages want symbol-rich intermediates;
    # the SHIPPED container is stripped once, in finalize_container
    # (manifest "strip", default true).
    script = ROOT / "tools" / "build_zd2_from_asm.sh"
    bash_args = [script, fname, entry, soname, template, builddir,
                 builddir / "kernel_c.obj", "--no-strip"]
    if os.name == "nt":
        # Git Bash needs forward-slash (C:/...) paths, not Windows backslashes.
        bash_args = [a.as_posix() if isinstance(a, Path) else a
                     for a in bash_args]
    # The TI root this builder found, so the script links with the same TI
    # tools the builder compiled with (the script itself only knows
    # ZOOM_TI_CGT and the macOS default, not the probe).
    bash_args.append("--ti-cgt=" + TI.parent.as_posix())
    run([_bash(), *bash_args])

    print("== 5. verify ==")
    verify_cleanroom(m, builddir, report)
    for line in report:
        print(f"   OK  {line}")

    # 5b. the per-effect LOAD LIMIT (tools/load_limit.py): a loaded image of
    # 80,512 B runs, 81,448 B FREEZES the pedal when a patch with it loads.
    # The limit is on the total of the loaded sections, not the file size.
    # Refused here at the desk instead of discovered as a freeze.
    print("== 5b. load limit ==")
    import load_limit
    try:
        ll_line, _ = load_limit.check_elf(builddir / f"{m['filename']}.out",
                                          where=f"{m['filename']}.out")
    except load_limit.LoadLimitError as e:
        die(str(e))
    print(f"   OK  {ll_line}")
    report.append(ll_line)

    print("== 6. icon ==")
    n = len(report)
    make_icon(m, builddir, report)

    print("== 7. finalize container (identity, PRME/PRMJ, TXE1, ICON) ==")
    dst = finalize_container(m, builddir, report)

    print("== 8. final validation ==")
    run([PY, ROOT / "zoom-zt2" / "decode_effect.py", "-s", "-V", dst])
    run([PY, ROOT / "tools" / "zd2_roundtrip.py", dst])
    for line in report[n:]:
        print(f"   OK  {line}")

    sharing = (
        "- CLEAN-ROOM build: the code blob contains NO "
        "Zoom-authored code, and the container, icon, text and params are "
        "yours (the container is synthesized from scratch; the three "
        "undecoded header fields ship zeroed, hardware-proven). "
        "MIT-shareable ONCE hardware-validated. "
        "See docs/ip-and-licensing.md.\n")
    dis_files = (f"- `{rel}/{fname}.text.dis`: full generated .text "
                 "(review: every function in it is generated)\n")
    (builddir / "REPORT.md").write_text(
        f"# Build report: {name} (0x{m['id']})\n\n"
        f"Built by tools/zd2_make_effect.py from {mpath.name}; "
        "scaffold: CLEAN-ROOM (tools/zd2_scaffold.py), container "
        "synthesized from scratch (tools/zd2_from_scratch.py).\n\n"
        + "\n".join(f"- {r}" for r in report)
        + "\n\n## Parameters\n\n"
        + "| # | name | range | default | coeff slot | handler |\n"
          "|---|---|---|---|---|---|\n"
        + "\n".join(
            f"| {p['index']} | {p['name']} | 0..{p['max']} | {p['default']} "
            f"| [{p['slot']}] | "
            + (f"smoothed (ctx[{p['smooth_svc']}] rate "
               f"0x{p['smooth_hex']:08x}) |"
               if p["smooth_hex"] else "direct |")
            for p in m["params"])
        + "\n\n## Files\n\n"
        f"- `{rel}/{fname}.ZD2` + `{rel}/{fname}.ZIC`: the upload pair\n"
        f"- `{rel}/{fname}.audio.dis`: C kernel disassembly (review)\n"
        + dis_files
        + "\n## Reminders\n\n"
        + sharing +
        "- Upload under the safety protocol only (SAFETY.md): "
        "safe_connect first, live patch only, never save, readback compare.\n"
        + (f"- dspload declared {float(m['dspload']):.2f} raw = "
           f"{float(m['dspload']) / 2.7:.1f}% on-device; the pedal "
           "TRUSTS this for patch-composition gating (270-raw budget).\n"
           if m.get("dspload") is not None else
           "- dspload in INFO is inherited from the container default, "
           "NOT estimated for this kernel; the pedal TRUSTS the "
           "declaration (270-raw budget), so pick an honest value "
           "(manifest `dspload` key, raw = on-device % x 2.7).\n"))

    print(f"\n== {name} ready: {builddir / (fname + '.ZD2')} ==")
    print(f"   report: {builddir / 'REPORT.md'}")
    print("   Install it with tools-pedal/pedal_diy.py, as SAFETY.md describes.")


if __name__ == "__main__":
    main()
