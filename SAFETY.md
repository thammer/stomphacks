# Safety

WARNING: a broken effect saved into a patch can brick your Zoom MS Plus pedal.
No tool has been published that can recover your pedal from that.
Preventing that one thing is the entire strategy on
this page, and none of the rules below are optional.

Everything here exists because of that single fact. The rules are short. Follow
all of them, every session, even when a test will only take a second.

Most of this comes from work on an MS-70CDR+ running firmware 1.20. As far as anyone
knows the boot and patch mechanics are the same across the MS Plus series.

The commands below are run from the repo root; on Windows use
`.venv/Scripts/python.exe` in place of `.venv/bin/python3`. SysEx (MIDI System
Exclusive) bytes are hexadecimal.

## The risk model

On boot, the pedal loads the current patch from patch memory. If that saved
patch uses an effect whose code crashes the pedal's audio processor (the DSP),
the pedal crashes on boot, and then on the next boot, and the one after that.
That is the brick. The pedal can still be started in firmware update mode
instead: hold the leftmost (Add) and rightmost (Menu) buttons while connecting
USB power. Whether the official firmware updater can repair a pedal from
there, and whether a firmware update removes the effect that crashes it, has
not been tested here. The brick reports are zoom-zt2 issues 103 and 109.

Two things prevent it, and both have to hold at all times:

* Autosave OFF. A crashed experiment is then never written to memory, so a
  power-cycle brings back the last saved patch.
* Saved patches contain only official Zoom effects and effects you trust. An
  experimental effect (a build you are still testing) lives in the current,
  unsaved patch and nowhere else. A released effect you trust may be saved
  into patches, but the boot patch (the patch the pedal starts on when it
  powers up) stays stock-only until you have played that effect through.

The good news falls out of the same mechanics. An effect that crashes in the
CURRENT patch is recoverable by design: power-cycle, the pedal comes back on the
last saved patch, and you delete the bad effect. A missing or malformed effect
file is gentler still: the pedal boots and shows the effect as missing
(zoom-zt2 issue 100). It is crashing code in a SAVED patch that bricks by this
route. So one half of the strategy is: keep autosave off, and never let an
experimental effect reach a saved patch.

## An invalid ZD2 file can brick your pedal too

There is a SECOND brick path, and it has nothing to do with patches. It
bricked 2 pedals during my work.

Both times an invalid file was being uploaded: the 4-byte value at offset 4
of its container header, which every stock effect and every valid build sets
to the same constant, was wrong (a build bug, since fixed). Both transfers
hung, and neither pedal booted again after the power-cycle that followed.

Installing or uninstalling an effect writes files to the pedal's internal
storage over a SysEx "file API", and rewrites `FLST_SEQ.ZT2`, the master effect
list the pedal reads FIRST when it boots. A transfer that hangs partway (an
invalid file, a lost MIDI reply, a killed process, an unplugged cable) can
leave a half-written file and an open file-transfer session. The pedal still
enumerates over USB then, but that is not the same as answering commands.

What is known, and what is not:

* Both pedals never booted again after the power-cycle that followed the hang.
* **Whether a pedal can be recovered from there is NOT established.** The first
  time, no recovery was attempted before the power-cycle (the rescue tool
  below did not exist yet). The second time, about 20 minutes of attempts got
  no reply from the pedal, which went from a wedged file session to fully
  hung while it stayed powered.
* Why is NOT proven. The likely reading is that the boot code parses a
  half-written filesystem and hangs before it looks at a patch. But both hung
  transfers carried the same invalid file, so "an interrupted transfer" and
  "an invalid file written to storage" never happened apart, and no
  interrupted transfer of a VALID file has ever harmed a pedal.
* Autosave off does not help, and neither does keeping the effect out of
  every patch: the damage is in the FILE STORAGE.

So the other half of the strategy is:

* **Never unplug the pedal or cut its power while an install, uninstall or
  backup is running.**
* **Never upload a file that fails the container-envelope check.** That check
  now refuses the file from both losses.
