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
| `ctx+28..32` | 7..8 | `float **ramp_dst`, `float *ramp_buf` (`64` B) | Audio (`Fx_*`) | `VERIFIED-HW` |
| `ctx+36..40` | 9..10 | `int32_t **lfo_ramp_dst`, `int32_t *lfo_ramp_buf` (`64` B) | Audio (`Fx_*`) | `STATIC-ONLY` |
| `ctx+136` | 34 | `int note_to_ms(int note_idx, int max_ms)` | `_edit` (BPM-synced param) | `VERIFIED-HW` |
| `ctx+160` | 40 | `int get_param(void *param_obj, int idx)` | `_init`, `_onf`, `_edit` | `VERIFIED-HW` |
| `ctx+172` | 43 | `void *memcpy(void *dst, const void *src, uint32_t n)` | `_init` | `VERIFIED-HW` |
| `ctx+176` | 44 | `void *memset(void *dst, int val, uint32_t n)` | `_init` | `VERIFIED-HW` |

### 1.1 Fail-Closed C Example (`smooth` and `note_to_ms`)

```c
#include <stdint.h>
#include "sh_params.h"

typedef void (*sh_smooth_fn)(float *dst, float target, float rate);

static void safe_host_smooth(void **ctx, float *dst, float target, float rate) {
    if (!ctx || !dst) return;
    if (!(target > -8.0f && target < 8.0f)) target = 0.0f;
    sh_smooth_fn fn = (sh_smooth_fn)ctx[4];   /* ctx+16 */
    if (fn) {
        fn(dst, target, rate);
    } else {
        *dst = target;                        /* fail-closed direct store */
    }
}

typedef int (*sh_note_to_ms_fn)(int note_idx, int max_ms);

static float safe_note_to_ms(void **ctx, int note_idx, int max_ms, float fallback_ms) {
    if (!ctx || max_ms <= 0) return fallback_ms;
    sh_note_to_ms_fn fn = (sh_note_to_ms_fn)ctx[34];   /* ctx+136 */
    if (!fn) return fallback_ms;
    int ms = fn(note_idx, max_ms);
    return (ms > 0 && ms <= max_ms) ? (float)ms : fallback_ms;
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

### 2.1 Fail-Closed C Example (dB Threshold and Tapered Frequency)

```c
#include <stdint.h>

typedef float (*sh_db_to_lin_fn)(float db);
typedef float (*sh_divf_fn)(float a, float b);
typedef float (*sh_powf_fn)(float base, float exp);
typedef float (*sh_int_to_float_fn)(int32_t x);

static float safe_db_to_lin(void **ctx, float db, float fallback) {
    if (!ctx || !ctx[36]) return fallback;               /* ctx+144 */
    if (db < -120.0f) db = -120.0f;
    if (db >  24.0f)  db =  24.0f;
    float lin = ((sh_db_to_lin_fn)ctx[36])(db);
    if (!(lin >= 0.0f && lin <= 16.0f)) return fallback;
    return lin;
}

static float safe_taper_freq(void **ctx, int click, float f_min, float f_span, float gamma) {
    if (!ctx || !ctx[48] || !ctx[55] || !ctx[60]) return f_min;
    if (click < 0)   click = 0;
    if (click > 100) click = 100;

    float fclick = ((sh_int_to_float_fn)ctx[60])(click);       /* ctx+240 */
    float norm   = ((sh_divf_fn)ctx[48])(fclick, 100.0f);      /* ctx+192 */
    if (!(norm >= 0.0f && norm <= 1.0f)) norm = 0.0f;

    float curved = ((sh_powf_fn)ctx[55])(norm, gamma);         /* ctx+220 */
    if (!(curved >= 0.0f && curved <= 1.0f)) curved = 0.0f;

    return f_min + f_span * curved;
}
```

---

## 3. Host Biquad Designers and Atomic Coefficient Copy (`STATIC-ONLY`)

Stock filter edit handlers use a two-step pipeline:

1. Compute 5 biquad floats into a stack buffer via `ctx+140` or `ctx+244`.
2. Commit the 20-byte block into `instance[1]` via `ctx+44` (`copy_coeffs`) so
   the audio Swi never reads a half-updated filter.

> **CAUTION:** Exact coefficient ordering (`b0..a2`), `a1`/`a2` sign
> convention, and `type` enum values are unverified on hardware. Validate them
> in a scratch patch before you wire them to a custom biquad loop.

| Offset | Word | Inferred Signature | Preconditions | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+44` | 11 | `void copy_coeffs(float *dst, const float *src, int nbytes)` | `dst` inside `instance[1]`; `nbytes` multiple of 4 | Copies `nbytes` (typically `20`) into `instance[1]` safely against audio preemption. |
| `ctx+140` | 35 | `void calc_biquad_a(float *out5, float freq_hz, float gain, int flags, float q, int type)` | `out5` holds 5 floats; `20 <= freq_hz <= 18000`; `q > 0` | Computes 5 biquad floats into `out5` (observed with `flags = 0`, `q = 0.9f`, `type = 4`). |
| `ctx+244` | 61 | `void calc_biquad_b(float *out5, float freq_hz, float gain, int flags, float q, int type)` | Same as `ctx+140` | Second biquad designer (observed in chorus tone handlers with `q = 0.78f`, `type = 0`). |

### 3.1 Fail-Closed C Example

