# Host Services Specification and C Usage Examples (`ctx`)

**Applicability:** Zoom MS-70CDR+, firmware `1.20`
**Verification status:** Per-section (`VERIFIED-HW` or `STATIC-ONLY`)
**Scope:** `ctx` (`B4`) host service contracts, fail-closed C wrappers, and bench validation

> **NOTE:** This document complements [zd2-abi.md](zd2-abi.md) and
> [rtos-execution-model.md](rtos-execution-model.md). It contains only factual
> offsets, inferred signatures, and original cleanroom C code (see
> [ip-and-licensing.md](ip-and-licensing.md)).

> **WARNING:** A crashing effect in a saved patch permanently bricks the pedal.
> Keep Autosave set to OFF and test `STATIC-ONLY` services only in an unsaved
> scratch patch (see [../SAFETY.md](../SAFETY.md)).

---

## Verification Levels and Mandatory Call Rules

| Level | Meaning | Permitted Use |
|---|---|---|
| `VERIFIED-HW` | Confirmed on MS-70CDR+ hardware (`1.20`) in a cleanroom build. | Release cleanroom effects with standard guards. |
| `STATIC-ONLY` | Inferred from static analysis of the 149 stock `.ZD2` ELFs only. | Bench probing only (Autosave OFF, unsaved scratch patch, uninstall after test). |

> **CAUTION:** Follow all six rules before you call any `ctx[word]` function
> pointer from C:

1. Call host functions only from control handlers (`_init`, `_onf`, `_edit`).
   Do not call host functions from the 16-sample audio kernel (`Fx_*`).
2. Load `void *fn = ctx[word]` and verify `fn != NULL` before every call. Fail
   closed to a safe fallback if `fn` is `NULL`.
3. Clamp all input arguments to valid domains before the call (`b != 0.0f` for
   `divf`, `base >= 0.0f` for fractional `powf`, valid `note_idx`).
4. Scrub every returned `float` for `NaN` and `Inf` before you write it to
   `instance[1]` (`coeff[]`).
5. Stay inside documented buffer bounds. `ctx[8]` and `ctx[10]` are `64` B
   each; live firmware state starts at `+64`.
6. Follow [../SAFETY.md](../SAFETY.md) when you test any `STATIC-ONLY` slot on
   hardware.

---

## 1. Hardware-Validated Core Services (`VERIFIED-HW`)

| Offset | Word | Service | Calling Context | Verification |
|---|---:|---|---|---|
| `ctx+12` | 3 | `ramp(float *dst, float target, float rate)` | `_onf`, `_edit` | `VERIFIED-HW` |
| `ctx+16` | 4 | `smooth(float *dst, float target, float rate)` | `_edit` | `VERIFIED-HW` |
| `ctx+24` | 6 | `smooth_i32(int32_t *dst, int32_t target, int32_t rate)` | `_edit` | `VERIFIED-HW` |
| `ctx+28..32` | 7..8 | `float **ramp_dst`, `float *ramp_buf` (`64` B) | Audio (`Fx_*`) | `VERIFIED-HW` |
| `ctx+36..40` | 9..10 | `int32_t **lfo_ramp_dst`, `int32_t *lfo_ramp_buf` (`64` B) | Audio (`Fx_*`) | `VERIFIED-HW` |
| `ctx+136` | 34 | `int note_to_ms(int note_idx, int max_ms)` | `_edit` (BPM-synced param) | `VERIFIED-HW` |
| `ctx+160` | 40 | `int get_param(void *param_obj, int idx)` | `_init`, `_onf`, `_edit` | `VERIFIED-HW` |
| `ctx+172` | 43 | `void *memcpy(void *dst, const void *src, uint32_t n)` | `_init` | `VERIFIED-HW` |
| `ctx+176` | 44 | `void *memset(void *dst, int val, uint32_t n)` | `_init` | `VERIFIED-HW` |

### 1.1 Fail-Closed C Example (`smooth` and `note_to_ms`)

```c
#include <stdint.h>

typedef void (*host_smooth_fn)(float *dst, float target, float rate);
typedef int  (*host_note_ms_fn)(int note_idx, int max_ms);

static void write_smoothed_coeff(void **ctx, float *slot_ptr,
                                 float value, float rate) {
    if (!ctx || !slot_ptr) return;
    if (!(value > -8.0f && value < 8.0f)) value = 0.0f;

    host_smooth_fn smooth = (host_smooth_fn)ctx[4];  /* ctx+16 */
    if (smooth) {
        smooth(slot_ptr, value, rate);
    } else {
        *slot_ptr = value;
    }
}

static float lookup_note_ms(void **ctx, int note_idx,
                            int max_ms, float default_ms) {
    if (!ctx || max_ms <= 0) return default_ms;

    host_note_ms_fn note_to_ms = (host_note_ms_fn)ctx[34];  /* ctx+136 */
    if (!note_to_ms) return default_ms;

    int result = note_to_ms(note_idx, max_ms);
    if (result <= 0 || result > max_ms) return default_ms;
    return (float)result;
}
```