* **If a transfer ever hangs, try the rescue BEFORE you power-cycle.** A
  power-cycle ends that attempt. Staying powered is not proven to save the
  pedal, and nothing says waiting helps.

The installer (`pedal_diy.py`, below) does both for you. Its failure
behaviour is tested against a mock pedal (`tools-pedal/install_selftest.py`)
before any real pedal is touched.

## Before anything else, every session

Run the connect script first. It is the session opener, and it does the
safety-critical setup for you:

```
.venv/bin/python3 tools-pedal/safe_connect.py <output-dir>
```

It connects over USB-MIDI, reads and records the pedal's firmware version, and
turns autosave OFF by sending:

```
F0 52 00 6E 64 20 00 64 0F 00 00 00 00 00 F7
                        ^^ 0F selects autosave; the next byte (00) is the flag, 00 = off
```

Then it reads the pedal's reply. The pedal echoes back the value it actually
applied, so the script CONFIRMS autosave is really off rather than assuming the
command worked. If the pedal will not confirm it, the script says so and
exits with code 3, and you
stop and check autosave on the pedal's own menu before doing anything else.
An MS-200D+ (firmware 1.20) confirms this message too, and once this message
was seen to switch its menu's AUTO SAVE from ON to OFF. That is one
observation, so on an MS-200D+ still check that AUTO SAVE is OFF in the
pedal's menu before you put an effect in a patch.

Finally it downloads the current patch and prints the readable strings in it,
the effect names among them. Unless you have changed it since power-on, the
current patch is one of your saved patches. If an experimental effect (a build
you are still testing) shows up there, a saved patch holds it: take it out of
that saved patch before you install a new build of that effect, because the next
boot would run the new build.

Then, still every session:

1. Make a full backup before your first write - every effect, every patch, 
and the effect list itself in FLST_SEQ.ZT2:

   ```
   .venv/bin/python3 tools-pedal/backup_pedal.py <output-dir>
   ```

   Do this at least once per pedal, and again before anything risky. A dated
   backup is cheap; a bricked pedal is not.

2. Note your firmware version (safe_connect.py records it) and then leave it
   alone. The format and ABI knowledge here may be firmware-specific, and a
   firmware update can invalidate it silently.

3. Never save a patch that contains an experimental effect. Audition it in the
   current patch and DO NOT press save on the pedal. This is the rule the whole
   risk model rests on. A released effect you trust is different: you may save
   it into patches, as long as the boot patch stays stock-only until you have
   played the effect through.

4. Give every experimental effect its own identity: its own effect ID from the
   DIY range (see [docs/effect-ids.md](docs/effect-ids.md)), its own filename of
   8 characters or fewer, its own name and its own icon. Never reuse or shadow a
   stock effect's ID, name or filename.

5. One program talks to the pedal at a time. It is a single physical MIDI
   device, and two writers at once is undefined behaviour. (On Windows, a
   browser tab holding the WebMIDI port counts as one, so close it. 
   Sometimes Chrome might hold the MIDI port even after the tab is closed. 
   If you suspect that is the case, restart Chrome).

6. Connect one MS Plus pedal at a time. With two or more connected, the
   session opener, the backup, the installer and `readback.py` refuse before
   they open any port, and the refusal lists the MS Plus port names it
   found. When the other pedals have to stay connected, the backup and the
   installer can name the one to work on with both options:

   ```
   .venv/bin/python3 tools-pedal/backup_pedal.py <output-dir> --port "<exact port name>" --expect-model MS-70CDR+
   .venv/bin/python3 tools-pedal/pedal_diy.py install <FILE.ZD2> --port "<exact port name>" --expect-model MS-70CDR+
   ```

   `--port` without `--expect-model` is refused, and so is a name that is not
   listed exactly once as an MS Plus input and output. After opening that
   port, the tool asks the pedal which model it is before it sends anything
   else, and stops if it is not the model named. Two pedals of the same
   model look alike to that check, so never keep two of one model connected.
   `safe_connect.py`, `readback.py` and `pedal_diy.py rescue` take no
   `--port`: for them, connect only the one pedal. `--port` has been used on
   Linux only. On Windows an MS-200D+ gives its input and output ports
   different names, so `--port` cannot name it there.

