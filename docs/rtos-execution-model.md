# RTOS Execution Model and Effect Lifecycle

**Applicability:** Zoom MS-70CDR+, firmware `1.20`
**Verification status:** `STATIC-ONLY` unless marked `VERIFIED-HW`
**Scope:** TI SYS/BIOS runtime stack, ZD2 effect lifecycle, and timer-callback dispatch

> **NOTE:** This document states architectural facts in our own words from
> public TI TMS320C6745 / SYS/BIOS documentation and static analysis of the
> MS-70CDR+ firmware `1.20` image and 149 stock `.ZD2` effects. It contains no
> Zoom code, disassembly, or extracted firmware symbols (see
> [ip-and-licensing.md](ip-and-licensing.md)). Internal firmware behavior and
> RAM layouts are specific to firmware `1.20`. They are not part of the
> portable ZD2 ABI.

> **WARNING:** A crashing effect in a saved patch permanently bricks the pedal.
> An interrupted file transfer followed by a power cycle also bricks the pedal.
> Read [../SAFETY.md](../SAFETY.md) before you test code on hardware.

---

## 1. TI Runtime Stack vs. Zoom Application Layer

The MS-70CDR+ runs all software on one TMS320C6745 DSP under TI SYS/BIOS.
The pedal has no separate UI microcontroller and no MMU. All firmware tasks
and ZD2 plugins share one flat 32-bit address space.

The runtime has two layers:

| Layer | Provider | Components |
|---|---|---|
| **Boot & RTOS Platform** | Texas Instruments (TI) | C6745 ROM AIS bootloader, TI C6000 EABI C runtime (`rts6740`, RLE24 `.cinit`), TI SYS/BIOS kernel (`Hwi`, `Swi`, `Task`, `Clock`, `Event`, `Semaphore`, `Mailbox`, `GateHwi`, `GateMutexPri`, `HeapMem`/`HeapBuf`), TI Dynamic Loader Engine (DLE) for C6000 ELFs, and low-level EDMA3/McASP/SPI/I2C/USB drivers. |
| **Pedal Application** | Zoom | 6-slot serial audio engine, `ctx` host service table, `.ZD2`/`.ZIC`/`FLST_SEQ.ZT2` parsers, flash filesystem, `160×128` SPI LCD renderer, tuner, rhythm service, USB-MIDI SysEx protocol, and stock effects. |

---

## 2. TI SYS/BIOS Preemption Tiers and Context Rules

