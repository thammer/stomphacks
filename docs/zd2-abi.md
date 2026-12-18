# The ZD2 ABI

The application binary interface (ABI) is the contract between the code inside a
ZD2 effect file and the pedal firmware: how the firmware finds your code, what it
hands you, where the audio lives, and the rules that keep the pedal alive.

All of it was worked out by disassembling stock effects, restating the facts in
my own words, building small probe effects, and confirming the result on an
MS-70CDR+ running firmware 1.20. No stock code appears in this repo. The how
and why of that is in [docs/ip-and-licensing.md](ip-and-licensing.md). Facts
confirmed on hardware say so below; so do the ones that are not.

This doc covers what you need for a simple effect that processes the audio it is
handed: a gain, a filter, a waveshaper. The audio buses between effects and
the full host service table are not covered here. If
you just want to build the worked example and hear it run, start at
[../README.md](../README.md); this page is the reference underneath it.

## What the code blob is

The code section of a ZD2 file is a complete ELF (Executable and Linkable Format)
shared object for the TI C6000 DSP: the C674x core, little-endian, EABI. Some
facts about it, all confirmed across the 149 stock MS-70CDR+ effects:

* Relocations are exactly three types: R_C6000_ABS32, R_C6000_ABS_L16 and
  R_C6000_ABS_H16. Nothing else, anywhere. The loader accepts only these three;
  an ELF carrying any other relocation type will not load. A generated ELF must
  emit only these.
* Blobs are fully self-contained. Zero undefined symbols, and the firmware
  provides none. Any runtime-support routine your code needs must be linked into
  the blob.
* The loader is name-blind. It enters at e_entry and reaches everything else
  through pointers. Two stock effects export no entry symbol at all and run fine;
  an effect with every symbol renamed loads and runs. The symbol names are
  convention, not contract.
* Sizes run from 1.3 KB to 72 KB, median 6 KB. Big blobs are fine.

The compiler flags that match the factory build model:

```
--abi=eabi --array_alignment=8 --endian=little --long_precision_bits=32
--mem_model:code=near --mem_model:const=data
--mem_model:data=far_aggregates --object_format=elf --silicon_version=6740
```

`--mem_model:data=far` matters: the firmware does not set up the B14 data-page
register for plugins. The build pipeline handles all of this. You will only care
if you go looking.

## How the firmware finds your code

Your effect exports one entry stub, named `Dll_<Name>` by convention. The
firmware calls it once with a pointer to a struct, and the stub fills in three
fields: how many parameter-table entries there are, a pointer to the
parameter/function table, and a pointer to the image info. The parameter table
then points at everything else: the init function, the on/off (bypass) handler,
the audio function, and one edit handler per knob.

Handlers follow the naming `Fx_<GROUP>_<Name>`, plus `_init`, `_onf` and
`_<Param>_edit`. The whole stock corpus follows that convention, and the loader
does not care about any of it (see name-blindness above).

You write the audio function. The build pipeline generates the stub, the table
and the handlers from your manifest:

```
.venv/bin/python3 tools/zd2_make_effect.py effects/gain/manifest.json
```

The worked example is the gain effect (effects/gain/): one knob, under a
hundred lines, and the folder to copy to start your own. Pick your own effect
id per [docs/effect-ids.md](effect-ids.md); the build tools are described in
[tools/README.md](../tools/README.md).

## The audio call

Your kernel, the audio function, is called once per audio block, with the
instance pointer in register A4 and the context pointer in register B4.

| Property | Value |
|---|---|
| Sample rate | 44100 Hz, confirmed on hardware |
| Sample format | IEEE-754 float32 |
| Block | 16 frames per channel, 2 channels, 32 samples per call |
| Layout | Channel A at word offsets 0..15, channel B at 16..31 (a 64-byte stride) |
| Your bus | ctx[1], the effect bus. Read it, process it, write it back in place. |