## Installing and updating effects

Install and uninstall your own effects with the DIY installer:

```
.venv/bin/python3 tools-pedal/pedal_diy.py install   effects/mygain/build/MYGAIN.ZD2
.venv/bin/python3 tools-pedal/pedal_diy.py uninstall effects/mygain/build/MYGAIN.ZD2
```

Both take the path of your local build file, the uninstall too: it removes the
pedal file of that name. A name that is not a local file is refused before any
pedal contact.

The installer is deliberately narrow, and it is the safe way to install:

* **Only your own effects.** It installs or uninstalls an effect BINARY and
  nothing else. It checks the ID, name, filename and icon against a built-in
  catalog of every stock effect on the MS Plus series, and stops on any
  collision.
* **No patch writes.** It never writes a patch or a memory slot, so it cannot
  put your effect into the boot patch (the first brick path).
* **Checked before upload.** The file must pass the container-envelope check:
  header constants, checksum, target bits, identity bytes and section layout
  have to match what every stock effect satisfies. The companion icon gets a
  structural check too. Uninstall is exempt, so a bad file can always be
  removed.
* **A guarded transfer** (the second brick path). One connection, owned by
  one process. Every pedal reply has a timeout. The new effect list is
  validated on the PC before any write. Every uploaded file is read back and
  compared. Any failure closes the file session before the tool exits.
* **Autosave OFF, confirmed.** Before any real install or uninstall it turns
  autosave off and requires the pedal's own ACK, even if you skipped the
  opener. On an MS-200D+ it also tells you to check AUTO SAVE in the menu,
  because there the menu has followed this message only once.

If it refuses, you are exactly where you started. Read why it refused before
you do anything else. To see the accept-or-refuse decision without touching
the pedal at all, run `pedal_diy.py classify MYGAIN.ZD2`.

If it says the effect list on the pedal does not validate (this can happen
when another installer or editor has written an entry to the list):

* Read the message first. If it names
  `tools-pedal/patches/zoom-zt2-group.patch`, your zoom-zt2 clone does not
  have the group fix: apply that patch, run `tools-pedal/zoomzt2_check.py`,
  and try again. With the fix, a list holding an entry whose id's top byte
  differs from its section is read whole.
* If it says a file name is listed twice: the installer and the list check
  refuse such a list, and the backup stops on it. On one MS-70CDR+ (firmware 1.20) it emptied
  a whole browser column until the list was restored.
* Do not edit that list with zoom-zt2 by hand. Without the group fix it
  reads such a list short and would write the short list back to the pedal,
  and a hand edit skips every check here either way.
* A full backup with `backup_pedal.py` stops with `BACKUP INCOMPLETE` on such
  a list, because it checks its file walk against that same list. It keeps
  the downloaded list file and its wire log.
* No tool in this repository has been checked as a way to recover a pedal in
  that state, so leave the list as it is until you know the cause.

If an install or uninstall ever fails partway, read what the tool prints:

* The pedal was verified SAFE: nothing changed. Fix the cause and retry.
* TRANSFER UNRESOLVED: run `pedal_diy.py rescue` **before anything else**,
  with the pedal still powered and connected (optionally with a known-good
  `FLST_SEQ.ZT2` from a backup of this same pedal, never another model's). It closes the session and checks the
  effect list before you reboot.

Add `--remove FILE.ZD2` to the rescue to also remove that effect and its icon
when the failed transfer left it as an orphan the effect list does not
reference. It refuses anything the list still references (that is what
uninstall is for) and anything that is not one of your own DIY effects. This
option is tested against a mock pedal but not yet on hardware: what recovers
a real wedged pedal is still an open question (see the section above).

Every step below talks to the pedal. Take them one at a time and check the
result before the next one.

1. Always install the icon with the effect. pedal_diy.py does this for you and
   will not install without the companion .ZIC file. The pedal's effect browser
   renders icons, not names, so an effect installed without its icon is a blank
   tile you cannot identify.

2. Read the effect back off the pedal and compare it, byte for byte, against the
   exact build artifact you uploaded:

   ```
   .venv/bin/python3 tools-pedal/readback.py MYGAIN.ZD2 readback/MYGAIN.ZD2
   ```

   The two files must be identical. Compare against the SAME build you uploaded,
   not a fresh rebuild: the container is not byte-reproducible. Two builds of
   identical source differ in about 11 bytes (a randomised toolchain symbol name
   and the CRC that covers it), so a rebuild differs even when the code is the
   same.

3. To replace an effect under a filename that is already on the pedal: UNINSTALL
   FIRST, then install. `pedal_diy.py install` refuses a filename that is
   already on the pedal, before anything is written. Driving zoom-zt2 by hand
   is different: its install skips the binary upload when the file exists,
   re-adds the catalog entry and silently leaves the OLD code running, and
   the readback in step 2 is what catches that. (readback.py reporting the
   file ABSENT is also how you confirm an uninstall actually removed it.)

4. You probably do not need to power-cycle after a FRESH install (a filename
   the pedal has not seen before). On my MS-70CDR+ (firmware 1.20) a freshly
   uploaded effect loaded and ran correctly with no reboot at all. That is a
   single observation, of one effect, on the new-filename path only, so do not
   lean on it: check by ear, and power-cycle if anything looks off. It changes
   nothing about step 3. Replacing a same-named file still needs the uninstall
   first, and whether THAT re-registers without a reboot has not been tested.

5. A build you are still testing: audition it in a scratch patch (current
   temporary patch, not saved to patch memory), and DO NOT SAVE. Saving is the
   brick path (see the risk model), so keep the experiment in the unsaved patch
   only. A released effect you trust may be saved into patches; keep the boot
   patch stock-only until you have played the effect through.

6. Uninstall your experimental effects at the end of the session. The effect
   browser LIVE-PREVIEWS every installed effect you scroll past, so an installed
   effect is running code even when no patch uses it. Only leave effects on the
   pedal that you trust completely.

   Before an uninstall, `pedal_diy.py` reads every saved patch and the current
   patch (reads only, nothing is written). It lists the saved patches that use
   the effect and goes on, because those patches stay as they are. It refuses
   while the CURRENT patch uses the effect, since that effect's code may be
   running: select a saved patch without it first, then uninstall. Do not
   just take the effect out of the current patch without saving: on an
   MS-60B+ a file transfer reset the current patch to its saved state (16
   times out of 16), and the tool does not know which saved patch is
   selected. If the selected patch is in the list it prints, select another
   one first. What the pedal
   does with a saved patch whose effect is gone has not been tested, so
   reinstall the effect before you select one of the listed patches. Any read
   that fails or does not check out also refuses, and nothing is changed. This
   check is proven against a mock pedal and, on 2026-11-15, on an MS-50G+
   (firmware 1.40) with 100 saved patches: it read them and the current patch
   in about two seconds, refused while the current patch used the effect, and
   went through after a stock patch was selected.

## Installing on an untested model

Bytes 12 to 15 of a ZD2 file are a bit field zoom-zt2 calls the target. In
Zoom's own effects, every MS-50G+, MS-60B+ and MS-70CDR+ effect has bit
`0x0080` set, every MS-80IR+ effect has bit `0x0200` set (some of them
have `0x0080` as well), and every MS-200D+ effect has bit `0x0100` set and
neither of the other two. The builder sets the target from the manifest's
`"model"` line, and a `"target"` line can change it as long as the model's
own bit stays set: `"model": "ms-80ir+", "target": "0x0200"` builds a file
only an MS-80IR+ takes (docs/building-effects.md).

Before any upload, `pedal_diy.py` checks the target three ways:

1. the file must have bit `0x0080`, `0x0200` or `0x0100` set;
2. once the pedal has said which model it is, and before the pedal is put
   into PC mode, the file must have that model's own bit: `0x0200` on an
   MS-80IR+, `0x0100` on an MS-200D+, `0x0080` on the MS-50G+, MS-60B+ and
   MS-70CDR+. In the same
   step, the file's group byte (offset 95) must be a category that model
   has, and its group name (offset 111) must be that model's name for it:
   group 9 is SFX on an MS-60B+ but REVERB on the MS-50G+ and MS-70CDR+,
   and group 6 is TOOL on an MS-80IR+ and an MS-200D+ but MODULATION on the
   other three. The table is the
   builder's, taken from each model's stock files. This is what lets one
   file serve several pedals safely: it goes on every model where its
   group means the same thing, and nowhere else;
3. a model the installer has no rule for is refused.

A rule is not a test. The MS-200D+ rule, taken from its stock files, has
been tested with one file: this installer installed, read back and
uninstalled the TOOL example `XXGAIN2D` on an MS-200D+ (firmware 1.20),
and read all 250 saved patches before the uninstall. It has not installed
a file in any other group there.

Why check 2 exists: in one test, a file built for the MS-70CDR+ (target
`0x0090`) installed on an MS-80IR+ and read back unchanged, but in a patch
it showed as ON with every parameter at 0 and no name on the screen. The
build that then worked on that pedal had both a different target and a
different group name, so which of the two mattered is not known. No pedal
is known to have been damaged by a wrong target; the check is there because a file built
for another model is a mistake worth stopping before it reaches the pedal.
The group half of check 2 has run on an MS-60B+ (firmware 1.20, 2026-11-27):
a dry run of installing the MS-70CDR+ gain build was refused because its
group 7 means PITCH SHIFT there, an install with `--expect-model MS-70CDR+`
was refused at the identity check, both with nothing sent, and the MS-60B+
build then installed and read back byte-identical.

If you know what you are doing, for example you are trying an effect on a
model nobody has tested these tools on yet, you can give
`--skip-model-check`. It leaves check 1 out without a word, and turns checks
2 and 3 into a printed warning that names the flag. One part of check 2
stays on: a group the connected model does not have is still refused. The
effect list files an effect under its group, so such an install would add a
new section to the pedal's list, and an uninstall leaves that section
behind, empty. The flag comes first, before the command:

```
.venv/bin/python3 tools-pedal/pedal_diy.py --skip-model-check install   MYGAIN.ZD2
.venv/bin/python3 tools-pedal/pedal_diy.py --skip-model-check writetest MYGAIN.ZD2
```

It works with `install` and `writetest` only, and is refused anywhere else
in the command line. It is off unless you type it, the tool prints that it
is on, and it writes it to the log. It changes nothing else: the header
constant, the checksum, the section layout, the icon check, the free-space
and load-limit checks, the autosave-OFF confirmation and every timeout stay
on.

The session opener refuses every pedal but the MS-50G+, MS-60B+, MS-70CDR+,
MS-80IR+ and MS-200D+. To open another pedal of the same family (the
G2/G2X FOUR, B2 FOUR, GCE-3 or MS-90LP+), give it the same flag first:

```
.venv/bin/python3 tools-pedal/safe_connect.py --skip-model-check <output-dir>
```

It then prints a warning and goes on. These tools have not been used on
those pedals, and what the autosave-OFF message does on them is not known,
so check AUTO SAVE in the pedal's own menu before you put an effect in a
patch. Any other device is still refused.

What you take on when you use it: on a model these tools have not been used
on, the load limit and the free-space margin the installer checks against
were measured on other models, so they may be wrong for yours. Keep every
rule above: never save a patch that uses an effect you have not played
through, keep the boot patch stock-only, and uninstall the effect at the end
of the session.

## Your kernel must never emit garbage

This one is not hypothetical: it cost a few dead audio engines to learn, and
it bites even a plain gain effect.

The pedal instantiates and runs an effect the moment you scroll onto it in the
effect browser (the live preview in step 6 of "Installing and updating
effects"), so a freshly instantiated
effect runs BEFORE its parameters and coefficients are necessarily real. Pass those uninitialised
values straight through and you put an infinity or a NaN (not-a-number) on the
audio bus; the firmware's float state then latches silent until you
power-cycle. So your kernel does two things, without exception:

* It fails closed. Until it has confirmed its own state is initialised, it
  writes silence rather than computing with garbage coefficients or forwarding
  whatever the transitional bus happens to hold. That is what the guard
  prologue at the top of the kernel is for: no init, no processing, just
  silence.
* It clamps every sample it writes. Then a bad computation still cannot put an
  infinity or a NaN on the bus; the worst it can produce is a clamped, finite
  sample.

Your kernel processes the effect bus and nothing else. Other buffers exist on
the pedal, and some of them are live firmware state, but a gain effect does not
touch them. Their rules come with the more complex effects that do, and this
page does not cover them. How the kernel is called (the calling convention
the guard prologue sits inside) is in [docs/zd2-abi.md](docs/zd2-abi.md).

## If the pedal misbehaves

1. Stop. Do not retry the last command, and do not power-cycle by reflex.
2. Write down the exact state: what you sent, what the display shows, and
   whether USB-MIDI still responds.
3. If the pedal is still running: uninstall the experimental effect, confirm the
   current patch is stock-only, and only then power-cycle.
4. If the pedal is frozen: because autosave is off and you never saved the
   experiment, a power-cycle is safe by design. The pedal boots back to the
   last saved patch, which is stock. Do step 2 first anyway. If it froze
   while a file transfer was running, point 6 applies instead.
5. If you broke the rules and a crashing effect might actually
   be in a SAVED patch, DO NOT POWER-CYCLE. While the pedal is still up, remove
   the effect from that patch, delete the file, and save a clean, stock-only
   patch over the slot. Power-cycling in that state is the brick trigger.
6. If a FILE TRANSFER (install, uninstall, or backup) hung or was killed
   partway - the pedal may be wedged inside an open file-transfer session with
   its storage mid-write - run `tools-pedal/pedal_diy.py rescue` BEFORE you
   power-cycle. This is the second brick path above. A power-cycle ends the
   chance to close the session cleanly, so the rescue (it sends the
   file-session close and verifies the effect list) comes first, and you
   reboot only once the effect list reads back intact. If the rescue cannot
   verify it, there is no known next step: nothing says a power-cycle is
   safe, and nothing says waiting helps. Write down the state, and ask (see
   below). Point 5 is a different case and its rule stands: there the pedal
   is up and responsive, and there is a repair to make before any reboot.

On ANY unexpected reply, stop and work out what happened before you send another
command. Do not keep poking to see what the pedal does next. A wrong reflex
after a partial failure is how a recoverable state becomes a brick. When in
doubt, leave the pedal on and think.

Please pass on the information about what happened and your theory about why
it happened to me, either as a github issue at
https://github.com/thammer/stomphacks/issues,
or by email to h@mmer.no

## SysEx you must never send

From the MS Plus SysEx notes at https://github.com/thammer/zoom-explorer and
zoom-zt2 issue 17:

| Message | What it does |
|---|---|
| 5B | Factory reset. Wipes all user patches. |
| 64 20 00 64 09 with values > 0x0A | Slot move/swap out of range. Freezes the pedal. |
| 64 05 | Effect cycling. Crashes the pedal unless the current patch is empty. |
| 60 xx | The file access API. Show caution. |

Stick to the exact sequences the tools already implement. Do not experiment
blindly with longer or unknown messages. That is how people brick pedals.

## Useful links

* [README.md](README.md) - what this project is and where to start
* [tools-pedal/README.md](tools-pedal/README.md) - the scripts that talk to the pedal
* [docs/effect-ids.md](docs/effect-ids.md) - picking a DIY effect ID that will not collide
* [docs/zd2-abi.md](docs/zd2-abi.md) - how your kernel is called
* [docs/ip-and-licensing.md](docs/ip-and-licensing.md) - what you may and may not share
* https://github.com/mungewell/zoom-zt2/issues - the brick reports, and the DIY effect thread (issue 93)
* https://github.com/thammer/zoom-explorer - the SysEx reference