TI SYS/BIOS schedules work in five preemption tiers, from highest to lowest
([SPRUEX3](https://www.ti.com/lit/pdf/spruex3)). The task stack sizes and
initial priorities below come from static analysis of MS-70CDR+ firmware `1.20`:

| Tier | Stack Model | Firmware Roles | Permitted ZD2 Code |
|---|---|---|---|
| **1. Hwi** | Shared system stack | EDMA, audio, and USB hardware interrupts. | None. |
| **2. Swi** | Shared system stack | Audio processing, EDMA, and USB software interrupts. Preempts all Tasks. | Audio kernels (`Fx_*`). |
| **3. High-Pri Task** | Dedicated `2 KB` stack | 1 ms system tick task (`pri = 31`). | None. |
| **4. Control / UI Tasks** | Dedicated `2 KB`–`16 KB` stacks | Main application (`pri = 3`, `16 KB`), UI/LCD (`8 KB`), timer-callback dispatch (`2 KB`), audio setup (`12 KB`), asset loader (`16 KB`), flash storage (`8 KB`), USB-MIDI (`16 KB` / `2 KB`), tuner (`2 KB`), input polling (`2 KB`). | `_init`, `_onf`, `_edit`, `w9` (`GetString`), and `ctx+52..80` timer callbacks. |
| **5. Idle** | Dedicated `2 KB` stack | TI SYS/BIOS idle task (`pri = 0`). | None. |

> **NOTE:** Boot starts most tasks at `pri = -1` (inactive). The main
> application task activates them at runtime.

### 2.1 TI SYS/BIOS API Rules by Execution Context

TI SYS/BIOS enforces strict calling-context rules across `Hwi`, `Swi`, and
`Task` contexts ([SPRUEX3](https://www.ti.com/lit/pdf/spruex3)):

| Operation | Hwi | Swi (`Fx_*`) | Task (`_init`, `_onf`, `_edit`, timers) |
|---|---|---|---|
| `Semaphore_post`, `Event_post`, `Swi_post` | Allowed | Allowed | Allowed |
| `Semaphore_pend` (timeout > 0), `Event_pend` | **Not allowed** | **Not allowed** | Allowed |
| `Task_sleep`, `GateMutexPri_enter` | **Not allowed** | **Not allowed** | Allowed |
| C-runtime heap / I/O library calls | **Not allowed** | **Not allowed** | Allowed |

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
- **Memory and cache coherency:** The C6745 has on-chip L1P (`32 KB`), L1D
  (`32 KB`), and L2 (`256 KB`, split between SRAM and cache). It also has
  external SDRAM on EMIFB. CPU writes to cached SDRAM stay in L1D/L2 until
  eviction or explicit writeback. EDMA and SPI peripherals read physical SDRAM
  directly (see [c6745-memory-hierarchy.md](c6745-memory-hierarchy.md)).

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

> **WARNING:** Do not save an experimental effect in a patch. Keep Autosave set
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
2. `_init` copies ROM `_Coe` defaults to `instance[1]` with `ctx+172` and zeroes
   `instance[2]` with `ctx+176` (`VERIFIED-HW`).
3. `_init` writes the state guard word and calls every `_edit` handler
   (`init_edit_calls: true`) to restore knob values (`VERIFIED-HW`).
4. During bulk patch load, `ctx+156` (`get_host_flags`) returns a non-zero
   value (`STATIC-ONLY`).

> **NOTE:** `_init` runs even when the effect page is not on screen. It runs
> during browser live-preview and during edits to other slots.

### 3.6 Stage 6: Steady-State Runtime (`VERIFIED-HW` / `STATIC-ONLY`)

- `Fx_*` runs at `2756.25 Hz` (16-sample stereo blocks) in the audio Swi
  (`VERIFIED-HW`).
- `_edit` and `_onf` run at Task level under the parameter-edit mutex. They run
  even when the effect is bypassed (`VERIFIED-HW`).
- `w9` (`GetString`) runs on the UI/LCD task when the UI draws the page or a
  knob moves (`STATIC-ONLY`).
- `ctx+52..80` timer callbacks run on the timer-callback dispatch task
  (`STATIC-ONLY`).
- When the tuner closes, the firmware writes `0` to `coeff[3]`. Do not assign a
  knob to `coeff[0]`, `coeff[1]`, `coeff[3]`, or `coeff[4]` (`VERIFIED-HW`).

### 3.7 Stage 7: Unload and Slot Replace (`STATIC-ONLY`)

> **CAUTION:** The ZD2 ABI has no `_deinit` callback. Do not keep any task,
> hook, or callback that points into the ELF after unload.

1. When a patch changes or a slot deletes, the host reuses the slot ELF memory.
2. The firmware does not call a cleanup handler inside the effect.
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
> callbacks do not block audio processing.

---

## 5. Non-ABI Direct-Memory Hazards

> **WARNING:** Do not include direct firmware-memory access in portable effects.
> Hardcoded firmware `1.20` addresses crash other firmware versions and other
> MS Plus models.

1. **Firmware-version pinning:** All internal RAM addresses and function
   addresses apply only to MS-70CDR+ firmware `1.20`. A bench-only probe must
   check a multi-pointer fingerprint (`ctx` base, `ctx[40]`, `ctx[43]`, and
   `ctx[44]`). If the check fails, the probe must return without action.
2. **`B14` Data Page exposure:** The firmware does not clear `B14` before it
   calls a ZD2 handler. `B14` points to the firmware global table, and every
   `*+B14[k]` offset changes between builds. Do not read or write through `B14`
   in portable effects.
3. **Execution-context violation:** Task-only SYS/BIOS routines cause RTOS
   exceptions if you call them from the audio Swi.
4. **Cache coherency:** DSP writes to SDRAM can stay in L1D/L2 cache. Without
   explicit cache writeback, EDMA transfers do not read the updated data.

---

## 6. Open Verification Items

These items are `STATIC-ONLY`. Test them on hardware before you rely on them:

- [ ] Runtime priorities assigned to each Task by the main application task.
- [ ] Whether slot unload or chain edit cancels pending `ctx+52..80` timers.

---

## Sources and Provenance

Every fact in this document comes from one of four sources:

1. **Public Texas Instruments documentation** (architecture, RTOS rules, and ABI):
   - [SYS/BIOS (TI-RTOS Kernel) User's Guide (SPRUEX3)](https://www.ti.com/lit/pdf/spruex3):
     `Hwi`, `Swi`, `Task`, and `Idle` preemption tiers, stack models, and API
     calling-context rules (Section 2).
   - [TMS320C6745/TMS320C6747 DSP Datasheet (SPRS377)](https://www.ti.com/lit/pdf/sprs377)
     and
     [TMS320C6745/C6747 Technical Reference Manual (SPRUH91)](https://www.ti.com/lit/pdf/spruh91):
     single-core C6745 architecture, ROM AIS bootloader, on-chip L1P/L1D/L2
     memory, and EDMA3/McASP/SPI/I2C/USB/EMIFB peripherals (Sections 1 and 2.2).
   - [The C6000 Embedded Application Binary Interface (SPRAB89)](https://www.ti.com/lit/pdf/sprab89)
     and
     [TMS320C6000 Optimizing C/C++ Compiler User's Guide (SPRUI04)](https://www.ti.com/lit/pdf/sprui04):
     register calling conventions, `B14` Data Page pointer,
     `--mem_model:data=far_aggregates`, RLE24 `.cinit` compression, and C6000
     ELF dynamic linking (Sections 1, 2.2, and 3.3).
   - [TMS320C674x DSP Cache User's Guide (SPRUG82)](https://www.ti.com/lit/pdf/sprug82):
     L1D/L2 cache behavior and EDMA cache coherency rules (Sections 2.2 and 5).
2. **Static analysis of the MS-70CDR+ firmware `1.20` updater image (`STATIC-ONLY`):**
   We extracted the C6745 AIS boot image from the official MS-70CDR+ firmware
   `1.20` updater and reconstructed its L2 SRAM and EMIFB SDRAM segments. We
   inspected the static TI SYS/BIOS `Task`, `Swi`, and `Hwi` configuration
   tables for task roles, stack sizes, and initial priorities (`pri = -1`,
   `pri = 31`, `pri = 3`, and the `2 KB` timer-callback dispatch task). We also
   inspected the `ctx+52..80` 9-slot × 8-channel timer dispatch path,
   parameter-edit mutex locking, and slot-unload ELF reuse (no `_deinit` hook).
3. **Static analysis of the 149 stock MS-70CDR+ `.ZD2` files (`STATIC-ONLY`):**
   We read back all 149 stock `.ZD2` effects from an MS-70CDR+ with firmware
   `1.20`. We inspected their embedded C6000 ELF `DATA` sections for `ctx`
   service calls (`ctx+52`/`ctx+56` timers, `ctx+156` bulk patch-load flags,
   and `w9` `GetString` display handlers).
4. **Hardware testing on MS-70CDR+ firmware `1.20` (`VERIFIED-HW`):**
   We tested clean-room DIY effects installed with `tools-pedal/pedal_diy.py`.
   These tests confirmed USB-MIDI SysEx install, `FLST_SEQ.ZT2` registration,
   unused-effect dormancy at boot, accepted DLE relocations, and `Dll_<Name>`
   entry. They also confirmed the pre-init `Fx_*` window, `_init` and
   chain-edit re-init, `2756.25 Hz` 16-sample stereo execution, `_edit`/`_onf`
   execution while bypassed, and `coeff[3]` zeroing on tuner close.