---

## 2. Host Math and Curve Helpers (`STATIC-ONLY`)

These edit-time helpers compute software float division, `powf`, dB conversion,
and curve mapping without linking local math routines.

> **CAUTION:** Clamp all inputs before you call these functions. Division by
> zero (`ctx+192`), negative bases with fractional exponents (`ctx+220`), or
> extreme positive dB values (`ctx+144`) produce `NaN` or `Inf`.

| Offset | Word | Inferred Signature | Preconditions | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+120` | 30 | `float map_curve_f(float max, float min, int steps, int curve, int idx)` | `steps >= 2`; `0 <= idx < steps` | Maps `idx` between `min` and `max`; result feeds `ctx[4]` (`smooth`) or `coeff[]`. Only `curve = 0` is observed. |
| `ctx+124` | 31 | `int32_t map_curve_i32(int32_t max, int32_t min, int steps, int curve, int idx)` | `steps >= 2`; `0 <= idx < steps` | Q31 fixed-point counterpart of `ctx+120` for LFO rate and depth slots. |
| `ctx+144` | 36 | `float db_to_lin(float db)` | Clamp `db` to `[-120.0f, +24.0f]` | Converts decibels to linear gain (`10^(db/20)`); feeds `coeff[]` or `ctx[3]` (`ramp`). |
| `ctx+192` | 48 | `float divf(float a, float b)` | Finite `a`, `b`; `b != 0.0f` | Software IEEE-754 float32 division (`a / b`). |
| `ctx+220` | 55 | `float powf(float base, float exp)` | `base >= 0.0f` for fractional `exp` | Software float32 power (`base^exp`) for knob taper curves. |
| `ctx+240` | 60 | `float int_to_float(int32_t x)` | Any `int32_t` | Converts signed `int32_t` clicks to `float32` before `ctx+192` or `ctx+144`. |

### 2.1 Fail-Closed C Example (dB Gain and Curved Frequency)

```c
#include <stdint.h>

typedef float (*host_db_lin_fn)(float db);
typedef float (*host_divf_fn)(float num, float den);
typedef float (*host_powf_fn)(float base, float exp);
typedef float (*host_i2f_fn)(int32_t value);

static float db_to_gain_guarded(void **ctx, float db, float default_gain) {
    if (!ctx) return default_gain;
    host_db_lin_fn convert = (host_db_lin_fn)ctx[36];  /* ctx+144 */
    if (!convert) return default_gain;

    if (db < -120.0f) db = -120.0f;
    if (db >   24.0f) db =   24.0f;

    float gain = convert(db);
    if (!(gain >= 0.0f && gain <= 16.0f)) return default_gain;
    return gain;
}

static float map_knob_frequency(void **ctx, int knob_step,
                                float low_hz, float range_hz, float curve_exp) {
    if (!ctx) return low_hz;
    host_i2f_fn  to_float = (host_i2f_fn)ctx[60];   /* ctx+240 */
    host_divf_fn divide   = (host_divf_fn)ctx[48];  /* ctx+192 */
    host_powf_fn power    = (host_powf_fn)ctx[55];  /* ctx+220 */
    if (!to_float || !divide || !power) return low_hz;

    if (knob_step < 0)   knob_step = 0;
    if (knob_step > 100) knob_step = 100;

    float unit = divide(to_float((int32_t)knob_step), 100.0f);
    if (!(unit >= 0.0f && unit <= 1.0f)) unit = 0.0f;

    float shaped = power(unit, curve_exp);
    if (!(shaped >= 0.0f && shaped <= 1.0f)) shaped = 0.0f;

    return low_hz + range_hz * shaped;
}
```

---

## 3. Atomic Coefficient Copy (`ctx+44`, `STATIC-ONLY`)

`ctx+44` (`copy_coeffs`) provides a general-purpose, preemption-safe block copy
into `instance[1]`. Any edit handler that updates several linked coefficients at
once can compute them in a local stack buffer and commit the block with
`ctx+44` so the audio Swi does not read a half-updated set.

| Offset | Word | Inferred Signature | Preconditions | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+44` | 11 | `void copy_coeffs(float *dst, const float *src, int nbytes)` | `dst` inside `instance[1]`; `nbytes` multiple of 4 | Commits a multi-word coefficient block (`nbytes`) into `instance[1]` safely against audio preemption. |

### 3.1 Fail-Closed C Example (Atomic Multi-Slot Coefficient Update)

