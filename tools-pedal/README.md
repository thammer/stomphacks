# tools-pedal

Everything in this folder talks to an MS Plus pedal over USB-MIDI. It is the
counterpart to `tools/`, which never does.

The line that keeps the pedal alive is drawn per operation, not per folder.
Read-only operations (finding the pedal, backing it up, reading its state) are
routine and low risk. Every operation that WRITES to the pedal (installs,
uninstalls, patch writes, deletes, anything that changes what is stored on it)
gets deliberate, command-by-command attention: you look at it and confirm it,
every single time. That confirm-every-mutation habit is the anti-bricking gate.
Do not automate past it.

## Rules for scripts in this folder

1. Read [../SAFETY.md](../SAFETY.md) first. Its never-send SysEx list is binding.
2. Only known-good command sequences. Reuse the exact SysEx that `zoomzt2.py`
   implements, or that is documented at https://github.com/thammer/zoom-explorer.
   Do not experiment with undocumented commands unless that experiment is itself
   the planned task and you know what you are doing.
3. One action per script run. A script does a single well-defined thing, and
   prints exactly what it sent and received, so a session can be reconstructed
   afterwards.
4. Fail closed. On any unexpected response: stop, print the state, exit. No
   retries, no fallbacks.
5. **Never unplug the pedal or cut its power while an install, uninstall or
   backup is running.**

## The scripts

* `safe_connect.py <output-dir>` - the session opener. Run it first, every
  session. It connects, records the pedal and firmware identity (any device
  other than an MS-50G+, MS-60B+, MS-70CDR+, MS-80IR+ or MS-200D+ is refused
  before anything else is sent), sends the autosave-OFF command and reads the
  pedal's own ACK: it stops if the pedal reports autosave ON, and if no ACK
  comes it says so, tells you to check the pedal's menu before anything else,
  and exits with code 3. Then it downloads the current patch and prints
  the effects it references so you can check it is stock-only. Autosave OFF is the
  invariant the whole anti-bricking model rests on (SAFETY.md). On an
  MS-200D+ it also tells you to check AUTO SAVE in the menu. With more than one MS Plus
  pedal connected it refuses before it opens any port; `--expect-model MODEL`
  after the output dir refuses any other model, and `--port "<exact port
  name>"` (only together with `--expect-model`) opens the pedal on that port,
  as with `backup_pedal.py`. `--skip-model-check`, given first, lets another
  pedal of the MS Plus family (the G2/G2X FOUR, B2 FOUR, GCE-3 or MS-90LP+)
  go ahead with a warning; read [SAFETY.md](../SAFETY.md) "Installing on an
  untested model" first.
* `backup_pedal.py <output-dir>` - a full backup: every effect file, every patch
  memory slot, `FLST_SEQ.ZT2`. Run it before your first write to any pedal. It is
  resumable, so a run you had to kill just restarts and skips what it already
  downloaded. It refuses before it opens any port when more than one MS Plus
  pedal is connected, since it would back up whichever comes first;
  `--expect-model MODEL` after the output dir also refuses any other model.
  With other MS Plus pedals that have to stay connected, add
  `--port "<exact port name>"` (only together with `--expect-model`) to back
  up the pedal on that port; the refusal lists the port names it found.
