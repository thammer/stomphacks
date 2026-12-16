# RTOS Execution Model, Effect Lifecycle, and UI Isolation

**Applicability:** Zoom MS-70CDR+, firmware `1.20`
**Verification status:** `STATIC-ONLY` unless marked `VERIFIED-HW`
**Scope:** TI SYS/BIOS runtime stack, ZD2 effect lifecycle, and UI isolation

> **NOTE:** This document states architectural facts in our own words from
> public TI TMS320C6745 / SYS/BIOS documentation and static analysis of the
> MS-70CDR+ firmware `1.20` image and 149 stock `.ZD2` effects. It contains no
> Zoom code, disassembly, or extracted firmware symbols (see
> [ip-and-licensing.md](ip-and-licensing.md)). Internal firmware behavior and
> RAM layouts are specific to firmware `1.20`. They are not part of the
> portable ZD2 ABI.

> **WARNING:** A crashing effect in a saved patch permanently bricks the pedal.
> A broken file transfer followed by a power cycle also bricks the pedal. Read
> [../SAFETY.md](../SAFETY.md) before you test code on hardware.

---

## 1. TI Runtime Stack vs. Zoom Application Layer

The MS-70CDR+ runs all software on one TMS320C6745 DSP under TI SYS/BIOS.
The pedal has no separate UI microcontroller and no MMU. All firmware tasks
and ZD2 plugins share one flat 32-bit address space.

The runtime divides cleanly into two layers:

| Layer | Provider | Components |
|---|---|---|
| **Boot & RTOS Platform** | Texas Instruments (TI) | C6745 ROM AIS bootloader, TI C6000 EABI C runtime (`rts6740`, RLE24 `.cinit`), TI SYS/BIOS kernel (`Hwi`, `Swi`, `Task`, `Clock`, `Event`, `Semaphore`, `Mailbox`, `GateHwi`, `GateMutexPri`, `HeapMem`/`HeapBuf`), TI Dynamic Loader Engine (DLE) for C6000 ELFs, and low-level EDMA3/McASP/SPI/I2C/USB drivers. |
| **Pedal Application** | Zoom | 6-slot serial audio engine, `ctx` host service table, `.ZD2`/`.ZIC`/`FLST_SEQ.ZT2` parsers, flash filesystem, `160×128` SPI LCD renderer, tuner, rhythm service, USB-MIDI SysEx protocol, and stock effects. |

---

## 2. TI SYS/BIOS Preemption Tiers and Context Rules

TI SYS/BIOS schedules work in five preemption tiers, from highest to lowest:

| Tier | Stack Model | Firmware Roles | Permitted ZD2 Code |
|---|---|---|---|
| **1. Hwi** | Shared system stack | EDMA, audio, and USB hardware interrupts. | None. |
| **2. Swi** | Shared system stack | Audio processing, EDMA, and USB software interrupts. Preempts all Tasks. | Audio kernels (`Fx_*`). |
| **3. High-Pri Task** | Dedicated `2 KB` stack | 1 ms system tick task (`pri = 31`). | None. |
| **4. Control / UI Tasks** | Dedicated `2 KB`–`16 KB` stacks | Main application (`pri = 3`, `16 KB`), UI/LCD (`8 KB`), timer-callback dispatch (`2 KB`), audio setup (`12 KB`), asset loader (`16 KB`), flash storage (`8 KB`), USB-MIDI (`16 KB` / `2 KB`), tuner (`2 KB`), input polling (`2 KB`). | `_init`, `_onf`, `_edit`, `w9` (`GetString`), and `ctx+52..80` timer callbacks. |
| **5. Idle** | Dedicated `2 KB` stack | TI SYS/BIOS idle task (`pri = 0`). | None. |

> **NOTE:** Boot starts most tasks at `pri = -1` (inactive). The main
> application task activates them at runtime.

### 2.1 TI SYS/BIOS API Legality by Execution Context

TI SYS/BIOS enforces strict calling-context rules across `Hwi`, `Swi`, and
`Task` contexts:

| Operation | Hwi | Swi (`Fx_*`) | Task (`_init`, `_onf`, `_edit`, timers) |
|---|---|---|---|
| `Semaphore_post`, `Event_post`, `Swi_post` | Allowed | Allowed | Allowed |
| `Semaphore_pend` (timeout > 0), `Event_pend` | **Illegal** | **Illegal** | Allowed |
| `Task_sleep`, `GateMutexPri_enter` | **Illegal** | **Illegal** | Allowed |
| C-runtime heap / I/O library calls | **Illegal** | **Illegal** | Allowed |

> **CAUTION:** Do not call blocking SYS/BIOS APIs or C-runtime library APIs
> from `Fx_*`. `Fx_*` runs in the audio Swi (tier 2). Blocking calls from a Swi
> trigger a SYS/BIOS exception.

### 2.2 TI C6000 EABI and Cache Rules

- **Register convention:** Arguments pass in `A4`, `B4`, `A6`, `B6`, `A8`, and
  `B8`. Return values pass in `A4`. Callee-saved registers are `A10`–`A15` and
  `B10`–`B15`.
- **Data Page register (`B14`):** TI near-data code uses `B14` as its global
  base pointer. The firmware does not switch `B14` for dynamically loaded
  plugins. Compile ZD2 ELFs with `--mem_model:data=far_aggregates` (or `far`).
- **Memory & cache coherency:** The C6745 has on-chip L1P (`32 KB`), L1D
  (`32 KB`), and L2 (`256 KB`, split between SRAM and cache) plus external
  SDRAM over EMIFB. CPU writes to cached SDRAM stay in L1D/L2 until eviction or
  explicit writeback. EDMA and SPI peripherals read physical SDRAM directly
  (see [c6745-memory-hierarchy.md](c6745-memory-hierarchy.md)).

---

## 3. End-to-End Effect Lifecycle

```mermaid
flowchart TD
    A["1. Install (.ZD2 + .ZIC + FLST_SEQ.ZT2)"] --> B["2. Boot (FLST_SEQ.ZT2 catalog scan)"]
    B -->|"Not in saved patch"| C["Dormant on flash (no ELF code runs)"]
    B -->|"In saved boot patch"| D["3. Slot Load and ELF Relocation (TI DLE)"]
    C -->|"Browser scroll or patch insert"| D
    D --> E["Dll_Name (returns param table and image info)"]
    E --> F["4. Pre-Init Audio Window (Fx_* can run before _init)"]
    F --> G["5. Fx_*_init (memcpy _Coe, memset state, replay _edit)"]
    G --> H["6. Steady-State Runtime"]
    H -->|"Chain edit"| G
    H -->|"Tuner close"| H2["Firmware writes 0 to coeff[3]"]
    H2 --> H
    H -->|"Slot removed or browser scroll away"| I["7. Unload (no _deinit; slot RAM reused)"]
```

### 3.1 Stage 1: Install (`VERIFIED-HW`)

> **WARNING:** Do not power-cycle the pedal if a file transfer hangs. Leave the
> pedal powered and run `pedal_diy.py rescue` first.

1. The installer writes `<NAME>.ZD2` and `<NAME>.ZIC` to pedal flash over
   USB-MIDI SysEx.
2. The installer updates `FLST_SEQ.ZT2`.
3. The pedal validates the container header, CRC, and `.ZIC` structure.

### 3.2 Stage 2: Boot (`VERIFIED-HW`)

> **WARNING:** Never save an experimental effect in a patch. Keep Autosave set
> to OFF.

1. At power-on, the C6745 ROM bootloader loads the AIS firmware image.
2. The TI C runtime decompresses `.cinit` (RLE24) and initializes SDRAM/L2
   memory.
3. The main application task reads `FLST_SEQ.ZT2` and effect metadata.
4. The firmware loads `DATA` ELFs only for effects in the saved boot patch.
5. All other installed effects stay dormant on flash. Their code does not run
   at boot.

