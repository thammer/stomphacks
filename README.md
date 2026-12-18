# Stomphacks

Stomphacks is a set of tools and documentation for building your own effects for
the Zoom MS Plus series pedals. You write the effect in C, the pipeline here
compiles it and packs it into a ZD2 effect file (the container format the MS Plus
pedals load), and you install it on your pedal over USB-MIDI. It was worked out
and first hardware-tested on an MS-70CDR+; the tools and the gain example have
also run on an MS-50G+, an MS-60B+, an MS-80IR+ and an MS-200D+. Impulse
responses are
not handled yet, on any pedal.

WARNING: a broken effect saved into a patch can brick your pedal, and no way to
repair it has been tested here. Read [SAFETY.md](SAFETY.md) before you touch a pedal, and
follow it exactly. The rules in there came out of real crashes on real hardware.
None of them are theoretical.

## What works today

The first release gave you one complete, hardware-proven effect and the safety
tooling to install it without bricking anything. The second added three routing
effects and the documentation for how they work. The third was about ids and
names, so that effects from different people can live on the same pedal, and it
fixed a bug that reset the first knob of an effect after the tuner was used.
The fourth fixed a build that failed when the project sits deep in a folder
tree. The fifth added the MS-80IR+ and the MS-60B+ as build targets, and
more checks in the installer before it writes anything to a pedal. The sixth
let the tools handle an effect whose group byte differs from the top byte of
its id. The seventh documented the instance[3] buffer, the large memory
block every effect gets for delay lines, reverbs and other large data. This
release adds the MS-200D+ as a build target, takes up to 16 knobs and 28 KB
of code per effect, and has a new guide to sharing an effect.

The effect is `effects/gain/`: a level trim with a single knob (80 on the knob is
unity gain, 100 is +3.5 dB, on the same curve as a stock Zoom VOL knob). It is
small enough to read in one sitting (`effects/gain/gain.c` is under a hundred
lines), it follows every mandatory safety rule, and it is meant to be copied.
Duplicate the folder, change the identity fields and the math, rebuild, and you
have your own effect.

