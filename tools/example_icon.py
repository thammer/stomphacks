#!/usr/bin/env python3
"""Draw the two icon frames of the gain-icon example as plain PBM files.

    python3 tools/example_icon.py [OUTDIR]

writes frame_small.pbm (72x97, the browser tile) and frame_large.pbm
(102x128, the edit view) into OUTDIR (default: effects/gain-icon). That
example's manifest lists the two files in "icon_frames"; the builder reads
them, and nothing runs this script at build time. Pure Python, no imaging
library, so the files come out the same on every machine. It writes only
those two files.

The design is a dark pedal, which is why the manifest also says
"icon_invert": true: a black body to the frame edge, with white furniture.
The furniture sits where Zoom's own icons put theirs: a dot at the top, a
row of four knobs (the pedal draws its own live knobs over this band in
the edit view), the name, a picture, and a footswitch. The pixels outside
the rounded corners stay white.

PBM ("P1") is a text image format: a header, then one 0 or 1 per pixel,
1 = black. Any image editor that opens PBM can change these files; PNG
works in "icon_frames" too.
"""
import pathlib
import sys

DEFAULT_OUT = (pathlib.Path(__file__).resolve().parent.parent
               / "effects" / "gain-icon")

# 5x7 letters for the name, scaled up per frame
FONT = {
    "G": [".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".###."],
    "A": [".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"],
    "I": [".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."],
    "N": ["#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"],
}

# per frame: size, corner radius, the top dot (centre, diameter), the knob
# row (centres, outer diameter, ring width, disc diameter, notch width), the
# name (scale, top), the level bars (width, gap, heights, bottom) and the
# footswitch (centre, two rings of (diameter, width))
FRAMES = {
    "frame_small.pbm": dict(
        size=(72, 97), radius=6, dot=((35, 9), 9),
        knobs=((11, 27, 43, 59), 25, 15, 1, 11, 1),
        name=(2, 36), bars=(6, 3, (4, 8, 12, 16, 20), 76),
        foot=((35.5, 85), ((13, 1), (9, 1)))),
    "frame_large.pbm": dict(
        size=(102, 128), radius=8, dot=((50.5, 11.5), 10),
        knobs=((16, 39, 62, 85), 33, 21, 2, 15, 3),
        name=(3, 47), bars=(9, 4, (6, 11, 16, 21, 26), 100),
        foot=((52, 112), ((23, 2), (15, 2)))),
}


def draw(spec):
    w, h = spec["size"]
    ink = [[1] * w for _ in range(h)]       # 1 = black: the dark body

    def put(x, y, v):
        if 0 <= x < w and 0 <= y < h:
            ink[y][x] = v

    def inside(x, y, cx, cy, d):
        return (x - cx) ** 2 + (y - cy) ** 2 <= (d / 2) ** 2

    def disc(cx, cy, d, v):
        for y in range(h):
            for x in range(w):
                if inside(x, y, cx, cy, d):
                    ink[y][x] = v

    def ring(cx, cy, d, width, v):
        for y in range(h):
            for x in range(w):
                if (inside(x, y, cx, cy, d)
                        and not inside(x, y, cx, cy, d - 2 * width)):
                    ink[y][x] = v

    # white outside the rounded corners
    r = spec["radius"]
    for cy, cx in ((r, r), (r, w - 1 - r), (h - 1 - r, r),
                   (h - 1 - r, w - 1 - r)):
        for y in range(h):
            for x in range(w):
                corner_x = x < r if cx == r else x > w - 1 - r
                corner_y = y < r if cy == r else y > h - 1 - r
                if corner_x and corner_y and not inside(x, y, cx, cy, 2 * r):
                    ink[y][x] = 0

    (dx, dy), dd = spec["dot"]
    disc(dx, dy, dd, 0)

    xs, ky, outer, rw, inner, notch = spec["knobs"]
    for kx in xs:
        ring(kx, ky, outer, rw, 0)
        disc(kx, ky, inner, 0)
        top = ky - inner // 2
        for x in range(kx - notch // 2, kx - notch // 2 + notch):
            for y in range(top, ky + 1):
                put(x, y, 1)

    scale, ny = spec["name"]
    text = "GAIN"
    gap = scale
    tw = len(text) * 5 * scale + (len(text) - 1) * gap
    x0 = (w - tw) // 2
    for i, ch in enumerate(text):
        gx = x0 + i * (5 * scale + gap)
        for row, bits in enumerate(FONT[ch]):
            for col, b in enumerate(bits):
                if b == "#":
                    for yy in range(scale):
                        for xx in range(scale):
                            put(gx + col * scale + xx, ny + row * scale + yy, 0)

    bw, bgap, heights, bottom = spec["bars"]
    total = len(heights) * bw + (len(heights) - 1) * bgap
    bx = (w - total) // 2
    for i, bh in enumerate(heights):
        for y in range(bottom - bh + 1, bottom + 1):
            for x in range(bx + i * (bw + bgap), bx + i * (bw + bgap) + bw):
                put(x, y, 0)

    (fx, fy), rings = spec["foot"]
    for d, width in rings:
        ring(fx, fy, d, width, 0)
    return ink


def pbm(ink, name):
    h, w = len(ink), len(ink[0])
    lines = ["P1", f"# {name}: the gain-icon example's icon, drawn by "
             "tools/example_icon.py (MIT)", f"{w} {h}"]
    lines += [" ".join(str(v) for v in row) for row in ink]
    return "\n".join(lines) + "\n"


def main():
    if len(sys.argv) > 2:
        sys.exit("usage: example_icon.py [OUTDIR]")
    outdir = pathlib.Path(sys.argv[1]) if len(sys.argv) == 2 else DEFAULT_OUT
    if not outdir.is_dir():
        sys.exit(f"example_icon: no such folder: {outdir}")
    for name, spec in FRAMES.items():
        out = outdir / name
        out.write_text(pbm(draw(spec), name), encoding="ascii")
        print(f"wrote {out}")


if __name__ == "__main__":
    main()