```c
#include <stdint.h>

typedef void (*sh_copy_coeffs_fn)(float *dst, const float *src, int nbytes);
typedef void (*sh_calc_biquad_a_fn)(float *out5, float freq_hz, float gain,
                                    int flags, float q, int type);

static int all_finite_biquad(const float c[5]) {
    for (int i = 0; i < 5; i++) {
        if (!(c[i] > -64.0f && c[i] < 64.0f)) return 0;
    }
    return 1;
}

static void safe_update_biquad(void **ctx, float *coeff_dst, float freq_hz, float q, int type) {
    if (!ctx || !coeff_dst) return;
    sh_calc_biquad_a_fn design = (sh_calc_biquad_a_fn)ctx[35]; /* ctx+140 */
    sh_copy_coeffs_fn   commit = (sh_copy_coeffs_fn)ctx[11];   /* ctx+44  */
    if (!design || !commit) return;

    if (freq_hz < 20.0f)    freq_hz = 20.0f;
    if (freq_hz > 18000.0f) freq_hz = 18000.0f;
    if (q < 0.1f)           q = 0.1f;
    if (q > 10.0f)          q = 10.0f;

    float tmp[5] = { 1.0f, 0.0f, 0.0f, 0.0f, 0.0f };
    design(tmp, freq_hz, 0.0f, 0, q, type);
    if (all_finite_biquad(tmp)) {
        commit(coeff_dst, tmp, (int)sizeof(tmp));
    }
}
```

---

## 4. Additional BPM-Sync Helpers (`STATIC-ONLY`)

Two adjacent slots complement hardware-validated `ctx+136` (`note_to_ms`):

| Offset | Word | Inferred Signature | Preconditions | Role and Causal Chain |
|---|---:|---|---|---|
| `ctx+128` | 32 | `int32_t lfo_note_to_inc(uint8_t note_idx)` | Valid `note_idx` (`0..23`) | Converts a note subdivision to a Q31 LFO phase increment at the global BPM. |
| `ctx+132` | 33 | `int note_to_ms_alt(uint8_t note_idx, int max_ms)` | Valid `note_idx`; `max_ms > 0` | Alternate note-to-ms conversion; observed feeding `ctx+52` (`schedule_timer_a`). |

### 4.1 Fail-Closed C Example

```c
typedef int32_t (*sh_lfo_note_to_inc_fn)(uint8_t note_idx);

static int32_t safe_lfo_note_to_inc(void **ctx, int note_idx, int32_t fallback_inc) {
    if (!ctx || !ctx[32]) return fallback_inc;       /* ctx+128 */
    if (note_idx < 0 || note_idx > 23) return fallback_inc;
    int32_t inc = ((sh_lfo_note_to_inc_fn)ctx[32])((uint8_t)note_idx);
    return (inc > 0) ? inc : fallback_inc;
}
```

---

## 5. Bypass, Trails, and Host Status Lifecycle (`STATIC-ONLY`)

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

### 5.1 Fail-Closed C Example (Guarded Pre-Delay Tap Update)

```c
#include <stdint.h>

typedef uint32_t (*sh_get_host_flags_fn)(void);
typedef int      (*sh_is_slot_muted_fn)(void *param_obj);
typedef void     (*sh_ramp_fn)(float *dst, float target, float rate);

static void safe_update_predelay_tap(void **instance, void **ctx,
                                     float *mute_coeff, uint32_t *tap_slot,
                                     uint32_t new_tap) {
    if (!instance || !ctx || !mute_coeff || !tap_slot) return;

    sh_get_host_flags_fn get_flags = (sh_get_host_flags_fn)ctx[39]; /* ctx+156 */
    sh_is_slot_muted_fn  is_muted  = (sh_is_slot_muted_fn)ctx[22];  /* ctx+88  */
    sh_ramp_fn           ramp      = (sh_ramp_fn)ctx[3];            /* ctx+12  */

    int need_mute_ramp = 0;
    if (get_flags && is_muted && ramp) {
        if (get_flags() == 0u && is_muted(instance[0]) == 0) {
            need_mute_ramp = 1;
        }
    }

    if (need_mute_ramp) {
        ramp(mute_coeff, 0.0f, 705.6f);
    }
    *tap_slot = new_tap;
    if (need_mute_ramp) {
        ramp(mute_coeff, 1.0f, 705.6f);
    }
}
```

---

## 6. Secondary Audio Bus (`ctx+8`, `VERIFIED-HW`)

- **Offset:** `ctx+8` (word 2), type `float *` (`2 × 16`-sample stereo buffer,
  `64`-byte channel stride).
- **Role:** Host-zeroed-per-block **out / AUX bus**. Upstream writes persist to
  downstream effects in the same block and ride untouched past normal stock
  effects. `WfSplit`, `WfSwap`, and `WfMerge` use it as a parallel stereo path.

> **CAUTION:** Normal effects must never read or write `ctx[2]`. Never combine
> `WfSplit`/`WfSwap`/`WfMerge` with a stock `LINE SEL` in the same patch (see
> [chain-routing.md](chain-routing.md)).

---

## 7. RTOS Execution Model and UI Isolation

For TI SYS/BIOS preemption tiers, the end-to-end effect lifecycle, and
Task-level timer dispatch (`ctx+52..80`), see
[rtos-execution-model.md](rtos-execution-model.md).

---

## 8. Hardware Validation Procedure (`STATIC-ONLY` → `VERIFIED-HW`)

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
   `ctx[34]` (`note_to_ms`), `ctx[40]` (`get_param`), and `ctx[43..44]`
   (`memcpy`/`memset`) in clean-room DIY builds installed with
   `tools-pedal/pedal_diy.py`.