### 3.3 Stage 3: Slot Load and `Dll_<Name>` (`VERIFIED-HW` / `STATIC-ONLY`)

1. A patch load, chain insert, or browser scroll triggers slot load.
2. The TI Dynamic Loader Engine (DLE) relocates the `DATA` ELF. It accepts only
   `R_C6000_ABS32`, `R_C6000_ABS_L16`, and `R_C6000_ABS_H16` (`VERIFIED-HW`).
3. The loader calls `e_entry` (`Dll_<Name>`). `Dll_<Name>` writes the entry
   count, parameter table pointer, optional `MultiFswTbl` pointer, and
   `effectTypeImageInfo` pointer into the caller struct (`VERIFIED-HW`).
4. The UI loads `<NAME>.ZIC` into its icon buffer under a semaphore lock
   (`STATIC-ONLY`).

> **NOTE:** `Dll_<Name>` does not receive `ctx` or `instance`.

### 3.4 Stage 4: Pre-Init Audio Window (`VERIFIED-HW`)

> **CAUTION:** The audio Swi can call `Fx_*` before `Fx_*_init` runs.
> Uninitialized coefficients produce `NaN` or `Inf` and latch the audio engine
> silent until a power cycle.

1. Check `SH_STATE_GUARD_WORD` at the start of `Fx_*`.
2. Write silence to `ctx[1]` if the guard word does not match.
3. Clamp every output sample to a finite range.

### 3.5 Stage 5: Init and Chain-Edit Re-Init (`VERIFIED-HW` / `STATIC-ONLY`)

1. The host calls `Fx_*_init(instance, ctx)` on first load and on every chain
   edit (`VERIFIED-HW`).
2. `_init` copies ROM `_Coe` defaults to `instance[1]` via `ctx+172` and zeroes
   `instance[2]` via `ctx+176` (`VERIFIED-HW`).
3. `_init` writes the state guard word and calls every `_edit` handler
   (`init_edit_calls: true`) to restore knob values (`VERIFIED-HW`).
4. During bulk patch load, `ctx+156` (`get_host_flags`) returns a non-zero
   value (`STATIC-ONLY`).

> **NOTE:** `_init` runs even when the effect page is not on screen. It runs
> during browser live-preview and during edits to other slots.

### 3.6 Stage 6: Steady-State Runtime (`VERIFIED-HW` / `STATIC-ONLY`)

- `Fx_*` runs at `2756.25 Hz` (16-sample stereo blocks) in the audio Swi
  (`VERIFIED-HW`).
- `_edit` and `_onf` run at Task level under the parameter-edit mutex. They
  fire even when the effect is bypassed (`VERIFIED-HW`).
- `w9` (`GetString`) runs on the UI/LCD task when the UI draws the page or a
  knob moves (`STATIC-ONLY`).
- `ctx+52..80` timer callbacks run on the timer-callback dispatch task
  (`STATIC-ONLY`).
- When the tuner closes, the firmware writes `0` to `coeff[3]`. Do not assign a
  knob to `coeff[0]`, `coeff[1]`, `coeff[3]`, or `coeff[4]` (`VERIFIED-HW`).

### 3.7 Stage 7: Unload and Slot Replace (`STATIC-ONLY`)

> **CAUTION:** The ZD2 ABI has no `_deinit` callback. Do not leave any task,
> hook, or callback pointing into the ELF after unload.

1. When a patch changes or a slot deletes, the host reuses the slot ELF memory.
2. The firmware calls no cleanup handler inside the effect.
3. Any orphaned code pointer into that slot crashes the DSP.

---

## 4. Timer Callback Dispatch (`ctx+52..80`, `STATIC-ONLY`)

