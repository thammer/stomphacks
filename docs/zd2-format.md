# The ZD2 container file format

ZD2 is the effect file format for Zoom's MS+ pedal generation (MS-50G+,
MS-60B+, MS-70CDR+, MS-80IR+, MS-200D+) and the G5-family. A `.ZD2` file is
a container: metadata + icon + descriptive text + an embedded ELF binary
holding the DSP code that actually runs on the pedal.

The authoritative parser is the Construct grammar `ZD2` in
[mungewell/zoom-zt2](https://github.com/mungewell/zoom-zt2)'s `zoomzt2.py`,
with `decode_effect.py` as the extract/rebuild tool. Everything below is
from those sources plus hex-level verification done independently;
anything not verified first-hand says so.

## Top-level layout

Magic `ZDLF` (yes, ZD2 files start with the bytes "ZDLF"), then a header,
then a sequence of tagged sections, each `4-byte TAG` + `uint32le length` +
payload.

Header fields, in order, with their offsets (checked on the stock
`BITCRUSH.ZD2` of the MS-70CDR+):

* `"ZDLF"` magic (4 bytes)
* `length` (uint32le)
* `checksum` (uint32le, CRC32, see below)
* `target` at `0x0C` (uint32le bitfield): selects which pedal models can load
  the effect. Named bits are in `zoomzt2.py`'s `targets` BitStruct (for
  example, `ms-50g+` = `0x0080`). All 149 stock MS-70CDR+ files set bit
  `0x0080` (`145` use `0x0090`; `4` use `0x0080`).
* 73-byte block at `0x10..0x58`: four flag-and-slot entries and a 1-byte
  trailing field (see below). Zeroing all 73 bytes loads and runs on MS-70CDR+
  firmware `1.20`.
* `version` at `0x59` (4 ascii chars, e.g. "1.00"), then two zero bytes
* `group` at `0x5F` (1 byte): the group the effect shows up under in the
  pedal's browser. This byte, just before the id, is the one the pedal
  uses for the browser column, not the id's top byte (see "How ids are
  structured" in [effect-ids.md](effect-ids.md))
* `id` at `0x60` to `0x63` (uint32le, so its top byte is at `0x63`), see
  [effect-ids.md](effect-ids.md). In every stock file the id's top byte
  equals the group byte at `0x5F`. That is a convention, not something the
  pedal checks. The build tool keeps the two equal unless the manifest asks
  otherwise ("One effect on several models" in
  [effect-ids.md](effect-ids.md))
* `name` at `0x64` (padded CString, 11 bytes)
* `groupname` at `0x6F` (padded CString, 11 bytes)
* 3 bytes at `0x7A` (offset 122), one value per kind of effect in the
  stock files (see "Building for a pedal model" in
  [building-effects.md](building-effects.md))

Sections, in order (confirmed by hex inspection of stock effects):

| Tag | Contents |
|---|---|
| `ICON` | BMP bitmap (the on-screen icon) |
| `TXJ1` | Japanese description text (Shift-JIS) |
| `TXE1` | English description text |
| `INFO` | 16-byte payload + a trailing float32le `dspload`, see below |
| `DATA` | The DSP code blob, a TI C6000 ELF file (optional; a few effects have none) |
| `INF2`, `CCOE`, `PRMJ`, `PRME` | Optional. `PRME`/`PRMJ` = English/Japanese parameter definitions; the payload is JSON text (`{"Parameters":[...]}`), although upstream tooling historically calls it "xml" |
| (trailer) | 16 bytes of random padding (not covered by CRC32), see below |

### The 73-byte block (`0x10..0x58`)

In the 149 stock MS-70CDR+ files, the 73 bytes between `target` and `version`
have this fixed layout:

| Offset | Size | Contents |
|---|---|---|
| `0x10..0x17` | 8 bytes | Four `uint16le` flags (`0` or `1`), one for each 16-byte slot below |
| `0x18..0x57` | 64 bytes | Four 16-byte slots: `0x80` followed by 15 zero bytes when its flag is `1`; all zeros when `0` |
| `0x58` | 1 byte | `1` on 139 effects, `2` on 10 graphic-EQ and dual effects (such as `DUADLY_C` and `GT_GEQ1U`) |

Across the 149 MS-70CDR+ files, slot 0 is set on `149/149`, slot 1 on `56/149`,
slot 2 on `105/149`, and slot 3 on `0/149`. Their purpose is unknown (they do
not map 1-to-1 to MS Plus pedal models or browser groups). The MS-70CDR+
(firmware `1.20`) loads and runs effects with all 73 bytes set to zero.

On the stock files of the other four MS Plus models (483 files), this layout
holds on all but five: `HIGH_EQ` and `LOW_EQ` on the MS-50G+, and `STGTGE1U`,
`STGTGE7` and `STPARAEQ` on the MS-80IR+.

### The 16-byte trailer

The final 16 bytes of a `.ZD2` file are outside the CRC32 range. They are
random padding, not a hash or signature.

