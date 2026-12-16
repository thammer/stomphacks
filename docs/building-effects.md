# Building an effect

You write two files: a `manifest.json` (the effect's identity and its knobs)
and a C kernel (the audio math). One command turns them into an installable
effect:

```
.venv/bin/python3 tools/zd2_make_effect.py effects/gain/manifest.json
```

Output lands in `effects/gain/build/`: the upload pair (`XXGAIN.ZD2` +
`XXGAIN.ZIC`), review disassemblies, and a `REPORT.md` whose checks must ALL pass
before the effect goes near a pedal.

The pipeline generates everything around your kernel: the entry stub, init,
bypass handling, the parameter table, the edit handlers, the icon. All of it
from the documented ABI, which is in [zd2-abi.md](zd2-abi.md). The ZD2
container and the ZIC icon are synthesized from scratch too, so nothing from a
stock Zoom file enters the build. See
[ip-and-licensing.md](ip-and-licensing.md) for what that means.

Start by copying [../effects/gain/](../effects/gain/). It is a one-knob level
trim, the simplest complete effect, and it is hardware-proven. Rename its
identity fields, then replace the math.

## What you need

1. TI C6000 Code Generation Tools 8.5.0 (`cl6x`, `asm6x`, `lnk6x`), free from
   TI, and shipped with Code Composer Studio.
2. Python 3 and the deps:
   `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
3. A clone of https://github.com/mungewell/zoom-zt2 inside this repo, at
   `zoom-zt2/` in the root. It does the ZD2 file handling and the MIDI
   transfers.

No stock effect file is needed, and none ships here.

## The manifest

```json
{
  "name": "MyEffect",        // catalogue name, 10 chars or less
  "filename": "XXEFFECT",    // pedal flash filename, 8 chars of A-Z 0-9 _.
                             // The first 2 are a namespace prefix: XX for
                             // playground builds, or your registered author
                             // prefix (id-scheme.md). The build enforces it.
  "id": "07001040",          // a free playground id of your own (the gain
                             // example uses 07001000). See effect-ids.md
  "author": "your_nickname", // your row in ids/effect-authors.json. Leave
                             // this line out until you have one: a
                             // playground build with an XX filename does
                             // not need it.
  "model": "ms-70cdr+",      // the pedal model the file is for: ms-70cdr+
                             // (the default), ms-50g+, ms-60b+ or ms-80ir+. See
                             // "Building for a pedal model" below. An
                             // optional "target": "0x0200" line is
                             // explained there too.
  "version": "1.00",
  "display": "MY EFFECT",    // the text drawn on the icon. The name field is
                             // NOT what the pedal shows you.
  "badge": "MY",             // icon corner badge. To draw the icon yourself
                             // instead, see "A custom icon" below.
  "description": "...",      // container text, and the app display
  "kernel": "myeffect.c",
  "state_bytes": 16,         // per-instance state, zeroed at init. 0 to 188.
  "scaffold": "cleanroom",   // the default, and the only supported value here.
  "dspload": 8,              // the pedal TRUSTS this number. Declare honestly.
  "params": [
    { "name": "Level",       // 12 chars or less
      "max": 100,            // knob range 0..max, in integer clicks
      "default": 80,
      "curve": "stock_vol",  // optional: the decoded stock VOL curve. Unity at
                             // 80, +3.5 dB at 100. The kernel then reads
                             // coeff[slot] directly as an amplitude.
      "explanation": "Output level. 80 is unity gain." }
  ]
}
```

One to ten knobs, in UI order (the pedal pages 4 knobs across up to 3
pages). The build hands the knobs coefficient slots 5 to 14 in order; it keeps
slots 2 and 3 out of that order on purpose, because the pedal firmware writes
a zero into slot 3 every time the tuner closes (a knob living there would
silently lose its setting after any tuner use) and slot 2 is the stock
output-level convention. A manifest can still ask for one of those two with
an explicit `"slot"`, and the build prints a warning when it does. Pick the
id per [effect-ids.md](effect-ids.md), and the filename per
the prefix convention in [id-scheme.md](id-scheme.md): 2 prefix letters plus
up to 6 name characters, XX for playground builds, your registered author
prefix for effects you release. The build refuses a filename that does not
match its author and id, so a copied example fails loudly instead of
colliding silently with someone else's effect on the pedal.

The id itself has to be a DIY id. The build accepts a playground id (low16
`0x1000`-`0x13ff`, with an `XX` filename or your own prefix) and an id in an
author range (`0x2000` and up, with that author's prefix). It refuses the
reserved range `0x1400`-`0x1fff` and anything below the playground, where
the stock effects live (apart from the old page `07000f07`-`07000fff`,
which it still takes as playground ids). A manifest without an `author` line is a playground
build: its id must be a playground id and its filename must start with
`XX`.

### Building for a pedal model

The `model` line decides two things in the file's header: the target word
the pedal models read, and the category name for the effect's group. The
MS-70CDR+ and the MS-50G+ share both, so the default build serves those two
pedals in every group. No stock MS-70CDR+ effect uses DRIVE (`03`) or
PREAMP (`04`), but the pedal takes an effect in either group and shows a
new column for it in its effect browser. One file can serve
several pedals only when its group byte and group name mean the same on
each of them: before any upload the installer checks both against the
connected pedal, as well as the target bit, and refuses a file whose group
the pedal numbers differently (see "Installing on an untested model" in
[SAFETY.md](../SAFETY.md)). The MS-80IR+ needs its own file: `"model": "ms-80ir+"` writes that
pedal's target word (`0x0290`) and its category names. It has four
categories only, AMP (`04`), TOOL (`06`), DELAY (`08`) and AMBIENCE (`0f`),
so the file's group must be one of those; the build refuses any other
group for that model. The group is the id's top byte, or the manifest's
own `"group"` when it has one (see "One build file for several models").
A utility effect such as a gain goes under TOOL,
where the pedal keeps its own utility effects.
[effects/gain-ms80ir](../effects/gain-ms80ir/manifest.json) is the gain
example built that way: the same kernel, id `06001000`, file `XXGAIN80`.
What is behind the MS-80IR+ values: effects carrying target `0x0290` and that
pedal's category names have run on an MS-80IR+ (firmware 1.10), but those
files had the two values set by hand after the build. A file from this
`model` line, the `XXGAIN80` example, has been installed on an MS-80IR+
(firmware 1.10) with `pedal_diy.py`, read back byte-identical, used in the
current patch and heard working, and uninstalled.

`0x0290` also has bit `0x0080` set, the bit every stock effect of the other
three models has, so the target alone does not keep such a file off them;
the group check does: none of the other three has a TOOL (`06`) category
(it is MODULATION there), an AMP, or an AMBIENCE, so the installer refuses
`XXGAIN80` on them. To make the target itself say so, add
`"target": "0x0200"` next to the `model` line: the build writes that target
word instead, and the installer refuses the file on any other model. A
`target` line must keep the model's own bit (`0x0200` for the MS-80IR+,
`0x0080` for the others), or the build refuses the manifest. No file with
target `0x0200` from this builder has been installed on a pedal yet.

The MS-60B+ gets its own file too: `"model": "ms-60b+"` writes target
`0x00a0` and that pedal's category names. Its numbering matches the guitar
pedals up to MODULATION (`06`) and differs after it: DYNAMICS (`01`), FILTER
(`02`), DRIVE (`03`), PREAMP (`04`), BASS AMP (`05`), MODULATION (`06`),
PITCH SHIFT (`07`), SYNTH (`08`), SFX (`09`), DELAY (`0a`), REVERB (`0b`).
An effect filed under SFX on a guitar pedal (`07`) is therefore `09` here.
For this model the build also fills the three header bytes at offset 122,
which every other build leaves zero, with the value the stock files carry for
the effect's kind: `3d258e` DYNAMICS, `6b1687` FILTER, `ae0158` DRIVE,
`f80040` BASS AMP, `ff8c00` MODULATION, `ffe500` SYNTH and SFX, `b2db11`
DELAY, `1b9850` REVERB. PREAMP and PITCH SHIFT stay zero: the stock files in
each of those two categories carry two different values. [effects/gain-ms60b](../effects/gain-ms60b/manifest.json) is the
gain example built that way: id `09001000`, file `XXGAIN60`.
The value is there to match Zoom's own files, not because a pedal was seen to
need it: on each of the four MS Plus models, a gain build with these three
bytes zeroed and the same build with the stock value behaved the same (the
same install, browser group, screen text and Level figures; the icon was not
compared on the MS-70CDR+ and the MS-80IR+).
What is behind the MS-60B+ values: they are the values in Zoom's own MS-60B+
effect files (84 of the 98 carry target `0x00a0`; the other 14, the bass
amps among them, carry `0x0080`). The `XXGAIN60` example has been installed
on an MS-60B+ (firmware 1.20) with `pedal_diy.py`, read back byte-identical,
used in the current patch with its Level measured (3.6 dB left and 3.5 dB
right between Level 80 and 100), and uninstalled. That is one file in the SFX group; the other ten
groups have not been run there. Every model not listed here is refused.

### One build file for several models

Instead of one manifest per model, a `models` list builds a file for each
model in one go:

```json
"id": "07001000",
"models": ["ms-70cdr+", "ms-60b+", "ms-80ir+"],
"per_model": {
  "ms-80ir+": {"group": "TOOL"}
}
```

The id is written for the first model in the list, so its top byte names a
group there (`07`, SFX, on the MS-70CDR+). For every other model the build
looks up the group with the same name in that model's table and puts its
number in the id's top byte, keeping the rest of the id: SFX is `09` on the
MS-60B+, so the file for that pedal gets id `09001000`. This follows the
recommendation in "One effect on several models" in
[effect-ids.md](effect-ids.md): a separate id on each model where the group
number differs, the same id where it does not. A model with no group of that
name, such as the MS-80IR+, which has no SFX, needs a `per_model` line that
names one of its own groups; without it the build refuses, and it never picks
a group by itself. `per_model` can also give a model its own `filename`,
`description` or `target`. `model` and a top-level `target` cannot be used
together with `models`.

To keep ONE id on every model, add `"one_id": true`:

```json
"id": "07001000",
"models": ["ms-70cdr+", "ms-60b+", "ms-80ir+"],
"one_id": true,
"per_model": {
  "ms-80ir+": {"group": "TOOL"}
}
```

The groups are found the same way, but each model's group number goes into
the file's header only (the group byte at `0x5F` and the group name), and
every file keeps the id `07001000`. On the MS-60B+ the file then has group
byte `09` and id top byte `07`. Installing such a file, and reading the
effect list of a pedal that holds one, needs the group fix in the zoom-zt2
clone (`tools-pedal/patches/zoom-zt2-group.patch`). A manifest for a single
model can do the same with `"group"`, the header group as a number, for
example `"model": "ms-60b+", "id": "07001000", "group": 9`. Such a file has
been installed and uninstalled on an MS-70CDR+ and an MS-50G+ only; on the
MS-60B+ and the MS-80IR+ it has not been tried.

Each model's files go to `build/<model>/`, for example
`build/ms-60b+/XXGAIN.ZD2`. The MS-70CDR+ file also serves the MS-50G+, as
above. [effects/gain-models](../effects/gain-models/manifest.json) builds the
three gain examples this way, with their own file names and descriptions, and
the files come out byte-identical to the ones the three single-model
manifests build.

About `dspload`: every effect declares a DSP load number, and the pedal trusts
it completely. It sums the DECLARED values of a patch and refuses to add an
effect that would exceed its budget, without ever measuring what your effect
really costs. So declare an honest number. A trivial gain or utility effect
declares 8, which is what stock effects of that size declare.

The less common keys:

| Key | What it does |
|---|---|
| values: ["A", "B"] | (on a param) Makes the knob a selector: the pedal renders these labels instead of an integer. 5 chars or less displays fully. The wfsplit/wfswap/wfmerge manifests show it in use. |
| coeff_type: "int32" | (on a param) Store `coeff[slot]` and ROM `_Coe[slot]` as a 32-bit integer (`"float32"` is the default). Without a custom C edit handler, the generated handler writes the raw knob click (`0..max`) directly — or routes it through `smooth_i32` / `ramp_i32` (`ctx[6]` / `ctx[5]`) when `"smooth"` is set. With a custom C edit handler (e.g. Q31 fixed-point + `sh_smooth_i32`), `_Coe[slot]` is initialized to `default` as an `int32` instead of `float32` bits. Mutually exclusive with `curve`. |
| bpm_sync: true | (on a param) Sets bit `0x20` on the parameter entry so the firmware re-invokes its edit handler whenever the pedal's global BPM changes (use with `sh_note_to_ms`). |
| time: {...} | (on a param) Millisecond LCD display (`{"min_ms", "max_ms", "notes"?}`): clicks `0..(max_ms - min_ms)` render as decimal ms (`0..9999`); when `"bpm_sync": true` is also set, clicks above render Zoom LCD note glyphs. Derives `max` automatically. |
| rate: {...} | (on a param) Hertz LCD display (`{"min_dhz", "max_dhz", "step_dhz"?, "notes"?}`): clicks render tenths of Hz (`0.0..99.9`); when `"bpm_sync": true` is also set, clicks above render Zoom LCD note glyphs. Derives `max` automatically. |
| kernel_section: "text" | Put the kernel in .text instead of the 1472-byte .audio section. For big kernels. Stock-precedented: the big stock reverbs run entirely from .text. Budget 24 KB, which keeps the code below the .audio section at 0x7800 (30,720 bytes) even with ten knobs, the most the build takes. |
| allow_stack: true | Let the kernel use the stack and callee-saved registers. Stock-precedented. Calls are still banned, and this needs opt_for_space: null, because any -ms level makes the compiler CALL a save helper. |
| opt_for_space: 3 | The default. Plain -O2 (null) unrolls hard, and a kernel can quintuple in size and blow the .audio budget. |
| init_edit_calls: true | The default. Keep it. Init calls every edit handler, which is how your knob values survive the init re-run the firmware does on EVERY chain edit. Without it, knobs silently revert to defaults whenever the user edits the chain. |
| strip: true | The default. The shipped blob loses its debug symbols, which are 40% of the file and which the loader never reads. |
| footswitch: {} | Opt into the firmware's momentary footswitch mode. See [Footswitch](#footswitch-momentary-unlatch-mode) below. |
| icon_frames: ["tile.png", "edit.png"] | Use your own icon instead of the drawn one. See [A custom icon](#a-custom-icon) below. |
| icon_invert: true | Your icon_frames are a dark design; the icon file gets the dark flag. See [A custom icon](#a-custom-icon). |

### A custom icon

By default the build draws the icon itself: a border, the `display` words
and the `badge` box. To use your own artwork, draw it as PNG or PBM files
and list them in the manifest:

```json
  "icon_frames": ["icon/tile.png", "icon/edit.png"],
```

The paths are relative to the manifest. The icon file has two frames and the
list names them in this order:

1. `72x97`: the tile the pedal shows when you browse effects.
2. `102x128`: the larger picture on the effect's edit screen.

Each file must be exactly its frame's size; the build refuses any other
size, a missing file, a file that is neither PNG nor PBM, and a list of any
other length. PBM is a text image format (`P1`: a short header, then one
`0` or `1` per pixel, `1` is black), so a frame can be read and edited in
a text editor and compared with `diff`.
The pedal shows 1-bit pixels, so the build converts your image: transparent
areas become white, then every pixel darker than mid-grey (below 128 of 255)
becomes black and the rest white. Black is ink, as in the build's own
`build/icon_0.png` and `build/icon_1.png`. Draw in pure black and white if
you want to see exactly what the pedal will show. With `icon_frames` the
build adds nothing to your frames: no border, no `display` text, no badge.
A DIY badge, if you want one, is part of your artwork. REPORT.md names the
files it used.

In the edit view the pedal draws its own knobs over the upper part of the
large frame. Zoom's icons are drawn as a stompbox with a row of four knobs
in that band, so the drawn knobs and the pedal's knobs coincide.

**Dark designs.** About a third of Zoom's icons are dark pedals: a black
body with white knobs and text. Their icon files carry a flag (the 16-bit
word at offset 16, set to 1); the stock MS-70CDR+ set has 49 such files out
of 150. If your frames are a dark design, add:

```json
  "icon_invert": true,
```

Your pixels are stored as you drew them; the flag only tells the pedal that
the icon is dark, and it then draws its knob overlay to match (seen on an
MS-70CDR+ with a DIY icon: the overlay knobs were drawn inverted). What
the pedal does with a dark icon that lacks the flag has not been tried.
`icon_invert` needs `icon_frames`: the default drawn icon is light.

[effects/gain-icon](../effects/gain-icon/manifest.json) is the gain example
with an icon of its own, file `XXGAINIC`, id `07001050`: a dark pedal with a
dot, four knobs, the word GAIN, level bars and a footswitch, so its manifest
sets both keys. Its two frames are PBM files drawn by
`tools/example_icon.py`, a short script in plain Python you can copy as a
starting point. The example builds; it has not yet been installed on a
pedal.

The builder never runs code a manifest names, so an icon renderer script
cannot be plugged in: a manifest with an `icon_renderer` key is refused. Run
your renderer yourself, as the example does, save its output as the two
image files, and list those.

## Footswitch: momentary (UNLATCH) mode

The footswitch is normally a latch: tap on, tap off. The firmware also has a
momentary mode, where the effect is ON only while the switch is held. Stock
effects like EXCITER expose it as a trailing ON/OFF parameter whose values
render LATCH / UnLATCH. The whole feature is firmware-owned: your kernel only
ever sees the bypass crossfade ramping in `coeff[SH_COEFF_BYPASS]` and cannot
tell a tap from a hold, so a kernel that handles bypass correctly gets
momentary for free.

Opting in takes a top-level `footswitch` block plus one trailing toggle
param (hardware-validated on an MS-70CDR+, 2026-07-25):

```json
"footswitch": {},
"params": [
  { "name": "Level", "max": 100, "default": 80,
    "explanation": "..." },
  { "name": "ON/OFF",           // the toggle: LAST param, after your knobs
    "values": ["LATCH", "UNLATCH"],
    "default": 0,               // LATCH: plain latching, the stock behaviour
    "footswitch_toggle": true,  // this param is the footswitch-mode toggle
    "trailing": true,           // shown after the knobs, not on a knob page
    "explanation": "LATCH: press toggles. UNLATCH: on only while held." }
]
```

The toggle must be the LAST param, `trailing: true` keeps it off the knob
pages (the pedal shows it in the param scroll, after your knobs), and the
`footswitch` block's defaults are the validated stock values; there is
nothing to configure in it.

The builder then emits four container pieces, found the hard way on
hardware: the toggle param with the stock footswitch flags, the firmware
config table wired into the caller struct, a special-function marker on the
bypass entry, and a table-end split so the pedal's param walk reaches the
toggle. Any one missing and the feature silently does not fire. REPORT.md
verifies all four, and a manifest without the keys builds byte-identical to
the pre-footswitch pipeline.

On the pedal: at LATCH the footswitch is completely normal, including the
hold-for-tuner shortcut. At UNLATCH the effect is ON only while pressed, the
tuner shortcut is suppressed (the manual documents that), and the pedal
draws its own UNLATCH banner across the icon. The defaults reproduce plain
latching, so shipping the toggle on an existing effect changes nothing
until the player selects UNLATCH.

What does NOT work, hardware-proven, so you do not spend a session on it:
folding footswitch mode into one of your normal UI selectors as a third
value. The firmware ignores the mode flags on a UI knob, and the combined
table shape mis-parses into a phantom parameter. The mode lives in a
separate trailing toggle, and it is strictly two states.

Momentary pairs naturally with an effect whose ON state selects something
rather than bypasses something: the validation build was a bus merger whose
footswitch picks between two effect groups, so UNLATCH gives
hold-one-group, release-for-the-other switching.

## Custom C edit handlers

When the user turns a knob — and when the effect loads — an edit handler
translates the knob's integer value (`0..max`) into `coeff[slot]`, which your
audio kernel reads from `instance[1]`. By default, integer parameter values are
scaled linearly to floats (`0.0..1.0`).

To use a non-linear curve or update multiple coefficient slots, define
`SH_EDIT_<NAME>` in your `.c` file — no manifest key is required:

```c
void SH_EDIT_TONE(int click, float *coeff, void **ctx, int slot) {
    (void)ctx;
    float x = (float)click * 0.01f;
    coeff[slot] = 0.055f + 0.72f * (x * x);
}
```

* Define `SH_EDIT_<NAME>` with external linkage (not `static`). It is mutually
  exclusive with `handler_asm`, `curve`, and `smooth` on the same parameter.
* Use `SH_BIND_EDIT(SH_EDIT_<NAME>, my_helper)` to bind multiple knobs to one
  shared `static` function (see [edit-handler-examples.md](edit-handler-examples.md)).
* `sh_params.h` provides `sh_ramp_f32`, `sh_smooth_f32`, `sh_ramp_i32`, and
  `sh_smooth_i32` wrappers around the host ramp/smoothing services (falling
  back to a direct write when `ctx` or the service pointer is `NULL`).
* Set `"coeff_type": "int32"` on a parameter in `manifest.json` if its slot
  holds an `int32_t` (for example, a raw selector index or Q31 value) so the
  built-in handler stores the raw integer (or routes it through
  `smooth_i32` / `ramp_i32` when `"smooth"` is set) and `_Coe[slot]` starts as
  an integer rather than `float32` bits.

See [edit-handler-examples.md](edit-handler-examples.md) for patterns (clean
blend, drive taper, LFO rate, host smoothing, BPM-synced delay) and
[zd2-abi.md](zd2-abi.md#edit-handler-execution-model) for the
`instance[0]`/`_Coe` lifecycle and preemption rules.

## Millisecond and Hertz display (`time` and `rate`)

By default, the pedal displays a knob's raw click count (`0..max`). For delay
times and LFO speeds, players expect real units — milliseconds or tenths of
Hertz — on the LCD instead of arbitrary integers:

* **`time`** (`{"min_ms", "max_ms"}` in `0..9999`): renders clicks
  `0..(max_ms - min_ms)` as decimal milliseconds (`"20"`..`"1000"`).
* **`rate`** (`{"min_dhz", "max_dhz", "step_dhz"?}` in `0..999` tenths of Hz,
  with `step_dhz >= 1` dividing `max_dhz - min_dhz`): renders clicks as
  `"0.0"`..`"99.9"` Hz.

Both keys derive `max` automatically (omit `max` on the parameter) and are
mutually exclusive with `values` and `curve` (and with `smooth` when
`"bpm_sync": true` is also set). On their own, they display only the numeric
range.

## BPM sync (`bpm_sync`)

Delays, tremolos, phasers, and other time-based effects often need to lock to
the pedal's global tempo (tap tempo or MIDI clock) — and let the player dial in
either a free time/rate or a musical note division (`1/16`, `1/8.`, `1/4`) on
one knob, just like stock Zoom effects:

* Set `"bpm_sync": true` on a parameter in `manifest.json` so the pedal
  re-invokes its C edit handler whenever global BPM changes (in addition to
  knob turns).
* Inside `SH_EDIT_<NAME>`, call `sh_note_to_ms(ctx, note_idx, max_ms)`
  (provided by `sh_params.h`) to convert a note division at the current tempo
  into milliseconds (`1..max_ms`, or `0` if unavailable). Note that while the
  LCD has a `1/32` glyph (used as slot 0 in `rate`'s defaults), `sh_note_to_ms`
  starts `note_idx = 0` at `1/16` — to get a `1/32` duration, query `1/16`
  (`note_idx = 0`) and divide by 2.
* When `"bpm_sync": true` is paired with `time` or `rate`, rhythmic note glyphs
  are appended above the numeric range — defaulting to `["1/16", "1/8T",
  "1/16.", "1/8", "1/4T", "1/8.", "1/4", "1/4."]` for `time` (matching
  `sh_note_to_ms` indices `0..7`) and `["1/32", "1/16", "1/8T", "1/16.", "1/8",
  "1/4T", "1/8.", "1/4", "1/4.", "1/2"]` for `rate`. Pass an optional `"notes"`
  list inside `time` or `rate` to override the defaults (`"notes"` is rejected
  unless `"bpm_sync": true` is set).

See [edit-handler-examples.md](edit-handler-examples.md#7-bpm-synced-delay-time-time-and-bpm_sync)
for a complete `SH_EDIT_TIME` example, and
[zd2-abi.md](zd2-abi.md#bpm-sync-note-indices-ctx136) for the `ctx+136`
note-index and LCD glyph table.

## The kernel

The generated `build/sh_params.h` defines the macros.

* Signature: `void SH_AUDIO_FN(void **instance, void **ctx)`, called once per
  audio block.
* The effect bus is `(float *)ctx[1]` (`SH_CTX_EFF`), processed IN PLACE: 16
  frames of channel A at [0..15], channel B at [16..31] (`SH_CH_B_OFFSET`).
  44.1 kHz, float32.
* Knob values live in `instance[1]` at `SH_PARAM_<NAME>`:
  * For default `"coeff_type": "float32"` knobs, read `const float *coef =
    (const float *)instance[1]` (`0..1` = `knob/max`, `0..1.5` amplitude for
    `"curve": "stock_vol"`, or whatever `float` a custom `SH_EDIT_<NAME>`
    handler writes; see [Custom C edit handlers](#custom-c-edit-handlers)).
  * For `"coeff_type": "int32"` knobs, read `const int32_t *icoef = (const
    int32_t *)instance[1]` (raw `0..max` clicks by default, or whatever
    `int32_t` / Q31 value a custom `SH_EDIT_<NAME>` handler writes).
* `coef[SH_COEFF_BYPASS]` is the firmware's bypass crossfade, ramping `0..1`.
  Mix `dry * (1 - fade) + wet * fade` and bypass is exact and click-free.
* Per-instance state lives at `instance[2]`, `state_bytes` of it, zeroed at
  init.

Your kernel touches the effect bus and nothing else. Other context slots exist,
and some of them are live firmware state that will freeze the pedal if you
write to them. The bus model is not covered here. Do not go poking.

### The guard prologue, and the output clamp

These are mandatory. Both exist because their absence crashed a real pedal.

The firmware can run your audio function against an instance whose init has not
run yet. This is routine, not rare: the pedal LIVE-PREVIEWS every effect the
user scrolls past in the browser. A kernel that computes with garbage
coefficients writes Inf or NaN onto the bus, and the pedal's audio then latches
silent until it is power-cycled.

So every kernel does this:

```c
    unsigned ok = 1;
#ifdef SH_STATE_GUARD
    if (((const uint32_t *)instance[2])[SH_STATE_GUARD_WORD]
            != SH_STATE_GUARD)
        ok = 0;                  /* init has not run yet */
#endif
    float fade = coef[SH_COEFF_BYPASS];
    if (!(fade >= 0.0f && fade <= 1.0f))
        ok = 0;                  /* garbage or NaN fade */
    /* ...the same range check for every coefficient you consume... */

    if (!ok) {                   /* write SILENCE. Never forward whatever the
                                  * transitional bus happens to hold. */
        for (i = 0; i < SH_FRAMES; i++) {
            eff[i]                  = 0.0f;
            eff[i + SH_CH_B_OFFSET] = 0.0f;
        }
        return;
    }
    ...
    /* and at EVERY bus write. NaN fails any comparison, so this scrubs NaN,
     * Inf and torn-read garbage from everything you write. */
    if (!(out > -8.0f && out < 8.0f)) out = 0.0f;
    eff[i] = out;
```

The +/-8 bound: nothing legitimate in the shipped effects exceeds about 3.5.
Widen it if your kernel's honest output can approach 8. The cost is a couple of
float compares per sample, which is nothing.

One trade-off worth knowing. A math bug that produces NaN now sounds like quiet
one-sample dropouts instead of latching the pedal. When you are debugging
suspected kernel math, take the clamp out temporarily to make the bug audible,
then put it back.

One more way to defeat the guard, learned from a real crash: checking the
coefficients once at the top of the block, but then reading `coef[...]` again
inside the sample loop (declaring the coefficient pointer `volatile` forces
exactly that, because the compiler then reloads it from memory on every use).
The firmware can update coefficient memory while your block is running, so
those fresh reads can see values the check at the top never saw, and the loop
computes with unchecked data. Read each coefficient into a local variable
once, check the locals, and use only the locals in the loop. That is what the
gain kernel does.

### SAFE-DSP rules

The verifier enforces a discipline on the kernel, and each rule has a concrete
reason:

* No calls, which is what "leaf function" means. A call needs code to land in,
  and the blob links no runtime library; the firmware resolves no symbols for
  you either. A call to anything outside the blob is a jump into nowhere.
* No divides and no stdlib math are the same rule in disguise. This DSP has no
  divide instruction and no math library, so `/` and `sinf` both compile into
  calls to runtime helpers that are not in the blob. Use reciprocal and inline
  approximations instead.
* No stack and no callee-saved registers go together. The calling convention
  says registers A10..A15 and B10..B15 belong to the caller, so a kernel that
  touches them must save them first, and saving needs a stack frame. A kernel
  that stays out of both cannot corrupt the firmware's register state and
  needs no prologue at all.
* No statics. A static variable would land in a writable data section the blob
  does not carry, and even if it loaded, one static would be shared by every
  running instance of your effect. Per-instance state lives in `instance[2]`
  (`state_bytes` in the manifest), allocated per instance and zeroed at init.

Watch register pressure. Per-sample smoothing inside an interleaved loop can
push the compiler into callee-saved registers, which forces a stack frame that
the verifier rejects. The fixes that worked: smooth the staged values, and
share derived products across the two channels.

Big kernels can escape the no-stack rule with `allow_stack` and
`kernel_section`. "No calls" is absolute.

### Smoothing

A knob write is a step. Every audible-path parameter needs smoothing or it
zipper-clicks on a fast twist. For a level-like knob: `"curve": "stock_vol"` in
the manifest, plus a one-pole in the kernel, tau about 11 ms:

```c
    s += 0.002f * (target - s);    /* per sample, at 44.1 kHz */
```

`effects/gain/gain.c` is the reference.

### Signal levels

A guitar into the pedal measures about 0.24 average and 0.70 peak of float full
scale. That was measured on one rig, judged by ear.

It matters because desktop algorithms usually assume a signal that reaches
+/-1.0. Ported straight over, anything with a level-dependent nonlinearity is
inaudibly subtle at pedal levels. Such a port needs drive staging around its
nonlinearity: multiply the input by D, divide the output by D.

## What REPORT.md proves

The build is not done until every check in `build/REPORT.md` passes:

* Structural: the generated tables, handlers and descriptor match the manifest
  and the documented ABI. The relocations are only the three types the loader
  supports.
* SAFE-DSP asserts on the kernel (leaf, no stack, no calls), unless the
  manifest relaxed them.
* Provenance: the blob is the generated scaffold plus your compiled kernel, and
  the container and icon are synthesized from scratch. No stock file enters
  the build anywhere.
* CRC, and a byte-exact container round-trip.
* The container envelope: the constant 120 at header offset 4, a valid
  checksum, the MS Plus target bit, sections that tile the file exactly to
  the trailer, the constant-zero header bytes, the group byte the build
  asked for (the id's top byte, or the manifest's own group), and a
  printable name and version. The icon's structure is checked the same way (the pedal parses it too). Every stock effect and
  icon satisfies these invariants, and the build fails if its output does
  not. The installer checks the same envelope independently before an
  upload; for the group it checks the group byte and name against the
  connected pedal's model, and, with the group fix in the zoom-zt2 clone,
  accepts a group that differs from the id's top byte.

A build with a failed check never goes near a pedal, and never gets
distributed. See [ip-and-licensing.md](ip-and-licensing.md).

## Installing it

That is hardware territory. [../SAFETY.md](../SAFETY.md) has the procedure:
install the icon with the effect, read it back and compare, uninstall first
when replacing, and never save a patch that contains it.

The short version of everything that has ever gone wrong: read SAFETY.md.

## Needs investigating

* The real size of the `instance[2]` state grant. 192 bytes is proven. Stock
  effects have been seen using more.