The host provides 8 timer channels per slot at `ctx+52` through `ctx+80`
(words `13..20`). See
[host-services-examples.md](host-services-examples.md#5-bypass-trails--host-status-lifecycle-static-only)
for signatures.

1. `ctx+52` (`schedule_timer_a`), `ctx+56` (`schedule_timer_b`), and channels
   2–7 store `(callback_fn, delay_ms, param_obj)` in host tables sized for 9
   slots × 8 channels.
2. The timer-callback dispatch task (Task tier) waits on its tick semaphore.
3. The task acquires the parameter-edit mutex (`BIOS_WAIT_FOREVER`).
4. The task decrements active countdowns and calls expired callbacks.

> **CAUTION:** Follow these rules inside any `ctx+52..80` callback:
> - Keep stack usage small. The timer-callback task has only a `2 KB` (`0x800`)
>   stack.
> - Do not block, sleep, or re-acquire the parameter-edit mutex. The task
>   already holds that mutex while your callback runs.
> - Treat timer cancellation on unload as unverified.

> **NOTE:** The audio Swi preempts the timer-callback task. Short timer
> callbacks do not starve audio.

---

## 5. UI and LCD Isolation (`STATIC-ONLY`)

Static inspection of the firmware `1.20` `ctx` initializer confirms complete
separation between ZD2 plugins and the LCD:

- **Full `ctx` audit (`63` entries, `ctx[0..62]`):** Every entry is an audio
  bus pointer (`ctx[0..2]`), a ramp buffer or helper (`ctx[3..10]`), a
  DSP/math/filter/trails/BPM/parameter-read function, or a ROM lookup table.
  `ctx` contains no `set_param`, framebuffer pointer, icon buffer handle, or
  LCD draw function.
- **No pointer chain from `instance[0..3]`:**
  - `instance[0]` indexes an 84-byte (`0x54`) per-slot parameter table in L2
    SRAM via `ctx[40]` (`get_param`). It contains no UI pointers.
  - `instance[3]` points to the slot's 705.6 KB SDRAM delay descriptor. The two
    `2,560`-byte (`160×128` 1-bit) LCD buffers sit after slot 5's delay buffer
    only by linker placement. No pointer links `instance[3]` to them.
- **Display ownership:**
  - The firmware loads effect icons from static `.ZIC` files into a locked icon
    buffer. It does not render the in-blob `picEffectType` bitmap
    (`VERIFIED-HW` for `.ZIC` display; `STATIC-ONLY` for the icon buffer lock).
  - The UI/LCD task owns the `160×128` double buffers and flushes them over SPI
    using semaphore and mutex synchronization.
  - `w9` (`GetString`) receives only a scratch text buffer for knob labels.

---

## 6. Non-ABI Direct-Memory Hazards

> **WARNING:** Do not ship direct firmware-memory access in portable effects.
> Hardcoded firmware `1.20` addresses crash other firmware versions and other
> MS Plus models.

1. **Firmware-version pinning:** All internal RAM addresses and function
   addresses apply only to MS-70CDR+ firmware `1.20`. Any bench-only probe must
   verify a multi-pointer fingerprint (`ctx` base, `ctx[40]`, `ctx[43]`, and
   `ctx[44]`) and fail closed to a no-op on mismatch.
2. **`B14` Data Page exposure:** The firmware does not clear `B14` before it
   calls a ZD2 handler. `B14` points to the firmware global table, but every
   `*+B14[k]` offset is linker-assigned per build. Do not read or write through
   `B14` in portable effects.
3. **Execution-context violation:** Calling Task-only SYS/BIOS or SPI routines
   from the audio Swi triggers RTOS exceptions.
4. **Cache coherency:** DSP writes to SDRAM can stay in L1D/L2 cache and fail
   to reach EDMA/SPI transfers without explicit cache writeback.
5. **UI overwrite race:** The UI/LCD task owns the framebuffer and overwrites
   external pixel writes on the next redraw.

---

## 7. Open Verification Items

The following items are `STATIC-ONLY` and require hardware verification before
reliance:

- [ ] Runtime priorities assigned to each Task by the main application task.
- [ ] Whether slot unload or chain edit cancels pending `ctx+52..80` timers.
- [ ] Whether any screen on the MS-70CDR+ reads `picEffectType` inside
      `effectTypeImageInfo`.
- [ ] Whether `w9` (`GetString`) ever runs outside page open and knob edits.
