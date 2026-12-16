# Custom C Edit Handler Examples

This document shows common patterns for `SH_EDIT_<NAME>` handlers in cleanroom
ZD2 effects. Each example follows the ABI in
[zd2-abi.md](zd2-abi.md#edit-handler-execution-model).

## Contents

1. [Constant-dry mix (non-linear, two slots)](#1-constant-dry-mix-non-linear-two-slots)
2. [Exponential drive gain](#2-exponential-drive-gain)
3. [Log-like one-pole tone filter](#3-log-like-one-pole-tone-filter)
4. [One helper for two knobs (`SH_BIND_EDIT`)](#4-one-helper-for-two-knobs-sh_bind_edit)
5. [Integer LFO rate (`coeff_type: "int32"`)](#5-integer-lfo-rate-coeff_type-int32)
6. [Host smoothing (`sh_smooth_f32` and `sh_ramp_f32`)](#6-host-smoothing-sh_smooth_f32-and-sh_ramp_f32)
7. [BPM-synced delay time (`time` and `bpm_sync`)](#7-bpm-synced-delay-time-time-and-bpm_sync)

---

## 1. Constant-dry mix (non-linear, two slots)

A parallel drive or delay `Mix` knob (`0..100`) keeps dry gain at `1.0` from
`0` to `50` while wet gain increases from `0.0` to `1.0`. From `50` to `100`,
wet gain stays at `1.0` while dry gain decreases from `1.0` to `0.0`.

Calculate both gains in `SH_EDIT_MIX`. Store the wet gain in the parameter slot
and the dry gain in an unused coefficient slot:

```c
#include "sh_params.h"

#define COEFF_MIX_DRY 14  /* unused slot in coeff[0..15] */

void SH_EDIT_MIX(int click, float *coeff, void **ctx, int slot) {
    (void)ctx;
    float x = (float)click * 0.01f;
    float wet = 2.0f * x;
    float dry = 2.0f * (1.0f - x);
    coeff[slot]          = wet < 1.0f ? wet : 1.0f;  /* 0..50 -> 0..1, 50..100 -> 1 */
    coeff[COEFF_MIX_DRY] = dry < 1.0f ? dry : 1.0f;  /* 0..50 -> 1, 50..100 -> 1..0 */
}
```

In `SH_AUDIO_FN`, smooth both target gains per sample in `instance[2]`. This
prevents clicks when you turn the knob quickly. Two slots cannot share the
single `ctx[7..8]` float ramp channel in the host:

```c
float dry_t = coef[COEFF_MIX_DRY];
float wet_t = coef[SH_PARAM_MIX];
for (int i = 0; i < SH_BLOCK_FRAMES; i++) {
    st->dry += (dry_t - st->dry) * 0.004f;
    st->wet += (wet_t - st->wet) * 0.004f;
    float dry = buf[i];
    float wet = process_sample(st, dry);
    buf[i] = dry * st->dry + wet * st->wet;
}
```

---

## 2. Exponential drive gain

A linear gain knob puts most clean and low-drive settings in the lowest 10% of
knob travel. A fourth-power curve spreads `1.0` to `33.0` (`0 dB` to `+30 dB`)
across `0..100`:

```c
void SH_EDIT_DRIVE(int click, float *coeff, void **ctx, int slot) {
    (void)ctx;
    float x  = (float)click * 0.01f;
    float x2 = x * x;
    /* 1.0 at click 0, ~3.0 at 50, 33.0 at 100 */
    coeff[slot] = 1.0f + 32.0f * (x2 * x2);
}
```

---

## 3. Log-like one-pole tone filter

Human hearing responds to frequency on a logarithmic scale. Calculate the
one-pole filter coefficient `alpha` in `SH_EDIT_TONE` so `SH_AUDIO_FN` does not
run the curve calculation on each audio block:

```c
void SH_EDIT_TONE(int click, float *coeff, void **ctx, int slot) {
    (void)ctx;
    float x = (float)click * 0.01f;
    /* Sweep from dark (~400 Hz) to bright (~10 kHz) */
    coeff[slot] = 0.055f + 0.72f * (x * x);
}
```

In `SH_AUDIO_FN`, read `float alpha = coef[SH_PARAM_TONE];` and update the
filter with `st->lp += alpha * (in - st->lp);`.

---

## 4. One helper for two knobs (`SH_BIND_EDIT`)

When two knobs (for example, `Tone L` and `Tone R`) use the same calculation,
write one `static` helper that stores its result in `coeff[slot]`. Bind both
generated hooks to that helper with `SH_BIND_EDIT`:

```c
static void edit_tone(int click, float *coeff, void **ctx, int slot) {
    (void)ctx;
    float x = (float)click * 0.01f;
    coeff[slot] = 0.055f + 0.72f * (x * x);
}

SH_BIND_EDIT(SH_EDIT_TONE_L, edit_tone)
SH_BIND_EDIT(SH_EDIT_TONE_R, edit_tone)
```

---

## 5. Integer LFO rate (`coeff_type: "int32"`)

A 32-bit unsigned phase accumulator (`st->phase += inc`) wraps modulo 2^32 in
one `ADD` instruction with no branch. Set `"coeff_type": "int32"` in
`manifest.json` so `_Coe[slot]` starts as the integer `default` value instead
of `float32` bits:

```json
{ "name": "Rate", "max": 100, "default": 20, "coeff_type": "int32" }
```

Calculate the phase increment (`hz * 2^32 / 44100 ≈ hz * 97391.55`) in
`SH_EDIT_RATE`:

```c
void SH_EDIT_RATE(int click, float *coeff, void **ctx, int slot) {
    (void)ctx;
    float hz = 0.1f + (float)click * 0.1f;
    ((int32_t *)coeff)[slot] = (int32_t)(hz * 97391.54866f + 0.5f);
}
```

In `SH_AUDIO_FN`, smooth the integer increment in `instance[2]` and update the
phase:

```c
int32_t target = ((const int32_t *)instance[1])[SH_PARAM_RATE];
for (int i = 0; i < SH_BLOCK_FRAMES; i++) {
    st->inc   += (target - st->inc) >> 9;
    st->phase += (uint32_t)st->inc;
    int32_t s  = (int32_t)st->phase;
    float lfo  = (float)(s < 0 ? ~s : s) * (1.0f / 2147483648.0f);
    /* apply lfo ... */
}
```

---

## 6. Host smoothing (`sh_smooth_f32` and `sh_ramp_f32`)

For a single float slot, you can use the host smoother in the edit handler:

```c
void SH_EDIT_LEVEL(int click, float *coeff, void **ctx, int slot) {
    float x = (float)click * 0.01f;
    float gain = (click == 0) ? 0.0f : (x * x * 1.5f);
    /* 0.0009456f (0x3a77c5f5) is the stock VOL smooth rate */
    sh_smooth_f32(ctx, &coeff[slot], gain, 0.0009456f);
}
```

The host provides one float ramp channel (`ctx[7..8]`) and one `int32` ramp
channel (`ctx[9..10]`) per effect. Per-sample playback requires copying
`*ctx[7]` or `*ctx[9]` inside `SH_AUDIO_FN`; without that copy, the
coefficient updates once per 16-sample block. To smooth more than one slot or
knob at the same time, smooth each target in `instance[2]` as shown in
Example 1.

---

## 7. BPM-synced delay time (`time` and `bpm_sync`)

Declare a delay `Time` parameter with `time` and `"bpm_sync": true` in
`manifest.json`. The pedal renders clicks `0..980` as `20..1000` ms and clicks
above `980` as rhythmic note glyphs. The firmware calls `SH_EDIT_TIME` when the
knob moves and when global BPM changes:

```json
{
  "name": "Time",
  "default": 300,
  "bpm_sync": true,
  "time": { "min_ms": 20, "max_ms": 1000 }
}
```

```c
void SH_EDIT_TIME(int click, float *coeff, void **ctx, int slot) {
    const int min_ms = 20;
    const int max_ms = 1000;
    const int ms_max_click = max_ms - min_ms;
    int ms;

    if (click <= ms_max_click) {
        ms = min_ms + click;
    } else {
        int note_idx = click - ms_max_click - 1;
        ms = sh_note_to_ms(ctx, note_idx, max_ms);
        if (ms <= 0) ms = 500;  /* fallback if host BPM service is unavailable */
    }
    coeff[slot] = (float)ms * (SH_SAMPLE_RATE * 0.001f);  /* delay in samples */
}
```

In `SH_AUDIO_FN`, keep `delay_samples` in your per-instance state struct
(`instance[2]`). Because `init` zeros `instance[2]`, seed `st->delay_samples`
on the first block so the delay does not sweep up from `0`, then smooth per
sample so knob turns and BPM changes do not click:

```c
typedef struct {
    float delay_samples;
    /* ring-buffer write index and other delay state ... */
} delay_state_t;

/* Inside SH_AUDIO_FN(void **instance, void **ctx): */
const float   *coef = (const float *)instance[1];
delay_state_t *st   = (delay_state_t *)instance[2];
float target_samples = coef[SH_PARAM_TIME];

if (st->delay_samples <= 0.0f) {
    st->delay_samples = target_samples;  /* start at target after init */
}
for (int i = 0; i < SH_BLOCK_FRAMES; i++) {
    st->delay_samples += (target_samples - st->delay_samples) * 0.001f;
    /* clamp st->delay_samples to [1.0f, max_samples] before reading the buffer */
}
```