The two-channel layout is where stereo lives. Channel A is the left samples and
channel B the right; a level knob applies the same gain to both, while a true
stereo effect keeps separate per-channel state.

WARNING: your kernel touches ctx[1] and nothing else. Other context slots
exist: some carry audio to and from other effects, some are live firmware
state, and writing to the wrong one will freeze the pedal hard, requiring a
power-cycle. The full bus model is not covered here. Do not go poking at other
slots.

## The instance

The instance pointer is the first argument to every handler. It is an array of
pointers:

| Slot | What it is |
|---|---|
| instance[0] | The host's parameter object (the thing get_param reads) |
| instance[1] | The live coefficient table (float32) |
| instance[2] | Your per-instance state, state_bytes of it, zeroed at init |
| instance[3] | A pointer to the descriptor of the instance[3] buffer (below) |

No stock blob declares how big the state area is. The observed safe floor is 192
bytes: one stock effect zeroes 644, so the real grant is probably larger, but
192 is what is proven. Keep all your mutable per-instance state in instance[2].

## The instance[3] buffer

Anything bigger than the state area, such as a delay line or a reverb's
buffers, goes in the instance[3] buffer (a large memory block, sometimes
called the delay memory, though reverbs and other effects use it too). Every
effect gets one, whether it uses it or not, and instance[3] points to a
three-word descriptor:

| Word | What it is |
|---|---|
| [0] | The start address of the block |
| [1] | The end address (start plus size) |
| [2] | The size in bytes |

The size is 705,600 bytes: 4 seconds of mono float32 at 44.1 kHz. A test
effect that only makes sound when the block is at least a given size passes
at 705,600 and fails at 705,616 on all five: the MS-50G+ (firmware 1.40),
the MS-60B+ (firmware 1.20), the MS-70CDR+ (firmware 1.20), the MS-80IR+
(firmware 1.10) and the MS-200D+ (firmware 1.20). On the MS-70CDR+ the
descriptor's size word itself reads 705,600. On the MS-70CDR+ and the
MS-50G+ it reads the same alone and as the sixth effect behind five stock
delays, all on, so the block does not shrink in a full chain.

Two instances of one effect in the same chain get separate blocks. On the
MS-50G+, two instances of a test delay, one of them writing while bypassed,
left each other's echoes untouched.

The memory is not cleared for you. The stock delay, chorus and reverb code
read for this never clears it, in init or anywhere else, and what one effect
leaves in the memory is still there when a later instance gets it.

### The rules

These are the rules that keep my delays and reverbs stable. Each one is there
because something went wrong on a pedal without it.

1. **Read the descriptor in the audio function, never in init.** None of the
   stock effects read for this touches it in init, so nothing shows that it
   is valid there.