* `pedal_diy.py install|uninstall <FILE.ZD2>` - installs or uninstalls one of
  YOUR OWN DIY effects, and nothing else. It is fail-closed: it checks the
  effect's ID, name, filename and icon against a built-in catalog of every
  stock effect on the MS Plus series (`stock_catalog.py`) and refuses anything
  that looks stock or unknown, refuses anything that is not clearly a DIY
  effect, and never writes a patch or a memory slot, so it cannot put a DIY
  effect into the boot patch (one of the two brick paths - SAFETY.md). It
  closes the other one (an interrupted transfer) too: the whole transfer runs
  over a single connection this one process owns, every pedal reply is
  timeout-bounded, any failure cleanly closes the file session before exit, the
  new effect list is validated on the PC (`../tools/flst_check.py`) before any
  write, and every uploaded file is read back and byte-compared. Every upload
  (install, writetest) also requires the file's container envelope to pass the
  invariants every stock effect satisfies: the constant 120 at header offset 4,
  a valid checksum, the MS Plus target bit, sections that tile the file
  exactly to the trailer, the constant-zero header bytes, a group byte that
  is a category of the MS-50G+, MS-60B+, MS-70CDR+, MS-80IR+ or MS-200D+
  (the five models in `../tools/model_groups.py`), and a printable name and
  version. An install also
  requires the companion icon to pass a structural check (the pedal parses
  the icon too). A file that fails any of them is refused before any
  pedal contact; uninstall is exempt, so a bad file can always be removed.
  An upload is also refused when the effect's loaded image is over the
  per-effect load limit (`../tools/load_limit.py`; an image over it freezes
  the pedal when a patch loads it). An install is refused when its filename
  or id collides with a different effect already on the pedal, and when
  less than 100 KB would stay free after the upload (`--free-margin-kb N`,
  given first, changes that margin, never below 32 KB).
  Before a real install or uninstall it asks the pedal which model it is and
  refuses when more than one MS Plus pedal is connected or the device is not
  a known model; `--expect-model MODEL` also refuses any other model, and
  `--port "<exact port name>"` together with it picks one pedal out of
  several (install, uninstall and writetest; `rescue` takes no `--port`,
  so connect only that pedal for it). Then it
  forces autosave OFF and requires the pedal's ACK. Before an upload it then
  checks the file's target bits against that model: `0x0200` must be set
  for an MS-80IR+, `0x0100` for an MS-200D+, `0x0080` for the MS-50G+,
  MS-60B+ and MS-70CDR+, and a model it has no rule for is refused. It also checks the file's group
  number and group name against that model's categories.
  `--skip-model-check`, given first,
  turns the target and group checks into warnings and nothing else (so a
  file whose group is no category of the connected model then uploads with
  a warning; one whose group byte differs from its id's top byte still needs
  the group fix below); read
  [SAFETY.md](../SAFETY.md) "Installing on an untested model" before you use
  it. Before an uninstall it
  reads every saved patch and the current patch (reads only), lists the saved
  patches that use the effect, and refuses while the current patch uses it
  (select a patch without it first); a read that fails or does not decode
  also refuses. That check is tested against `mock_pedal.py` (up to 250
  saved patches, as an MS-200D+ holds), and the refusal has run on an MS-50G+, an
  MS-60B+, an MS-70CDR+ and an MS-80IR+. On an MS-200D+ (firmware 1.20) the
  read of all 250 saved patches has run, with no patch using the effect. It
  always uploads the icon with the effect. Add `--dry-run` to run every check
  without touching the pedal (so an uninstall's dry run does not read the
  patches), or `classify` to see its decision on a file and nothing more.
  Exit codes: 0 done; 2 = refused before anything was written (before any
  pedal contact, or after reads only); 3 =
  failed but pedal verified SAFE (nothing changed); 4 = failed and unverified
  (a TRANSFER UNRESOLVED banner is printed: run `rescue` before anything
  else).
* `pedal_diy.py writetest <FILE.ZD2>` - the effect-list-free write exercise:
  uploads the DIY binary, reads it back byte-compared, deletes it and verifies
  it gone. The effect list is NEVER computed or written - it is read back
  before and after only to prove it unchanged, and a name the list references
  is refused (deleting a listed file would strand its entry). Run this as the
  FIRST hardware exercise after any change to the transfer tools: it validates
  every write primitive an install uses while the one file the pedal's boot
  depends on stays out of reach by construction. Same fail-closed checks and
  exit codes as install.
* `pedal_diy.py rescue [GOOD_FLST_SEQ.ZT2]` - run this if a transfer failed and
  told you to. It closes any open file session (unwedging a mid-transfer pedal)
  and reads the effect list back to check it is intact. If you pass a known-good
  `FLST_SEQ.ZT2` (e.g. from your backup) and add `--write-back`, it rewrites the
  effect list from it through the same guarded, retrying path. Do this before
  any power-cycle: a power-cycle ends the chance to close the session cleanly.
  Staying powered is not proven to save a wedged pedal, so if the rescue
  cannot verify the list, write down the state and ask (SAFETY.md).
