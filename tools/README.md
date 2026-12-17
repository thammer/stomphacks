# tools

Pedal-safe scripts only. The contract: nothing in this folder may communicate
with a pedal.

Allowed here:

* Reading and analysing local files (ZD2 and ZIC parsing, ELF inspection)
* Writing local output files (generated assembly and C, built containers, icons,
  reports)

Never here:

* MIDI I/O of any kind (mido, python-rtmidi, amidi, SysEx)
* Anything that uploads, downloads, deletes or modifies files or patches on a
  pedal
* Network access

Scripts that talk to the pedal live in `tools-pedal/`; see its README.

The point of the split: anything that can touch the pedal deserves your full
attention every single time, and everything else should not need it. This folder
is the safe side of that line. Keep every script in it there: local files only.

## The build tools

* `zd2_make_effect.py`: the build. Give it an effect folder's `manifest.json`
  and it compiles the C kernel with the TI C6000 compiler, generates the rest of
  the DSP blob to the documented ABI, assembles the ZD2 container and the ZIC
  icon, verifies the whole thing, and writes `build/REPORT.md`. This is the one
  command you run to turn source into an installable effect.
* `zd2_scaffold.py`: generates the whole DSP scaffold (entry stub, init,
  parameter and function tables, coefficient table, one edit handler per knob)
  as fresh assembly written to the documented ABI, with no Zoom-authored
  code in it. That is what makes a built effect shareable.
  `zd2_make_effect.py` calls it; you do not run it directly.
* `zd2_from_scratch.py`: synthesizes the ZD2 container and the ZIC icon from
  scratch, so the build needs no stock effect file at all. The three undecoded
  container header fields ship zeroed (hardware-proven to load and run; an
  MS-60B+ or MS-200D+ build carries the stock category value in one of them),
  and the rest of the header follows the stock corpus exactly: the constant
  120 at offset 4 (it is not a file length) and the target word of the
  manifest's model (0x0090, 0x00a0, 0x0290 or 0x0100). Its `verify_envelope()`
  asserts those invariants plus a valid checksum and a clean section layout on
  every finished build, and the installer refuses to upload a file that fails
  them, so a malformed container stops at your desk, not on the pedal.
  `zd2_make_effect.py` calls it; run it yourself for its `--selftest`, or
  `--recontainer` to zero the fields of an existing effect.
* `zd2_strip.py`: strips the debug and symbol dead weight (DWARF sections, the
  static symbol table) out of the DSP ELF object (Executable and Linkable Format)
  inside a container, keeps everything the loader needs, and verifies the result
  round-trips byte for byte.
* `zd2_roundtrip.py`: parses a ZD2 file and rebuilds it, then checks the rebuild
  is byte-identical to the original. A quick way to prove the container
  parse-and-repack path is lossless before you trust it with a real effect.
* `flst_check.py`: validates a pedal effect list (`FLST_SEQ.ZT2`) offline - it
  must be 8502 bytes, or longer with only zero bytes past 8502, parse with the effect-list grammar, round-trip
  byte-for-byte, and list no file name more than once. An entry whose id's
  top byte differs from its section is allowed and gets a note; reading such
  a list needs the group fix in the zoom-zt2 clone
  (`tools-pedal/patches/zoom-zt2-group.patch`), and without it the check
  fails and says so. `FLST_SEQ.ZT2`
  is the file the pedal reads FIRST at boot, so a bad one can stop it booting
  (SAFETY.md "An invalid ZD2 file can brick your pedal too"); this is how the effect
  list an install is about to write is checked on the PC, before any byte
  reaches the pedal. `--simulate-add <FILE.ZD2>` / `--simulate-remove <NAME>`
  show the exact effect-list change an install/uninstall would make. The
  installer (`tools-pedal/pedal_diy.py`) calls its library entry points as a
  mandatory pre-flight. This is local-file analysis only - it never touches the
  pedal, so it lives here.
* `build_zd2_from_asm.sh`: the shared backend that assembles and links a TI
  C6000 assembly file and packs the result into a ZD2 container, then validates
  the CRC and round-trips it. `zd2_make_effect.py` calls it; you rarely run it
  by hand.
* `ti_cgt_root.py`: finds the TI C6000 compiler. It looks in the standard
  install folder of your system (`/Applications/ti` on a Mac, `/opt/ti` or
  `~/ti` on Linux, `C:/programs` or `C:/ti` on Windows) and takes the newest
  version that has `bin/cl6x` in it; the `ZOOM_TI_CGT` environment variable
  overrides it. `zd2_make_effect.py` uses it and hands the same folder on to
  `build_zd2_from_asm.sh`. `--show` prints the folder it finds, `--selftest`
  checks the lookup rules.
* `load_limit.py`: the per-effect load limit. An effect whose loaded image
  (the code and constant data the pedal loads) is 80,512 bytes runs on an
  MS-70CDR+; one of 81,448 bytes freezes it when a patch with it loads.
  `zd2_make_effect.py` refuses a build over the limit, and the installer
  refuses to upload one. Give it a built `.ZD2` to measure it.
* `model_groups.py`: the effect groups of each MS Plus model (group number
  and group name, from the stock files). `zd2_from_scratch.py` writes from
  this table and the installer checks an upload against it for the
  connected model, so the two cannot disagree. Standard library only, so
  the installer needs none of the builder's dependencies to read it.
* `example_icon.py`: draws the two icon frames of the `effects/gain-icon`
  example as PBM text files (plain Python, no imaging library). The build
  never runs it: the manifest lists the files it wrote. Copy it as a
  starting point for your own icon; `docs/building-effects.md`, "A custom
  icon", describes the frames.