```c
#include <stdint.h>

typedef void (*host_copy_fn)(float *dst, const float *src, int nbytes);

static int block_is_sane(const float *vals, int count) {
    for (int i = 0; i < count; i++) {
        if (!(vals[i] > -64.0f && vals[i] < 64.0f)) return 0;
    }
    return 1;
}

static void commit_coeff_block(void **ctx, float *target_slots,
                               const float *new_vals, int count) {
    if (!ctx || !target_slots || !new_vals || count <= 0 || count > 16) return;
    if (!block_is_sane(new_vals, count)) return;

    host_copy_fn copy = (host_copy_fn)ctx[11];  /* ctx+44 */
    if (copy) {
        copy(target_slots, new_vals, count * (int)sizeof(float));
    } else {
        for (int i = 0; i < count; i++) target_slots[i] = new_vals[i];
    }
}
```

---

## 4. Host Filter Coefficient Helpers (`ctx+140`, `ctx+244`, `STATIC-ONLY`)

Two host helpers compute 5-float biquad coefficient blocks into a local stack
buffer. In stock filter and chorus tone handlers, these calls are paired with
`ctx+44` (`copy_coeffs`) to commit the 20-byte block into `instance[1]`.

> **CAUTION:** Exact coefficient ordering (`b0..a2`), `a1`/`a2` sign
> convention, and `type` enum values are unverified on hardware. Validate them
> in a scratch patch before you use them.

| Offset | Word | Inferred Signature | Preconditions | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+140` | 35 | `void calc_biquad_a(float *out5, float freq_hz, float gain, int flags, float q, int type)` | `out5` holds 5 floats; `20 <= freq_hz <= 18000`; `q > 0` | Computes 5 biquad floats into `out5` (observed with `flags = 0`, `q = 0.9f`, `type = 4`), then committed with `ctx+44`. |
| `ctx+244` | 61 | `void calc_biquad_b(float *out5, float freq_hz, float gain, int flags, float q, int type)` | Same as `ctx+140` | Second biquad helper (observed in chorus tone handlers with `q = 0.78f`, `type = 0`), then committed with `ctx+44`. |

---

## 5. Additional BPM-Sync Helpers (`STATIC-ONLY`)

Two adjacent slots complement hardware-validated `ctx+136` (`note_to_ms`):

| Offset | Word | Inferred Signature | Preconditions | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+128` | 32 | `int32_t lfo_note_to_inc(uint8_t note_idx)` | Valid `note_idx` (`0..23`) | Converts a note subdivision to a Q31 LFO phase increment at the global BPM. |
| `ctx+132` | 33 | `int note_to_ms_alt(uint8_t note_idx, int max_ms)` | Valid `note_idx`; `max_ms > 0` | Alternate note-to-ms conversion; observed feeding `ctx+52` (`schedule_timer_a`). |

### 5.1 Fail-Closed C Example

```c
#include <stdint.h>

typedef int32_t (*host_lfo_inc_fn)(uint8_t note_idx);

static int32_t lookup_lfo_phase_inc(void **ctx, int note_idx, int32_t default_inc) {
    if (!ctx || note_idx < 0 || note_idx > 23) return default_inc;

    host_lfo_inc_fn note_to_inc = (host_lfo_inc_fn)ctx[32];  /* ctx+128 */
    if (!note_to_inc) return default_inc;

    int32_t step = note_to_inc((uint8_t)note_idx);
    return (step > 0) ? step : default_inc;
}
```

---

## 6. Bypass, Trails, and Host Status Lifecycle (`STATIC-ONLY`)

> **CAUTION:** Timer cancellation on effect unload is unverified. A dangling
> `ctx+52`/`ctx+56` callback pointer after unload crashes the DSP. Also keep
> timer callback stack usage small (`2 KB` task stack) and never block inside a
> callback (the dispatcher holds the parameter-edit mutex).

| Offset | Word | Inferred Signature | Context | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+52` | 13 | `void schedule_timer_a(void (*cb)(...), int delay_ms, void *param_obj)` | `_onf`, `_edit` | Schedules channel 0 of 8 per-slot one-shot timers (`param_obj = instance[0]`). Runs on the timer-callback Task. |
| `ctx+56` | 14 | `void schedule_timer_b(void (*cb)(...), int delay_ms, void *param_obj)` | `_onf` | Schedules channel 1 of 8 per-slot one-shot timers with the same signature and Task dispatch. |
| `ctx+84` | 21 | `void clear_effect_buffers(void **instance, void **ctx)` | `_onf` (OFF branch) | Clears delay/tail state after wet gain ramps to `0.0f` and feedback zeroes. Call only when wet audio is muted. |
| `ctx+88` | 22 | `int is_slot_muted(void *param_obj)` | `_edit`, `_init` | Takes `instance[0]`; paired with `ctx+156()` to skip redundant click-mute ramps during tap edits. |
| `ctx+156` | 39 | `uint32_t get_host_flags(void)` | `_edit`, `_init` | Zero-argument host status bitmask. Non-zero suppresses click-mute ramps during init; bit 2 (`& 4`) branches LFO sync. |

### 6.1 Fail-Closed C Example (Checking Host Flags and Slot Mute)

```c
#include <stdint.h>

