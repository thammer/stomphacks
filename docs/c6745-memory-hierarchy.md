# TMS320C6745 Memory and Audio Latency Guide

**Applicability:** Zoom MS Plus series (hardware-verified on MS-70CDR+, firmware `1.20`)
**Verification status:** `VERIFIED-HW` unless marked `STATIC-ONLY`
**Scope:** External SDRAM (EMIFB), L1P/L1D/L2 caches, EDMA3, and DSP access patterns

The Zoom MS Plus pedals run on a **TI TMS320C6745** DSP. External SDRAM sits
behind a 16-bit bus (**EMIFB**) and two levels of on-chip cache (**L1P / L1D /
L2**). The DSP core executes up to 8 instructions per cycle, while SDRAM is
much slower. Memory access order and buffer spacing decide whether an effect
runs fast or stalls on RAM.

For the `instance[0..3]` contract, the 3-word `instance[3]` descriptor,
validation rules, sliced clearing, and float-only storage rules, see
[zd2-abi.md](zd2-abi.md#the-instance3-buffer).

---

## 1. External SDRAM: The 16-Bit EMIFB Bus

The 176-pin **TMS320C6745** has a **16-bit external SDRAM bus** (**EMIFB**).
The MS-70CDR+ has 8 MB of SDRAM in total. It allocates `705,600` bytes
(`176,400` `float32` samples) per effect slot at `instance[3]`.

- **Single `float32` transfer:** One 32-bit float requires **2** 16-bit
  transfers over EMIFB.
- **L1D cache-line fill (`64` B):** Pulling 16 `float32` samples requires
  **32** 16-bit transfers.
- **L2 cache-line fill (`128` B):** Pulling 32 `float32` samples requires
  **64** 16-bit transfers.
- **Page hit (same row):** Consecutive reads in an open SDRAM row stream at
  1 halfword per EMIFB clock after the initial `CAS` delay.
- **Page miss (row conflict):** Jumping to a different row in the same bank
  forces a Precharge (`tRP`) → Activate (`tRCD`) → CAS (`CL`) cycle. Each row
  conflict adds dozens of stall cycles.

### 1.1 Per-Slot SDRAM Budget (`instance[3]`)

Firmware `1.20` allocates 6 contiguous `705,600`-byte (`176,400` `float32`
samples = 4.0 s at 44.1 kHz) `instance[3]` slots (`4,233,600` B ≈ `4.04 MB` of
the `8 MB` SDRAM; `STATIC-ONLY`). See
[zd2-abi.md](zd2-abi.md#the-instance3-buffer) for the 3-word descriptor layout,
bounds-validation check, sliced clearing, and float-only rules.

- **Confirmed DIY layouts (`VERIFIED-HW`, MS-70CDR+ `1.20`):**
  - `705,536` B (full slot): 8×8 modulated Hadamard FDN reverb with 6-stage
    all-pass diffusion, stereo pre-delay, and `+64`-byte L1D skew pads.
  - `524,352`–`524,544` B (`~512 KB`): stereo `2 × 65,536`-sample ring buffers
    with `+64`-byte skew (`~1.49` s stereo), leaving `~181 KB` free.
  - `164,480` B (`~160.6 KB`): multi-line stereo reverb.
  - `32,768` B (`32 KB`): `2 × 4,096`-sample stereo pitch buffers.

---

## 2. Cache Hierarchy (L1D → L2 → SDRAM)

Three on-chip memory blocks sit between CPU registers and external SDRAM:

- **L1P (`32 KB`):** Direct-mapped program cache (`32`-byte line = 8 instructions).
- **L1D (`32 KB`):** 2-way set-associative data cache (`64`-byte line = 16 `float32` samples).
- **L2 (`256 KB`):** 4-way set-associative unified cache/SRAM (`128`-byte line = 32 `float32` samples).

When `Fx_*` loads a sample (`LDW`), the hardware checks **L1D → L2 → EMIFB/SDRAM**:

| Memory Tier | Size and Layout | Line Size | Approx. Latency | Typical Contents |
|---|---|---|---|---|
| **Registers** | 64 × 32-bit (`A0..A31`, `B0..B31`) | 4 B / 8 B | **1 cycle** (up to 2 loads/cycle) | Unpacked `instance[2]` state (`st_*`), block constants (`k_*`), active samples. |
| **L1D Cache** | 32 KB, 2-way | **64 B** (16 floats) | **1 cycle** (4 delay slots hidden by `SPLOOP`) | `ctx[1]` bus (`128` B), `instance[1]` (`840` B, `STATIC-ONLY`), `instance[2]` (`672` B `STATIC-ONLY`; `644` B usable `VERIFIED-HW`), stack (`B15`), active delay taps. |
| **L2 Cache / SRAM** | 256 KB, 4-way | **128 B** (32 floats) | **~8–12 cycles** (L1D miss → L2 hit) | Firmware `ctx`, audio buses (`ctx[0..2]`), ramp buffers (`ctx[7..10]`), and per-slot parameter state in L2 SRAM (`STATIC-ONLY`, FW `1.20`); cached `.text`, `.const`, and short delay lines (`<= 32–64 KB`). |
| **EMIFB SDRAM** | 8 MB off-chip (`705,600` B/slot) | 64 B / 128 B fills | **~65–85 cycles** (page hit)<br>**~110–150+ cycles** (row conflict) | Long delays, loopers, and multi-tap reverb tanks (6 contiguous slots = `4.04 MB`). |

### 2.1 TI C674x Cache and Stack Rules

- **L1D is read-allocate only:** An L1D write miss does not fetch a 64-byte
  line into L1D. It streams through the 4-entry write buffer to L2/SDRAM
  without evicting hot L1D read lines. Sequential writes (`buf[wpos] = x`) do
  not pollute L1D lines that hold active read taps (`buf[rpos]`).
- **L2 is write-allocate:** L2 caches both reads and writes in 128-byte lines.
- **Hot audio buses stay on-chip (`STATIC-ONLY`, FW `1.20`):** The firmware
  places `ctx`, `ctx[0..2]`, and `ctx[7..10]` in on-chip L2 SRAM. Audio-bus
  accesses do not stall on EMIFB/SDRAM.
- **Stack memory depends on execution tier:** `Fx_*` runs in the audio Swi on the
  shared TI SYS/BIOS system stack. Control handlers and `ctx+52..80` timers run
  on dedicated Task stacks (as small as `2 KB`). Keep stack arrays small (see
  [rtos-execution-model.md](rtos-execution-model.md)).

### 2.2 L1D Address Mapping

The 2-way L1D cache forms a table of **`128` sets (rows) × `2` ways (columns)**
(`256` sets if no L1D is reserved as SRAM). Each cell holds one tag and one
**64-byte line** (16 `float32` samples). The CPU splits every 32-bit address
into three fields:

```
31                    13 12          6 5            0
+-----------------------+-------------+--------------+
|        Tag (19)       | Set Idx (7) | Offset (6)   |
+-----------------------+-------------+--------------+
  "which 8 KB region?"    "which row?"  "byte 0..63"
```

1. The CPU selects one row: `row = cache[Set_Index]`.
2. The CPU compares `Tag` against `row[0].tag` and `row[1].tag`.
3. On a hit, the CPU returns the word at `Offset` in 1 cycle.
4. On a miss, the CPU fetches 64 bytes from L2/SDRAM and replaces the older
   way.

### 2.3 Cycle Budget per Audio Block

At `44.1 kHz` with 16 stereo frames per block, the pedal calls `Fx_*` every
**`362.8` microseconds** (`2,756.25` calls/sec). At `300`–`375 MHz`, the entire
6-slot chain plus firmware shares `110,000`–`135,000` cycles per block
(`~7,000`–`8,400` cycles per stereo sample). One SDRAM row-conflict miss
(`~120` cycles) costs as much as hundreds of pipelined float multiplies and
adds (`MPYSP` / `ADDSP`).

---

## 3. EDMA3 and Cache Coherency

The TMS320C6745 includes an **EDMA3** DMA controller:

- **Firmware audio I/O:** The firmware uses EDMA3 to transfer 16-frame audio
  blocks between **McASP** (ADC/DAC) and internal RAM in the background.
- **Direct physical access:** EDMA3 and peripheral controllers (McASP, SPI)
  bypass L1D and L2 caches and access physical memory directly. The firmware
  manages cache writeback and invalidation for its own DMA buffers.
- **ZD2 plugins:** Dynamically loaded `.ZD2` effects do not own EDMA channels
  or interrupts. They read and write memory through L1D and L2 caches.

---

## 4. Multi-Line Buffers and L1D Set Collisions

A `.ZD2` effect has no `malloc()`. Slice the flat `instance[3]` SDRAM array
(`float *sdram = (float *)dd[0]`) with pointer offsets.

### Power-of-Two Collision Trap

L1D is `32 KB`, 2-way set-associative, with `64`-byte lines (`256` sets).
Offset uses bits `5..0`, Set Index uses bits `13..6`, and Tag uses bits
`31..14`. Each way holds `16 KB` (`0x4000` bytes = `4,096` floats), so
addresses spaced by multiples of `16 KB` map to the same L1D set.

Suppose a reverb or multi-tap delay places **4 ring buffers of `4,096` floats
(`16 KB` = `0x4000` B)** back to back:

```c
float *dline_0 = sdram + 0 * 4096;   // base + 0x0000
float *dline_1 = sdram + 1 * 4096;   // base + 0x4000
float *dline_2 = sdram + 2 * 4096;   // base + 0x8000
float *dline_3 = sdram + 3 * 4096;   // base + 0xC000
```

```
Address        | Tag (31..14) | Set Index (13..6) | Offset (5..0)
---------------+--------------+-------------------+--------------
base + 0x0000  | ...00        | 00000000  (Set 0) | 000000
base + 0x4000  | ...01        | 00000000  (Set 0) | 000000
base + 0x8000  | ...10        | 00000000  (Set 0) | 000000
base + 0xC000  | ...11        | 00000000  (Set 0) | 000000
```

All 4 buffers map to Set `0`. Because L1D has only 2 ways per set, reading 3
or more buffers at the same offset evicts lines before the next sample can
reuse the other 15 floats. Each evicted line spills into L2 (`~8–12` cycles per
refill).

L2 (`256 KB`, 4-way, `128`-byte lines) has `64 KB` (`0x10000` B = `16,384`
floats) per way. If 5 or more active buffers sit at multiples of `64 KB`, L2
also thrashes and stalls on external SDRAM.

### Fix: `+64`-Byte or `+128`-Byte Stride Padding

Add 1 unused L1D cache line (`64` B = `16` floats) after each buffer
(`4,112`-float stride), while keeping `wpos & 4095u` for wrapping:

```c
float * restrict dline_0 = sdram + 0u * 4112u;   // base + 0x0000
float * restrict dline_1 = sdram + 1u * 4112u;   // base + 0x4040
float * restrict dline_2 = sdram + 2u * 4112u;   // base + 0x8080
float * restrict dline_3 = sdram + 3u * 4112u;   // base + 0xC0C0
```

Adding `0x40` (`64` B) increments bit 6 (the lowest Set Index bit) and keeps
64-byte alignment:

```
Address        | Tag (31..14) | Set Index (13..6) | Offset (5..0)
---------------+--------------+-------------------+--------------
base + 0x0000  | ...00        | 00000000  (Set 0) | 000000
base + 0x4040  | ...01        | 00000001  (Set 1) | 000000
base + 0x8080  | ...10        | 00000010  (Set 2) | 000000
base + 0xC0C0  | ...11        | 00000011  (Set 3) | 000000
```

All 4 buffers now map to separate L1D sets (`Set 0..3`) and stay resident in
L1D across all 16 samples of the block. For 5 or more buffers at `64 KB`
multiples, pad by `+128` bytes (`+32` floats, one L2 line) to separate both L1D
and L2 sets at once.

---

## 5. Practical Rules for Effect Authors

1. Unpack `instance[2]` into local C variables before the 16-sample loop.
2. Move transcendental math (`sin`, `cos`, `tan`, `exp`, `log`, `pow`, `1/x`)
   out of the 16-sample loop.
3. Pad parallel power-of-two SDRAM buffers at `16 KB` multiples by `+64` bytes
   (`+16` floats) for L1D, or `+128` bytes (`+32` floats) for both L1D and L2.
4. Prefer short inline math (`_rcpsp`, `_rsqrsp`, or polynomials) over random
   lookups in large `.const` tables.

---

## Sources and Provenance

Every fact in this document comes from one of four sources:

1. **Public Texas Instruments documentation** (C6745 memory, cache, and bus hardware):
   - [TMS320C6745/TMS320C6747 DSP Datasheet (SPRS377)](https://www.ti.com/lit/pdf/sprs377)
     and
     [TMS320C6745/C6747 Technical Reference Manual (SPRUH91)](https://www.ti.com/lit/pdf/spruh91):
     16-bit EMIFB SDRAM bus, L1P/L1D/L2 sizes, and EDMA3 controller.
   - [TMS320C674x DSP Cache User's Guide (SPRUG82)](https://www.ti.com/lit/pdf/sprug82)
     and
     [TMS320C674x DSP Megamodule Reference Guide (SPRUFK5)](https://www.ti.com/lit/pdf/sprufk5):
     L1D (`64`-byte lines, 2-way set-associative) and L2 (`128`-byte lines,
     4-way set-associative) geometry, conflict misses, and EDMA cache coherency.
2. **Static analysis of the MS-70CDR+ firmware `1.20` updater image (`STATIC-ONLY`):**
   We extracted the C6745 AIS boot image from the official MS-70CDR+ firmware
   `1.20` updater and reconstructed its loaded L2 SRAM and EMIFB SDRAM layout.
   This confirmed the `8 MB` SDRAM map, `705,600`-byte per-slot `instance[3]`
   regions, and `MAR` cacheability settings.
3. **Static analysis of the 149 stock MS-70CDR+ `.ZD2` files (`STATIC-ONLY`):**
   We read back all 149 stock `.ZD2` effects from an MS-70CDR+ with firmware
   `1.20`. Inspection of stock delay and reverb ELFs (such as `DELAY_C.ZD2`)
   confirmed the 3-word `instance[3]` descriptor (`base`, `end`, `size`) and
   `4000 ms` (`176,400` floats = `705,600` bytes) upper bound.
4. **Hardware testing on MS-70CDR+ firmware `1.20` (`VERIFIED-HW`):**
   We tested clean-room delay and reverb effects installed with
   `tools-pedal/pedal_diy.py`. These tests confirmed full `705,600`-byte
   `instance[3]` buffer usage and stable real-time audio without dropouts. A
   clean-room stereo micro-chorus probe running its 100%-wet delay ring inside
   `instance[2]` (single-slot `192..644` B and two simultaneous slots at
   `644` B each) additionally verified `644`-byte per-slot `instance[2]` usage
   and slot isolation while leaving the trailing `28` bytes (`644..671`)
   untouched.