* `file_session.py` - the transfer engine `pedal_diy.py` runs on: a
  timeout-guarded, self-aborting implementation of the pedal's SysEx file API.
  Not something you run directly. It exists because a pedal was lost on
  2026-07-17 to an install that hung with no timeout and no clean abort; every
  receive here is bounded and every failure closes the session cleanly. It
  never opens a MIDI port itself (the caller owns the connection).
* `mock_pedal.py` - an in-process fake pedal that speaks the file-API SysEx and
  can inject faults (go dead mid-transfer, drop a reply, report errors, corrupt
  data). Used only by the selftest; never touches MIDI.
* `install_selftest.py` - runs the real engine and the real installer against
  the mock through every failure mode. **Run it after ANY change to
  `file_session.py`, `mock_pedal.py` or `pedal_diy.py`** - the failure behaviour
  of the transfer path must be proven here, off-hardware, before a real pedal
  sees it. `.venv/Scripts/python.exe tools-pedal/install_selftest.py`; exit 0 =
  PASS. It opens no port and is safe to run anywhere. It also writes no line
  into `pedal_diy.log`: the suite redirects the operation log to a throwaway
  file and its last check proves the real one was untouched, so that log only
  ever records what happened to a real pedal. The scenarios that drive
  the real installer with your built gain effect SKIP before your first
  build, and the verdict line says so - build the gain effect and re-run
  for the full suite.
* `zoomzt2_check.py` - checks, offline, that your `zoom-zt2/` clone has the
  three fixes these tools need (pull request 112,
  `patches/zoom-zt2-receive-sysex.patch` and
  `patches/zoom-zt2-group.patch`), and prints how to apply what is
  missing. Run it after cloning zoom-zt2 and after every `git pull` in it;
  it must end with `zoomzt2_check: PASS`.
* `patches/zoom-zt2-receive-sysex.patch` - the second of those fixes: a
  file check skips a MIDI message that is not SysEx instead of crashing on
  it, and fails loudly after 16 messages in a row that are not SysEx (it
  has no timeout: like every zoom-zt2 read, it waits if the pedal sends
  nothing). Apply it with
  `git -C zoom-zt2 apply --ignore-whitespace ../tools-pedal/patches/zoom-zt2-receive-sysex.patch`.
* `patches/zoom-zt2-group.patch` - the third fix: an effect-list entry's
  group is the section it sits in, not the top byte of its id, and a new
  entry is filed by the effect file's header group byte. With it the tools
  read and edit a list that holds an effect whose id's top byte differs
  from its section, and install such a file; without it they refuse both
  before anything is written. Apply it after the other two, with
  `git -C zoom-zt2 apply --ignore-whitespace ../tools-pedal/patches/zoom-zt2-group.patch`.
* `stock_catalog.py` - the generated stock-identity catalog `pedal_diy.py`
  checks against: ids, names, filenames and icon names for the whole MS Plus
  series. Catalog facts only, no effect content. Not something you run.
* `pedal_common.py` - shared safety helpers for the pedal scripts, not something
  you run to do a task. It carries the two pre-flight guards: the which-pedal
  guard (the pedal's MIDI identity reply must name a known model, only one MS
  Plus pedal may be connected unless `--port` names one, and an expected
  model must match), then the
  autosave-off guard: send the autosave-off command, read the pedal's ACK, and
  fail closed unless the pedal itself confirms autosave is off. Run `python
  tools-pedal/pedal_common.py --selftest` to exercise their decision logic
  without a pedal attached.
* `midi_ports.py [--probe]` - lists the MIDI ports and, with `--probe`, opens and
  immediately closes the pedal's port to check that nothing else is holding it. It
  never sends a single byte. Handy for "why won't the pedal connect?": on
  Windows a browser tab with WebMIDI holds the port exclusively, and this tells
  that apart from the pedal simply being unplugged.
* `readback.py <name-on-pedal> <out-path>` - downloads one file off the pedal to
  a path you choose, and refuses to overwrite an existing file so a stale readback
  can never be mistaken for a fresh one. Strictly read-only. This is how you do
  the byte-for-byte readback compare after an install (SAFETY.md), and how you
  confirm an uninstall: the file reads back absent. With more than one MS Plus
  pedal connected it refuses (exit 2) before it opens any port.