It is built clean-room, and the build is self-contained: the pipeline
generates the whole DSP blob from its own assembly and synthesizes the ZD2
container and the icon from scratch, so nothing from a stock Zoom file enters
the build and the result is yours to share. (One exception: a build for the
MS-60B+ or the MS-200D+ carries the three-byte category value the stock files
use for the effect's kind.) See
[docs/ip-and-licensing.md](docs/ip-and-licensing.md).

The routing family is `effects/wfsplit/`, `effects/wfswap/` and
`effects/wfmerge/`, for running two independent effect chains on one pedal. WfSplit turns the stereo path into two mono groups (one
per input jack, or two copies of one instrument), WfSwap switches which group
the effects after it apply to, and WfMerge brings the groups back together,
with modes for separate outputs per group, an A/B switch on the footswitch,
and parallel blends. All three are hardware-tested on two separate MS-70CDR+
units.

Read [docs/chain-routing.md](docs/chain-routing.md) before you combine them:
it explains the bus model they share, gives a recipe for each scenario, and
carries the one hard rule (never put a stock LINE SEL in the same patch as
the split/swap/merge family). The container format facts behind the build
live in [docs/zd2-format.md](docs/zd2-format.md).

New in this release:

* **The MS-200D+.** `"model": "ms-200d+"` builds for it, and the installer
  takes such a file on an MS-200D+ only. The example is
  `effects/gain-ms200d/` (`XXGAIN2D`), the gain under TOOL, tested on an
  MS-200D+ (firmware 1.20). See "Building
  for a pedal model" in [docs/building-effects.md](docs/building-effects.md).
  On an MS-200D+, check AUTO SAVE in the pedal's menu yourself
  ([SAFETY.md](SAFETY.md)).
* **`--skip-model-check` keeps one refusal.** A file whose group the
  connected model does not have is refused even with the flag, because the
  install would add a section to the pedal's effect list that an uninstall
  leaves behind.
* **Up to 16 knobs**, up from 10. Knobs 6 to 8, 10 to 12 and 14 to 16 need a
  max of 255 or less, because a saved patch keeps only 8 bits of their
  value. Tested with a 16-knob effect on an MS-70CDR+ (firmware 1.20). See
  the manifest section of [docs/building-effects.md](docs/building-effects.md).
* **Bigger kernels again.** An effect built with `"kernel_section": "text"`
  may have 28 KB of code for its kernel, up from 24 KB, plus the build's own
  code for the knobs. All of it still ends below the .audio section at
  0x7800 (30,720 bytes). Tested with 29,632 bytes of code in all, on an
  MS-70CDR+ (firmware 1.20). See the `kernel_section` row in
  [docs/building-effects.md](docs/building-effects.md).
* **[docs/sharing-effects.md](docs/sharing-effects.md)**: what to settle
  before the first release of an effect, how to test it, and a short list
  to check before asking for hosting on sym.bios.is.

New in the seventh release:

* **The instance[3] buffer.** "The instance[3] buffer" in
  [docs/zd2-abi.md](docs/zd2-abi.md): how an effect finds its large memory
  block, how big it is, and six rules for using it. The pedal does not clear this memory
  between effects, so what one effect leaves there reaches the next one.
* **Bigger kernels.** An effect built with `"kernel_section": "text"` may
  have 24 KB of code, up from 16 KB. See the `kernel_section` row in
  [docs/building-effects.md](docs/building-effects.md).
* **Paths with spaces.** `tools/build_zd2_from_asm.sh` now builds when the
  project sits in a folder whose path has spaces. Fixed by Dane
  (daneguitarist) in pull request #9.
* **[CONTRIBUTING.md](CONTRIBUTING.md)**: how pull requests are reviewed,
  AI-assisted ones included.

New in the sixth release:

* **Group byte and id can differ.** On an MS-70CDR+ the header byte at
  `0x5F` sets an effect's browser group; the id's top byte matches it by
  convention only. The
  installer, the backup and the list check now handle an effect where the
  two differ, also in an effect list another installer wrote. A `"group"`
  line in the manifest builds such a file. The example is
  `effects/gain-group6/` (`XXGAIN6`); it shares its id with `XXGAIN`, so
  install one of the two. Install and uninstall were tested on an
  MS-70CDR+ and an MS-50G+. See "One effect on several models" in
  [docs/effect-ids.md](docs/effect-ids.md).

  This needs a third fix in the zoom-zt2 clone. **If you already have a
  clone, apply `tools-pedal/patches/zoom-zt2-group.patch` and run
  `tools-pedal/zoomzt2_check.py`.** Without it the tools refuse such a file
  or list before anything is written.
* **One file name listed twice is refused** by the list check, the
  installer and the backup. On an MS-70CDR+ such a list emptied a browser
  column. If yours is refused, see "Installing and updating effects" in
  [SAFETY.md](SAFETY.md).
* **Several pedals connected.** The backup now refuses too, as the installer
  already did, and `--port "<exact port name>" --expect-model MODEL` names
  one for both. See item 6 of "Before anything else, every session" in
  [SAFETY.md](SAFETY.md).

Not handled yet, on any pedal: impulse responses. The build tools make no
`.ZIR` file and the installer does not install one, so an effect that needs
an impulse response cannot be built or installed with these tools.

New in the fifth release:

* **Four build targets.** A `model` line in the manifest picks `ms-70cdr+`
  (the default, which also serves the MS-50G+), `ms-50g+`, `ms-80ir+` or
  `ms-60b+`. It sets the target word and the group number and name in the
  file's header, and the build refuses a group the model does not have. An
  MS-60B+ build also carries, at header offset 122, the category value Zoom's
  own MS-60B+ files use for the effect's kind. The gain examples for the two
  new models are `effects/gain-ms80ir/` (`XXGAIN80`, group `TOOL`) and
  `effects/gain-ms60b/` (`XXGAIN60`, group `SFX`). See "Building for a pedal
  model" in [docs/building-effects.md](docs/building-effects.md).
* **One build file for several models.** A `models` line lists the pedals,
  and the build writes one file per model, giving each model's file that
  model's group number as the id's top byte. `effects/gain-models/` builds
  the three gain examples this way, byte-identical to the files their own
  manifests build. See "One build file for several models" in
  [docs/building-effects.md](docs/building-effects.md).
* **Your own icon.** `"icon_frames"` takes two images (PNG or PBM), the 72x97
  browser tile and the 102x128 edit picture, and `"icon_invert": true` marks
  a dark design. The example `effects/gain-icon/` (`XXGAINIC`) builds; it has
  not been installed on a pedal. See "A custom icon" in
  [docs/building-effects.md](docs/building-effects.md).
* **More checks before the installer writes anything.** It refuses when:
  * more than one MS Plus pedal is connected, the model is unknown, or it is
    not the model `--expect-model` names;
  * the file's target word or group does not fit the connected model (an
    MS-70CDR+ build in group 7, SFX, is refused on the MS-60B+, where group 7
    is PITCH SHIFT);
  * the effect is over the load limit: an effect whose loaded image is 80,512
    bytes runs on an MS-70CDR+, one of 81,448 bytes froze it when a patch with
    it loaded. The build refuses this too (`tools/load_limit.py`);
  * on an uninstall, the current patch uses the effect. It also lists the
    saved patches that use it. Select a patch without it first.