In all `149/149` stock MS-70CDR+ files, the trailer matches a 16-byte-aligned
slice of unseeded MSVC `rand() & 0xFF` (for example, offsets `0`, `16`, `80`,
`192`, and `320`):

```
state = (state * 214013 + 2531011) & 0xFFFFFFFF   # starts at state = 1
byte  = (state >> 16) & 0xFF
```

The trailer holds on the stock files of the other four MS Plus models as well (483 files).

Cleanroom builds write 16 zero bytes here.

### The INFO section

Two facts here matter a lot for DIY effects:

* `dspload` (the trailing float) is enforced by the pedal, on trust.
  Confirmed on hardware 2026-07-08: adding an effect is refused with
  "Process Overflow" when the declared values of the patch would sum
  past the budget (270 in raw units on the MS-70CDR+); the real measured
  load is not consulted. The Guitar Lab app displays `raw/2.7` as the
  percentage; the pedal itself shows no DSP numbers. So declare honestly:
  a too-low declaration lets users build patches that genuinely overflow,
  a too-high one wastes their budget. To pick a value, compare against a
  stock effect of similar complexity and err on the high side.
* `word0` (the payload's first u32) is an effect-class marker: 0 for
  normal knob effects (the vast majority), 1 for graphic-EQ slider banks,
  and 2 for the stock line selector, unique to it corpus-wide. The value
  2 is not cosmetic: the audio engine's output-bus gate keys on it
  (confirmed on hardware). The routing effects in this release declare 0
  on purpose: they are gate-independent and never rely on the amp-side
  mix (docs/chain-routing.md). Leave word0 at 0 unless you know exactly
  why you need the gate.

## Checksum

CRC32, polynomial `0x104c11db7`, reflected, init `0x00000000`, xorOut
`0xFFFFFFFF`, computed over `data[12:-16]`: everything after the 12-byte
magic+length+checksum prefix, excluding the final 16 trailer bytes. The
stored value equals `crcValue ^ 0xffffffff` under that recipe. Copy the
working code from `tools/zd2_roundtrip.py` or zoom-zt2's `decode_effect.py`
rather than re-deriving it.

## Display name: it's in the icon, not the name field

Confirmed on hardware: the pedal's effect browser shows the icon, and
the human-readable effect name is rendered as pixels into the icon
bitmap. It is NOT the ZD2 `name` field. Changing the `name` field changes
the catalogue entry but not what's on screen. To name your effect visibly,
draw it into the ICON section and the `.ZIC` (the build pipeline does this
for you from the manifest's `display` string).

## Companion files

* `.ZIC`: the icon file uploaded alongside the effect; the pedal
  associates it with the ZD2 by filename. A ZIC holds multiple 1-bit
  frames (typically 72x97 and 102x128). Converter: zoom-zt2's
  `convert_zic.py` (PNG in both directions, needs Pillow).
* `.ZIR`: impulse-response file, only for IR-based effects
  (`convert_zir.py`).
* `FLST_SEQ.ZT2`: not a companion of one effect but the pedal's on-device
  effect list; installing an effect requires adding it there. The list is
  split into group sections, and an effect's entry belongs in the section
  of its group byte at `0x5F`. zoom-zt2's list code files an entry by the
  id's top byte instead, unless the clone has the group fix
  (`tools-pedal/patches/zoom-zt2-group.patch`). With the fix the installer
  here files a new entry by the `0x5F` byte; without it, it refuses a file
  whose two bytes differ.

## The DATA blob

`decode_effect.py -c OUT.code FILE.ZD2` writes exactly the DATA payload.
It is a little-endian 32-bit ELF for the TI C6000 DSP family
(`e_machine = 0x8C`). What's inside and how the firmware runs it is the
ABI doc's job: docs/zd2-abi.md.

## Round-trip fidelity

`tools/zd2_roundtrip.py` parses an effect with the zoomzt2 grammar,
rebuilds it, and byte-compares. Across the full MS-70CDR+ stock set (149
effects), 147 round-trip byte-exact and all 149 CRC-valid. The two
exceptions (`FLTERPPD.ZD2`, `TremRv.ZD2`) each contain a second `PRME`
section that the grammar models as one, so a rebuild silently drops the
duplicate. Rule: before repacking any effect, round-trip it first and only
proceed on a byte-exact result.

## Needs investigating

* What the four slots in the 73-byte block (`0x10..0x57`) and the byte at
  `0x58` mean, and whether the desktop Guitar Lab app checks them or the 3
  category bytes (`0x7A..0x7C`). The MS-70CDR+ loads and runs effects with
  both fields set to zero.
* The `target` bitfield: this release builds `0x0090` for the MS-50G+ and
  MS-70CDR+, `0x00a0` for the MS-60B+, `0x0290` for the MS-80IR+ and
  `0x0100` for the MS-200D+ (see
  "Building for a pedal model" in
  [building-effects.md](building-effects.md)); what each single bit means
  is not worked out.