typedef uint32_t (*host_flags_fn)(void);
typedef int      (*host_muted_fn)(void *param_obj);

static int should_mute_during_edit(void **instance, void **ctx) {
    if (!instance || !ctx) return 0;

    host_flags_fn read_flags = (host_flags_fn)ctx[39];  /* ctx+156 */
    host_muted_fn check_mute = (host_muted_fn)ctx[22];  /* ctx+88  */
    if (!read_flags || !check_mute) return 0;

    /* Skip click-suppression mute during bulk load or when already muted. */
    return (read_flags() == 0u) && (check_mute(instance[0]) == 0);
}
```

---

## 7. Secondary Audio Bus (`ctx+8`, `VERIFIED-HW`)

- **Offset:** `ctx+8` (word 2), type `float *` (`2 × 16`-sample stereo buffer,
  `64`-byte channel stride).
- **Role:** Host-zeroed-per-block **out / AUX bus**. Upstream writes persist to
  downstream effects in the same block and ride untouched past normal stock
  effects. `WfSplit`, `WfSwap`, and `WfMerge` use it as a parallel stereo path.

> **CAUTION:** Normal effects must never read or write `ctx[2]`. Never combine
> `WfSplit`/`WfSwap`/`WfMerge` with a stock `LINE SEL` in the same patch (see
> [chain-routing.md](chain-routing.md)).

---

## 8. RTOS Execution Model

For TI SYS/BIOS preemption tiers, the end-to-end effect lifecycle, and
Task-level timer dispatch (`ctx+52..80`), see
[rtos-execution-model.md](rtos-execution-model.md).

---

## 9. Hardware Validation Procedure (`STATIC-ONLY` → `VERIFIED-HW`)

> **WARNING:** Complete every step in [../SAFETY.md](../SAFETY.md) before you
> upload a probe effect.

1. Run `tools-pedal/safe_connect.py` and confirm **Autosave OFF** and
   stock-only saved patches.
2. Build a minimal probe effect that exercises **one** `ctx[word]` slot inside
   a parameter edit handler with `NULL` checks and output range clamps.
3. Audition the probe in an unsaved scratch patch across min, mid, and max
   inputs, bypass toggles, chain edits, and browser live-preview.
4. Uninstall the probe effect before you close the session.
5. Update the entry status to `VERIFIED-HW (MS-70CDR+ 1.20)` in both
   [zd2-abi.md](zd2-abi.md) and this file.

---

## Sources and Provenance

Every fact in this document comes from one of four sources:

1. **Public Texas Instruments documentation** (calling conventions and RTOS context):
   - [The C6000 Embedded Application Binary Interface (SPRAB89)](https://www.ti.com/lit/pdf/sprab89):
     C6000 EABI argument registers (`A4`, `B4`, `A6`, `B6`, `A8`, `B8`),
     return register (`A4`), and callee-saved register rules used to infer
     `ctx` function signatures.
   - [SYS/BIOS (TI-RTOS Kernel) User's Guide (SPRUEX3)](https://www.ti.com/lit/pdf/spruex3):
     calling-context separation between the audio `Swi` (`Fx_*`) and control
     `Task` handlers (`_init`, `_onf`, `_edit`, and timer callbacks).
2. **Static analysis of the 149 stock MS-70CDR+ `.ZD2` files (`STATIC-ONLY`):**
   We read back all 149 stock `.ZD2` effects from an MS-70CDR+ with firmware
   `1.20`. We inspected call sites to `ctx[0..62]` across the embedded C6000
   ELFs to infer argument counts, types, return values, and call ordering.
3. **Static analysis of the MS-70CDR+ firmware `1.20` updater image (`STATIC-ONLY`):**
   We extracted the C6745 AIS boot image from the official MS-70CDR+ firmware
   `1.20` updater and audited the `ctx` table initializer (`ctx[0..62]`) and
   the `ctx+52..80` timer-callback dispatch task.
4. **Hardware testing on MS-70CDR+ firmware `1.20` (`VERIFIED-HW`):**
   We verified `ctx[0..2]` (audio buses), `ctx[3..4]` (`ramp`/`smooth`),
   `ctx[6]` (`smooth_i32`), `ctx[7..10]` (per-sample float32 and Q31 ramp
   playback buffers), `ctx[34]` (`note_to_ms`), `ctx[40]` (`get_param`), and
   `ctx[43..44]` (`memcpy`/`memset`) in clean-room DIY builds installed with
   `tools-pedal/pedal_diy.py`.