* **Ids checked by class.** The build accepts a playground id (low16
  `0x1000`-`0x13ff`) or an id in an author range (`0x2000` and up), and
  refuses the reserved range `0x1400`-`0x1fff` and everything below the
  playground apart from the old page `07000f07`-`07000fff`. A manifest without an `author` line is a playground build: a
  playground id and an `XX` filename.
* **Clearer refusals.** A refusal before anything is written exits with 2. An
  unresolved transfer tells you to run `rescue` before anything else, a
  power-cycle included. A late autosave-OFF confirmation is reported, and it
  never lets a write through.
* **Backups with a missing icon.** When a registered effect has no icon file
  on the pedal (the tool asks the pedal for it by name), the backup tool
  names it in a warning and in `icons-absent.txt` and completes the backup.
  A missing effect file still stops it.
* **Browser columns.** On an MS-70CDR+ the column an effect shows in follows
  the header byte at `0x5F`, not the id's top byte. See "How ids are
  structured" in [docs/effect-ids.md](docs/effect-ids.md).
* **Setup.** A second fix for the zoom-zt2 clone ships as a patch file, and
  `tools-pedal/zoomzt2_check.py` checks offline that the clone has both. The
  build finds the TI compiler in its standard install folder on macOS, Linux
  and Windows, and stops early with a clear message when the virtual
  environment or the zoom-zt2 clone is missing. The scaffold generator is
  now `tools/zd2_scaffold.py` (it was `zd2_cleanroom`), with the same output.
  See "Getting started".
* **Safer advice in [SAFETY.md](SAFETY.md)** when the installer refuses
  because the effect list on the pedal does not validate: do not drive
  zoom-zt2 by hand (it reads such a list short and would write the short list
  back), and leave the list as it is until you know the cause.

New in the third release:

* Ids and names. [docs/effect-ids.md](docs/effect-ids.md) now says which ids
  to use on your own pedal and how to get a range of your own for effects you
  share, [docs/id-scheme.md](docs/id-scheme.md) describes the proposal behind
  it, and [ids/effect-authors.json](ids/effect-authors.json) lists who has
  which range. The category table covers all five MS Plus models.
* The build tool checks the filename prefix, and refuses a name that a stock
  effect already uses.
* The installer reads the pedal's effect list first, and refuses an effect
  whose id or filename is already installed.
* The installer checks the free space on the pedal before it writes
  anything, and refuses an install that would leave less than 100 KB free.
  `--free-margin-kb N` sets a different margin, never below 32 KB.
* A fix for the knob that reset after the tuner. The pedal writes a zero into
  one coefficient slot when the tuner closes, and the build tool used to give
  that slot to the first knob. It now uses slots 5 and up. Rebuild your
  effects to get the fix.
* A momentary footswitch. An effect can offer a LATCH / UNLATCH toggle, and
  WfMerge has one. See [docs/building-effects.md](docs/building-effects.md).
* The example effects have new ids, and the gain file is now `XXGAIN`. If the
  earlier builds are on your pedal, uninstall them before you rebuild, while
  you still have the build files they were installed from.

The gain is still the place to start if you want to write your own effect,
and the philosophy has not changed: a small set of effects, built and
installed the safe way.

If you would rather skip the toolchain entirely: one-click install of shared
effects at https://sym.bios.is.

## Getting started

You need:

* A Zoom MS Plus pedal. The tools were worked out on an MS-70CDR+ and have also
  run on an MS-50G+ (firmware 1.40), an MS-80IR+ (firmware 1.10), an
  MS-60B+ (firmware 1.20) and an MS-200D+ (firmware 1.20). Which pedals an
  effect has run on is said where that effect is described above: the
  MS-80IR+ gain example has run on the MS-80IR+ only, the MS-60B+ gain
  example on the MS-60B+ only, and the MS-200D+ gain example on the MS-200D+
  only.