2. **Check it before use, every block.** Not null, 4-byte aligned, end minus
   start equal to size, and the size at least what the effect needs. If any
   check fails, write silence and return, as for the init guard in
   [The hazard this creates](#the-hazard-this-creates).
3. **Stay between the start and end addresses.** The write position wraps back
   to the start when it reaches the end, and every read tap is clamped and
   wrapped so it never reads past either edge. That includes modulated and
   interpolated taps, and the second sample an interpolation reads. Nothing on
   the DSP stops a stray write: the memory past the block belongs to something
   else, and a write to the wrong place has frozen my pedal before.
4. **Clear it in slices, with the effect silent.** After init, write silence
   and clear at most 1024 words (4 KB) per audio block, and start processing
   only when the clear is done. The whole 705,600 bytes takes 173 blocks,
   about 63 ms at 16 samples per block; clear only the part the effect uses.
   Init runs every time the effect browser previews the effect, so this runs
   on every preview. Clearing more per block while also processing audio did
   not work: in a chain with heavy neighbours, the bursts of noise while
   scrolling through effects stayed. 1024 words per block, with nothing else
   done in that block, ended them, and the silence at the start has not been
   audible in my effects.
5. **Clamp every value written and read back.**
   `if (!(x > -8.0f && x < 8.0f)) x = 0.0f;`, the same clamp as on the output.
   Clamp the input before it goes into the memory, so a bad value from an
   effect earlier in the chain does not stay there, and clamp every value
   read back, so garbage or NaN in the memory never reaches filter state or
   the bus.
6. **Leave only sane floats behind.** Store one float per sample, never
   integers, and no counters that grow without bound or negative positions
   in the block. A small negative 32-bit integer reads as NaN when it is taken as a
   float, and other integer data fails the same way:
   * Two 16-bit samples packed in one word read as NaN or infinity whenever
     the upper sample is a small negative number (-1 to -128), and quiet
     playing writes a lot of those. Scaling or offsetting the 16-bit values
     does not help, since some words still read as huge floats.
   * A random-number seed can hold any bit pattern, NaN included.
   * `0xFFFFFFFF` as a "none" marker is a NaN. A value the effect never uses
     otherwise, such as 255 where real values stop at 126, works instead.

   The block holds 4 seconds of mono float samples, so one float per sample
   costs no delay time up to that length. An effect of mine with integer
   delay lines crashed the pedal's audio during effect browsing every time;
   the same effect with float delay lines did not.

### A sketch

Rules 2 and 4 in C. This exact code has not been built or run on a pedal; the
pattern comes from released reverbs of mine. `RING_WORDS` is the
number of 4-byte words the effect uses, and `st` is the effect's own state in
instance[2], so init's zeroing restarts the clear.

```c
const uint32_t *d = (const uint32_t *)instance[3];
if (d == 0 || ((uintptr_t)d & 3u) != 0 || (d[0] & 3u) != 0 ||
    d[1] - d[0] != d[2] || d[2] < RING_WORDS * 4u) {
    /* write silence to the bus, as for a failed init guard */
    return;
}
float *ring = (float *)d[0];
if (st->clear_pos < RING_WORDS) {
    uint32_t n = RING_WORDS - st->clear_pos;
    if (n > 1024u) n = 1024u;
    for (uint32_t k = 0; k < n; k++)
        ring[st->clear_pos + k] = 0.0f;
    st->clear_pos += n;
    /* write silence to the bus */
    return;
}
/* normal processing: wrapped writes, clamped and wrapped reads */
```

## Coefficients

The coefficient table (instance[1]) is where your knob values arrive as float32,
one per slot. Three slots are not yours:

* coeff[0] and coeff[1] are the firmware's bypass crossfade pair. The on/off
  handler ramps them (see Bypass below), and anything you park in coeff[1] gets
  wiped on every bypass toggle. Never repurpose them.
* coeff[4] is host-owned. Stock effects multiply their output by it, but the
  writer that sets it is unknown, so it is never assigned to a knob. Treat it as
  reserved.

Your knobs get the rest, and the pipeline assigns them. More coefficient slots
and host services exist than this page lists; the ones here are what a knob
effect needs.

### What a saved patch keeps

A saved patch keeps each effect in a fixed 24-byte entry, whatever its knob
count: one bit for on/off, the effect id, then the knob values. The knobs do
not all get the same room. The knob number is the knob's place in the
manifest's list, not its coefficient slot.

| Knob | 1 to 5 | 6 to 8 | 9 | 10 to 12 | 13 | 14 to 16 | 17 to 19 | 20 on |
|---|---|---|---|---|---|---|---|---|
| Bits kept | 12 | 8 | 12 | 8 | 12 | 8 | 1 | none |

* A knob with 8 bits keeps only the low byte of its value, with no clamp: 300
  is saved as 44. So a knob there needs a max of 255 or less, and the build
  checks it. A knob that needs a larger range goes at knob 1 to 5, 9 or 13.
* Knobs 17 to 19 keep only the lowest bit, and knob 20 loads as 1 whatever
  was saved. That is why the build stops at 16 knobs.
* While the patch is being edited, every knob holds its full range. The limits
  above are only about what a saved patch brings back.

Measured on the MS-70CDR+ with firmware 1.20, with effects of 10 to 17 and of
29 knobs. The other models are not measured.

### The stock VOL curve

Every stock VOL knob, 0 to 100, maps through the same curve, decoded and
confirmed end to end on hardware:

```
v <= 80:  gain = v / 80             (0 = mute, 80 = 1.0, unity)
v >= 81:  gain = 1 + (v - 80) / 40  (steeper: 90 = 1.25, 100 = 1.5)
```

Unity at the stock default of 80, and +3.5 dB at 100. Put `"curve": "stock_vol"`
on a parameter and the pipeline generates this, so your Level knob feels exactly
like a stock one. The coefficient your kernel then reads IS the amplitude:
multiply by it.

## Host services

The context (B4) carries function pointers to a handful of firmware services, at
fixed byte offsets. Your handlers reach them through the context; the audio
function itself usually calls none of them. The pipeline wires up the calls, so
this table is mostly here to explain how init and bypass work, and for when you
write a handler by hand.

| Offset | Service | What it does |
|---|---|---|
| ctx+12 (word 3) | ramp(dest, target, rate) | Register a host-driven fade ramp on one float. The on/off handler uses it at rate 705.6 for the bypass crossfade. Confirmed on hardware. |
| ctx+16 (word 4) | smooth(dest, target, rate) | Host-side float32 parameter smoothing, the stock VOL/Bal glide. Confirmed on hardware; see per-sample playback below. |
| ctx+20 (word 5) | ramp_i32(dest, target, rate) | Q31 fixed-point equivalent of `ramp` (e.g. rate `705`), used by stock LFO/modulation edit handlers. |
| ctx+24 (word 6) | smooth_i32(dest, target, rate) | Q31 fixed-point equivalent of `smooth` (e.g. rate `0x003deb7d`), used by LFO/modulation edit handlers. Confirmed on hardware (MS-70CDR+ 1.20). |
| ctx+28 (word 7) | float **ramp_dst | Per-sample float32 ramp target pointer (`*ctx[7]` points to the ramping `coeff[slot]`, or a harmless sink word when idle). Paired with `ctx[8]`; read by 138 of 149 stock effects. |
| ctx+32 (word 8) | float *ramp_buf | 16-word (`64 B`) per-sample float32 ramp values for the current block (reads zeros when no ramp is active; adjacent live firmware state begins at `+64`, never write past `+64`). |
| ctx+36 (word 9) | int32_t **lfo_ramp_dst | Per-sample Q31 fixed-point ramp target pointer (`*ctx[9]`), driven by `ctx[5]`/`ctx[6]`. Paired with `ctx[10]`; read by 39 of 149 stock effects. Confirmed on hardware (MS-70CDR+ 1.20). |
| ctx+40 (word 10) | int32_t *lfo_ramp_buf | 16-word (`64 B`) per-sample Q31 ramp values for the current block, streamed inside the 16-sample LFO loop of modulation effects (`AUTOPN_C`, `CHORUS_C`, `PHASER_C`, `STONEPHA`, `DUOTREM`, etc.). Confirmed on hardware (MS-70CDR+ 1.20). |
| ctx+136 (word 34) | note_to_ms(note_idx, max_ms) | Return the integer duration in ms for a note division at the pedal's global BPM, clamped to max_ms (e.g. note_idx = 6 is a 1/4 note). Confirmed on hardware (MS-70CDR+ 1.20). |
| ctx+160 (word 40) | get_param(obj, index) | Return the current UI value of parameter-table entry index. First argument is instance[0]. Confirmed on hardware. |
| ctx+172 (word 43) | memcpy(dst, src, nbytes) | init uses it to copy the effect's ROM coefficient defaults into the live table. Confirmed on hardware. |
| ctx+176 (word 44) | memset(dst, val, nbytes) | init uses it to zero the per-instance state area. Confirmed on hardware. |

How host smoothing stays click-free (and why DIY kernels usually skip it): the
host pre-computes 16 per-sample ramp values into `ctx[8][0..15]` (float32, for
`ctx[3]`/`ctx[4]`) and `ctx[10][0..15]` (Q31, for `ctx[5]`/`ctx[6]`), and points
`*ctx[7]` / `*ctx[9]` at the ramping `coeff[slot]` (or a dummy sink when idle).
Stock audio loops explicitly stream `**(float **)ctx[7] = ((float *)ctx[8])[i]`
(and `**(int32_t **)ctx[9] = ((int32_t *)ctx[10])[i]` in LFO loops) on every
sample `i = 0..15` before reading `coeff[...]`. Without that per-sample store,
`coeff[slot]` only updates at block rate (`2756 Hz`), which zipper-clicks on
fast knob twists. For DIY kernels, keeping `stock_vol` on the parameter and
smoothing with a one-pole filter inside the kernel is simpler, self-contained,
and does not depend on host ramp slots at all.

For C usage examples, preconditions, failure-mode guards, and causal chains for
both hardware-validated services (`ctx[3..10]`, `ctx[34]`, `ctx[40]`, `ctx[43..44]`)
and the statically mapped services below, see
[host-services-examples.md](host-services-examples.md).

### Statically mapped host services (NOT hardware-validated)

> **Verification status:** Static analysis of the MS-70CDR+ stock effect corpus
> only (firmware 1.20). **None of the entries below have been independently
> hardware-validated in a cleanroom DIY build.** Treat every entry as
> unverified: check for `NULL` before calling, validate/clamp all outputs, call
> only from the listed handler context (never from the 16-sample audio loop
> unless explicitly noted), and follow [../SAFETY.md](../SAFETY.md) (Autosave
> OFF, unsaved scratch patch only) when testing any of them on hardware.

| Offset | Service (inferred name & signature) | Calling context | Observed role & causal relationship | Verification |
|---|---|---|---|---|
| ctx+8 (word 2) | `float *out_bus` (AUX) | Audio fn (`Fx_*`) | Host-zeroed-per-block 2×16-sample stereo bus (64 B stride) that rides untouched past normal effects; used by `LINESEL` for thru-path accumulation and by `WfSplit`/`WfSwap`/`WfMerge` as the parallel AUX carrier. See [chain-routing.md](chain-routing.md). | Confirmed on hardware (`WfSplit`/`WfSwap`/`WfMerge`) |
| ctx+44 (word 11) | `copy_coeffs(float *dst, const float *src, int nbytes)` | Edit / init | Copies a computed coefficient block (typically 20 B = 5 biquad floats) from a stack scratch buffer into `instance[1]` immediately after `ctx+140` or `ctx+244`. Likely atomic/ISR-safe against torn biquad reads. | Static analysis (19 stock effects) |
| ctx+52 (word 13) | `schedule_timer_a(void (*cb)(...), int delay_ms, void *param_obj)` | `*_onf` / edit | Registers a one-shot delayed callback (channel 0 of 8 per-slot timer channels, `ctx+52..80`) firing after `delay_ms` with `instance[0]`. Dispatched on the timer-callback SYS/BIOS Task (2 KB stack, holding the parameter-edit mutex), **not** the audio Swi. | Static analysis (22 stock effects + FW 1.20) |
| ctx+56 (word 14) | `schedule_timer_b(void (*cb)(...), int delay_ms, void *param_obj)` | `*_onf` | Channel 1 of the 8-channel per-slot timer block (`ctx+52..80`) with the same `(cb, delay_ms, instance[0])` signature and Task-level timer dispatch, paired after `ctx+52` in multi-stage reverb bypass handlers. | Static analysis (7 stock effects + FW 1.20) |
| ctx+84 (word 21) | `clear_effect_buffers(void **instance, void **ctx)` | `*_onf` (OFF branch) | Called at the end of the OFF (no-trails) bypass branch of reverbs/delays after zeroing feedback coefficients and ramping wet gain to `0.0f`; clears/resets delay/tail state. | Static analysis (16 stock effects) |
| ctx+88 (word 22) | `int is_slot_muted(void *param_obj)` | Edit / init | Takes `instance[0]`; paired immediately after `ctx+156()` in reverb pre-delay handlers to decide whether to run a click-suppression mute ramp around tap-offset changes. | Static analysis (8 stock effects) |
| ctx+120 (word 30) | `float map_curve_f(float max, float min, int steps, int curve, int idx)` | Edit / init | Maps a discrete step `idx` across `steps` between `min` and `max` to float32; output is fed directly into `ctx[4]` (`smooth`) or stored in `instance[1]`. | Static analysis (16 stock effects) |
| ctx+124 (word 31) | `int32_t map_curve_i32(int32_t max, int32_t min, int steps, int curve, int idx)` | Edit / init | Q31 fixed-point counterpart of `ctx+120` for modulation/LFO rate and depth parameters. | Static analysis (7 stock effects) |
| ctx+128 (word 32) | `int32_t lfo_note_to_inc(uint8_t note_idx)` | Edit (`lfo_sync`) | Converts a tempo-sync note division index into a Q31 LFO phase increment at the global BPM. | Static analysis (2 stock effects) |
| ctx+132 (word 33) | `int note_to_ms_alt(uint8_t note_idx, int max_ms)` | Edit / helper | Alternate BPM-sync note-to-ms conversion with the same `(note_idx, max_ms)` signature as `ctx+136`; observed feeding `ctx+52` (`schedule_timer_a`) in delay tap-unmute logic. | Static analysis (`SLAPBACK`) |
| ctx+140 (word 35) | `calc_biquad_a(float *out5, float freq_hz, float gain, int flags, float q, int type)` | Edit / init | Designs 5 biquad coefficients into `out5` (on stack), immediately followed by `ctx+44` (`copy_coeffs`) to commit 20 B into `instance[1]`. | Static analysis (5 stock effects) |
| ctx+144 (word 36) | `float db_to_lin(float db)` | Edit / init | Converts decibels to linear amplitude (`10^(db/20)`), feeding `coeff[slot]` or `ctx[3]` (`ramp`). | Static analysis (`SLICER_C`, `Spring63`) |
| ctx+156 (word 39) | `uint32_t get_host_flags(void)` | Edit / init | Zero-argument host status bitmask. Non-zero suppresses click-mute ramps during init/patch load (paired with `ctx+88`); bit 2 (`& 4`) is tested in tremolo LFO-sync branching. | Static analysis (5 stock effects) |
| ctx+192 (word 48) | `float divf(float a, float b)` | Edit / init | Software IEEE-754 float32 division (`a / b`), avoiding linking a local division helper in edit handlers. | Static analysis (5 stock effects) |
| ctx+220 (word 55) | `float powf(float base, float exp)` | Edit / init | Software float32 power function (`base^exp`) for non-linear knob/frequency taper curves. | Static analysis (3 stock effects) |
| ctx+240 (word 60) | `float int_to_float(int32_t x)` | Edit / init | Signed `int32_t` → `float32` conversion, typically applied to raw `ctx+160` (`get_param`) clicks before `ctx+192` (`divf`) or `ctx+144` (`db_to_lin`). | Static analysis (6 stock effects) |
| ctx+244 (word 61) | `calc_biquad_b(float *out5, float freq_hz, float gain, int flags, float q, int type, ...)` | Edit / init | Second host filter-coefficient designer writing 5 floats to `out5`, followed immediately by `ctx+44` (`copy_coeffs`) to commit 20 B into `instance[1]`. | Static analysis (2 stock effects) |

> **Scope note (UI/LCD & full `ctx` audit — FW 1.20):** Static inspection of
> the MS-70CDR+ firmware `1.20` `ctx` initializer confirms all 63 populated
> entries (`ctx[0..62]`) are audio buses, ramp buffers/helpers, DSP/math/filter/
> trails/BPM services, or ROM lookup tables. **No `ctx` slot writes back to the
> UI, mutates parameters (`set_param`), or accesses the LCD framebuffer**, and
> neither `ctx` nor `instance[0..3]` carries any pointer chain to the UI/LCD
> subsystem.

## Bypass

The on/off handler reads the on/off parameter, then registers two ramps at rate
705.6: ON ramps coeff[0] to 1.0 and coeff[1] to 0.0, OFF does the reverse. That
is the whole bypass crossfade.

Your kernel mixes against it: `dry * (1 - fade) + wet * fade`, reading the fade
from coeff[0] (1.0 when the effect is active, 0.0 when bypassed). That makes
bypass exact and click-free, and it is why coeff[0] and coeff[1] are off-limits
for your own values.

Edit handlers fire while the effect is bypassed, confirmed on hardware, so they
must be safe to run in any on/off state. They read a parameter, write a
coefficient or register a ramp, and nothing else.

The audio function keeps being called while the effect is switched off. On the
MS-50G+ with firmware 1.40 and on the MS-70CDR+ with firmware 1.20 it ran the
whole time the effect was off (switched off over MIDI, not by the footswitch).
Other firmware is not measured, so a kernel should depend neither on running
nor on not running while it is off.

## Init, and why it runs more often than you think

init does three things: copy the default coefficients into the live table (the
ctx+172 memcpy), zero the state area (the ctx+176 memset), and then call every
edit handler once.

That third step matters more than it looks. init re-runs on EVERY chain edit
(any insert or delete anywhere in the patch), and the init-time edit calls are
how the user's knob values re-materialise afterwards. Skip them and your
parameters silently revert to their defaults every time the user edits the
chain. The manifest key `init_edit_calls` defaults to true; leave it that way.

### The hazard this creates

The firmware can run your audio function against an instance whose init has NOT
run yet. This is routine, not rare, and the reason is the effect browser: the
pedal live-previews every installed effect the user scrolls past, instantiating
it in the chain as they go. So an installed effect is running code even when no
patch uses it, a plain gain included.

A kernel that computes with a garbage coefficient table writes Inf or NaN onto
the effect bus, and the firmware's float state can latch silent until the pedal
is power-cycled.

So the kernel has to do two things, both attributed to real pedal crashes, not
theory:

* Verify init has run before it trusts the coefficient table, and if anything is
  not yet sane, write SILENCE rather than forwarding whatever the transitional
  bus happens to hold. The standard way is an init-written guard word in the
  state area that the kernel checks first: no guard word, no trust, fail closed
  to silence.
* Clamp every sample it writes to a sane range. NaN fails every comparison, so a
  range check like `if (!(x > -8.0f && x < 8.0f)) x = 0.0f;` scrubs NaN, Inf and
  torn-read garbage in one line.

The gain kernel (effects/gain/gain.c) shows both, with comments; copy its guard
prologue and its output clamp into anything you build. These are not style:
each one is there because its absence crashed a real pedal. Read
[../SAFETY.md](../SAFETY.md) before you put any DIY effect on hardware, and
install and audition it with the safe wrapper described in
[tools-pedal/README.md](../tools-pedal/README.md).

## Needs investigating

* Three fields that most stock effects write into the entry struct. Their meaning
  is unknown. They are proven NOT to size the instance[3] buffer, and they are not a
  function of the table sizes.
* The real size of the state grant above the proven 192-byte floor.
* Writable data sections (.fardata, .far) are accepted by the loader, but the
  per-instance semantics are unknown; two chain instances of one effect might
  share them. Until that is settled, keep mutable state in instance[2].
