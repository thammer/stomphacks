"""model_groups.py - the effect groups of each MS Plus model.

The group byte at offset 95 (0x5F, just before the id) says which browser
category an effect sits in; the id's top byte equals it by Zoom's convention,
but the pedal places the effect by the byte at 95, and these tools accept a
file where the two differ.
The group name at offset 111 goes with it. Each
model numbers its own categories, so a file serves several models only
when its group byte and name agree on each of them.

Shared by the builder (zd2_from_scratch.py, which writes these fields) and
the installer (tools-pedal/pedal_diy.py, which checks them against the
connected pedal), so the two can never disagree. Standard library only, on
purpose: the installer imports it without the builder's dependencies.
"""

# Effect groups: the group byte at offset 95 (by convention also the id's
# top byte), and the group name string the container
# carries at offset 111. Both depend on the pedal model: each model numbers
# its own categories (docs/effect-ids.md has the full table), and the
# string here is the one every stock file of that model carries for that
# group. A group the model does not have is refused, never guessed.
MODEL_GROUP_NAMES = {
    # the MS-50G+ and the MS-70CDR+ share one table, so one file serves
    # both. No stock MS-70CDR+ effect uses DRIVE (3) or PREAMP (4); the
    # pedal still takes both, and its effect browser shows a column for
    # the group once an effect in it is installed
    "ms-50g+":   {1: "DYNAMICS", 2: "FILTER", 3: "DRIVE", 4: "PREAMP",
                  6: "MODULATION", 7: "SFX", 8: "DELAY", 9: "REVERB"},
    "ms-70cdr+": {1: "DYNAMICS", 2: "FILTER", 3: "DRIVE", 4: "PREAMP",
                  6: "MODULATION", 7: "SFX", 8: "DELAY", 9: "REVERB"},
    "ms-80ir+":  {4: "AMP", 6: "TOOL", 8: "DELAY", 15: "AMBIENCE"},
    # the bass pedal numbers its categories differently from 7 on
    "ms-60b+":   {1: "DYNAMICS", 2: "FILTER", 3: "DRIVE", 4: "PREAMP",
                  5: "BASS AMP", 6: "MODULATION", 7: "PITCH SHIFT",
                  8: "SYNTH", 9: "SFX", 10: "DELAY", 11: "REVERB"},
    # the drive pedal's six groups. Its stock files also put six files,
    # CMNDRV0 to CMNDRV5, in group 29 (DRIVE); other stock effects appear
    # to name them by id. It is left out here, so a build for group 29 is
    # refused
    "ms-200d+":  {1: "BOOSTER", 2: "OVERDRIVE", 3: "DISTORTION", 4: "FUZZ",
                  5: "PREAMP", 6: "TOOL"},
}