* TI C6000 Code Generation Tools 8.5.0 (the `cl6x` compiler), free from Texas
  Instruments. The build finds it in the standard install folder of your
  system, `/Applications/ti` on a Mac, `/opt/ti` or `~/ti` on Linux,
  `C:\programs` or `C:\ti` on Windows, and takes the newest version there.
  The `ZOOM_TI_CGT` environment variable points it anywhere else. For
  example:

  ```
  export ZOOM_TI_CGT=/Users/me/tools/ti-cgt-c6000_8.5.0.LTS    # Mac, Linux
  $env:ZOOM_TI_CGT = "D:\tools\ti-cgt-c6000_8.5.0.LTS"         # Windows PowerShell
  ```

  `.venv/bin/python3 tools/ti_cgt_root.py --show` prints the folder the
  build will use.

  The whole path (build, install, readback compare, an audio audition,
  clean uninstall) has been run through and passed on real hardware on
  both macOS and Windows. On Windows, use `.venv\Scripts\python.exe` in
  place of `.venv/bin/python3` wherever it appears below.
* Python 3 and a virtual environment:

  ```
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  ```

* A clone of [mungewell/zoom-zt2](https://github.com/mungewell/zoom-zt2) inside
  this repo, so it sits at `zoom-zt2/` in the root. The build uses it to read
  and write the ZD2 file format, the pedal scripts use it for the MIDI
  transfers, and both import it from there.

  The clone needs three fixes that are not merged upstream yet. The first is
  [pull request 112](https://github.com/mungewell/zoom-zt2/pull/112): without
  it, listing the files on the pedal can stop early, without an error, at a
  file with a 12-character name (the pedal's own effect list, `FLST_SEQ.ZT2`,
  is one), so a backup can end up incomplete. The second ships here as a
  patch file: without it, a message from the pedal that is not SysEx, which
  the pedal sometimes sends in the middle of a file check, crashes the check,
  and a backup dies with the pedal's file session still open. The third
  ships as a patch file too: without it, zoom-zt2 takes the group of an
  effect-list entry from the top byte of its id, so it reads a list short
  when an effect's id has another top byte than the section it is listed
  in. Apply all three in the clone, in this order, then check:

  ```
  git -C zoom-zt2 fetch origin pull/112/head
  git -C zoom-zt2 cherry-pick -n FETCH_HEAD
  git -C zoom-zt2 apply --ignore-whitespace ../tools-pedal/patches/zoom-zt2-receive-sysex.patch
  git -C zoom-zt2 apply --ignore-whitespace ../tools-pedal/patches/zoom-zt2-group.patch
  .venv/bin/python3 tools-pedal/zoomzt2_check.py
  ```

  A clone that already has the first two only needs the last two lines.

  The last command needs no pedal and must end with `zoomzt2_check: PASS`.
  Run it again after any `git pull` in the clone.

## Build the gain effect

One command turns the manifest and the C kernel into an installable effect:

```
.venv/bin/python3 tools/zd2_make_effect.py effects/gain/manifest.json
```

The output lands in `effects/gain/build/`: the upload pair `XXGAIN.ZD2` and
`XXGAIN.ZIC` (the effect and its icon), and a `REPORT.md`. Every check in
`REPORT.md` must pass before the effect goes anywhere near a pedal. That report
is the gate between a green build and hardware.

## Install it, the safe way

Read [SAFETY.md](SAFETY.md) before you run any of this. It has the full
procedure, the reason for each step, and what to do if the pedal misbehaves.
The commands, in order, one at a time, checking each result before the next:

1. Open the session. It turns autosave OFF and stops unless the pedal confirms
   it:

   ```
   .venv/bin/python3 tools-pedal/safe_connect.py session/
   ```

2. Back up the pedal before your first write to it:

   ```
   .venv/bin/python3 tools-pedal/backup_pedal.py backup/
   ```

3. Install the effect and its icon. Add `--dry-run` first to see what it would
   do without touching the pedal:

   ```
   .venv/bin/python3 tools-pedal/pedal_diy.py install effects/gain/build/XXGAIN.ZD2
   ```

4. Read it back and compare it with the exact file you uploaded:

   ```
   .venv/bin/python3 tools-pedal/readback.py XXGAIN.ZD2 session/XXGAIN-back.ZD2
   cmp effects/gain/build/XXGAIN.ZD2 session/XXGAIN-back.ZD2
   ```

5. Try it in the current patch and never save a patch with a build you are
   still testing.

6. Uninstall it at the end of the session, with the path of your local build
   file:

   ```
   .venv/bin/python3 tools-pedal/pedal_diy.py uninstall effects/gain/build/XXGAIN.ZD2
   ```

## Docs

* [SAFETY.md](SAFETY.md) - read first. The anti-bricking rules and the full
  install procedure.
* [docs/building-effects.md](docs/building-effects.md) - the build
  walkthrough: the manifest, the kernel rules, what build/REPORT.md proves.
* [docs/zd2-abi.md](docs/zd2-abi.md) - how effect code talks to the pedal
  firmware: the entry points, the coefficient and state layout, the audio bus.
* [docs/rtos-execution-model.md](docs/rtos-execution-model.md) - the single-chip
  TI SYS/BIOS execution tiers, end-to-end ZD2 effect lifecycle (install → boot →
  runtime → unload), and timer-callback task dispatch (MS-70CDR+ 1.20).
* [docs/effect-ids.md](docs/effect-ids.md) - picking an effect ID and filename
  that collide with nobody.
* [docs/sharing-effects.md](docs/sharing-effects.md) - before you share an
  effect: what to settle early, how to test it, and the list for hosting.
* [docs/ip-and-licensing.md](docs/ip-and-licensing.md) - what this repo will
  never contain, and what you can and cannot share.
* [CONTRIBUTING.md](CONTRIBUTING.md) - how pull requests are reviewed, AI-assisted
  ones included.

## What this repo will never contain

Stock Zoom effect files, pedal firmware, disassemblies of either, or any code
derived from them. Facts about the file format and the firmware interface are
written here in my own words. Facts are free. Zoom's code is Zoom's. The full
policy is in [docs/ip-and-licensing.md](docs/ip-and-licensing.md).

## Needs investigating

* Three container fields are still undecoded: a 73-byte flag block at
  offset 16, a 3-byte category tag at offset 122, and the 16-byte trailer at
  the end of the file. Builds ship all three zeroed, except that an MS-60B+
  or MS-200D+ build sets the category tag. That is hardware-proven to load
  and run for a simple effect like the gain, on the MS-50G+, MS-60B+,
  MS-70CDR+, MS-80IR+ and MS-200D+. The category tag
  had a closer test: on the MS-50G+, MS-60B+, MS-70CDR+ and MS-80IR+, a gain
  build with the tag zeroed and the same build with the stock value for its
  group (`ffe500` for SFX, `6b1687` for TOOL on the MS-80IR+) behaved the
  same: the same install, browser group, screen text and Level figures. The
  icon was not compared on the MS-70CDR+ and the MS-80IR+. What the fields
  MEAN when stock effects set them is still unknown, and other effect classes
  are extrapolation until tested. The current
  theory for the category tag is that it is an RGB colour for the effect's
  category: the stock values, read that way, run around a colour wheel in
  group order (DYNAMICS `3d258e` indigo, DRIVE `ae0158` magenta, MODULATION
  `ff8c00` orange, REVERB `1b9850` green). Not confirmed.
* Guitar Lab may not list a zeroed-field effect in its browser, and shows a
  blank icon in its edit window (the params are still editable there). The
  pedal itself is unaffected. Whether that is caused by the zeroed fields or
  is true of any DIY effect is untested.
* Impulse responses (`.ZIR` files), on any pedal. How to build one and
  install it with an effect has not been worked out here.
* Effect IDs. The scheme is a proposal, not a settled standard. Two authors
  who pick ids by hand, without a range from
  [ids/effect-authors.json](ids/effect-authors.json), can still collide.

## Useful links

* https://github.com/mungewell/zoom-zt2
* https://github.com/ELynx/zoom-fx-modding
* https://github.com/repeat98/ZoomMultistompZDL
* https://github.com/thammer/zoom-explorer

## Acknowledgements

A huge thank you to everyone who reverse-engineered these pedals in the open and
shared what they found. This release stands directly on their work.

mungewell (and the zoom-zt2 contributors): Stomphacks builds on zoom-zt2, which
does the ZD2 file handling and every MIDI transfer here. The install tooling is a
safety wrapper around it, the hard transport work is his.

ELynx, whose zoom-fx-modding research goes deep into how the effects themselves
work, and whose DIY effects for the previous pedal generation showed how far a
modder can take these boxes. His work is GPL licensed, so nothing from it is
copied here, but I learned a lot from reading it.

repeat98, whose ZoomMultistompZDL worked out how to build effects from C for the
previous pedal generation (the ZDL format, the predecessor to ZD2). It is the
reason I believed this was within my reach on the MS Plus pedals (as I don't speak TI C6000 assembly yet).

And the people who worked out the MS Plus MIDI protocol in the open and answered
a lot of questions along the way: mungewell, nomadbyte, and shooking.

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 Thomas Hammer (Waveformer).
