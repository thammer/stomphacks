# Before you share an effect

These came up while effects from other people were made ready for
sym.bios.is: things an author can settle alone, and that are easy at the
start and hard later. The licensing side of a release is in "Before you
release an effect" in [ip-and-licensing.md](ip-and-licensing.md).

## Before the first release

### Build for all five pedals

Build for all five pedals from the start, even if you own only one of them.
One manifest does it, with a `models` list: see "One build file for several
models" in [building-effects.md](building-effects.md). Say in your README
which pedals you have tested on, and with which firmware.

### Leave room for the next version

You can add a knob in a later version and keep the same ID, so that saved
patches still work:

* Put the new knob last. A saved patch stores values by position, so a knob
  added in the middle moves all the ones after it.
* Pick a default that sounds exactly like the old version. That is what old
  patches will load with.
* Don't raise the declared DSP load. A patch that was nearly full may not
  load otherwise.

The exception is an effect with the ON/OFF footswitch parameter. That one
has to be last, so you can't add a knob after it. If you want a footswitch
mode, decide on your knobs before the first release.

### Choose mono or stereo early

Decide early whether your effect is mono or stereo. If you add left and
right together, a stereo effect earlier in the chain becomes mono. Stereo
can need twice the state and twice the delay memory, and that is hard to
find room for later. Where the two channels are in the audio buffer: "The
audio call" in [zd2-abi.md](zd2-abi.md).

When you make an effect stereo, sort what it keeps between samples into two
kinds:

* **What decides how the effect behaves** should be computed once and used
  for both sides. Examples: a compressor's level reading, the smoothed knob
  values, an LFO, a random modulation. If each side had its own copy, left
  and right would end up compressed or modulated differently, and the sound
  would drift from side to side.
* **What holds the audio itself** needs one copy per side. Examples: a
  filter's memory, a delay line. If both sides shared them, left and right
  would be mixed together, which is mono again.

If your effect is mono on purpose, say so in the description.

## Testing

### Alone first, then in a chain

Test your effect alone in the patch first. Other effects can hide what
yours does: with a limiter after it, turning your level down can make the
sound louder. Then test it among others, with a stock delay or reverb after
it too.

### A footswitch mode: notes, not a steady tone

If your effect has a footswitch mode, test both settings with your foot, and
play notes rather than a steady tone. An effect that repeats or freezes the
sound is hard to hear on a steady tone.

Turning the ON/OFF parameter to UNLATCH switches the effect off, and LATCH
switches it on, as the pedal's screen shows it. So if UNLATCH is the
default, the effect is off when you load it, until you hold the switch
down. This was seen on all five pedals. The current patch, as the pedal
sends it over USB, still has the effect's on bit set, so a tool that reads
the patch sees the effect as on.

### The DSP load

The pedal doesn't measure your effect. It trusts the DSP load you declare,
so a patch that loads without PROCESS OVERFLOW doesn't prove the number is
right. To test it, fill the rest of the patch with stock effects until there
is no room for more, set your knobs to their heaviest, and play for five
minutes. Listen for dropouts and crackle.

### What you leave in the delay memory

If your effect uses the delay memory, the fault may show up in another
effect. Run your kernel on the computer with quiet noise as input, then go
through the delay memory and look for values that are NaN, infinite or very
large. There should be none. Rule 6 of "The instance[3] buffer" in
[zd2-abi.md](zd2-abi.md) says what to store there.

## Hosting on sym.bios.is

If you'd like your effect on sym.bios.is, please check these first:

1. There is a LICENSE file with your name in it. MIT, BSD, Apache and GPL
   all work. A licence that forbids commercial use does not.
2. The IDs and file names are from your own block
   ([effect-ids.md](effect-ids.md)).
3. One manifest builds all the models, and your README says which ones you
   have tested.
4. You have looked at the icon in both places on the pedal ("A custom icon"
   in [building-effects.md](building-effects.md)).
5. No product or brand names in the effect name, file name or icon. "In the
   style of" is fine in the description.
6. Each knob's explanation is at most 200 characters, and the effect's
   description at most 1200 ("Text lengths for hosting" in
   [building-effects.md](building-effects.md)).
7. If you'd like links shown with your effect on sym.bios.is, publish them
   yourself, in your repository's README or on another page you control: a
   support link (Ko-fi, Patreon or similar), your website, and your YouTube,
   Instagram, Bandcamp, SoundCloud, Bluesky or X page.