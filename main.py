#!/usr/bin/env python3
"""Cutest Cat Photo Contest — entry program.

Draws one kitten illustration with pure Python 3.13 standard library and
writes it to /output/entry.png. No network, no files besides this script,
fully deterministic: the same run always writes byte-identical output.

The picture is a hand-built vector illustration, rendered at 2x and
downsampled for smooth edges. Three compositions are implemented
(sunbeam nap, big-eyes portrait, peekaboo box) and critiqued against the
judge's brief — cuteness first, then charm of the moment, picture quality,
originality, warmth — and the strongest one is the default. Pick another
with --comp A|B|C for comparison.

Gate the program enforces before writing: a whole PNG, at most 1 MiB and
1024 by 1024 pixels.
"""

import argparse
import hashlib
import math
import os
import struct
import sys
import zlib

SIZE = 1024            # output pixels per side
SS = 2                 # supersample factor for smooth edges
W = SIZE * SS          # render buffer pixels per side
MAX_BYTES = 1_048_576
OUTPUT_PATH = "/output/entry.png"


# ---------------------------------------------------------------- rasterizer

class Canvas:
    """An RGB canvas drawn at 2x, downsampled to SIZE on encode."""

    def __init__(self):
        self.buf = bytearray(W * W * 3)
        self.fill((255, 255, 255))

    def fill(self, color):
        r, g, b = color
        row = bytes((r, g, b)) * W
        for y in range(W):
            self.buf[y * W * 3:(y + 1) * W * 3] = row

    def _set(self, x, y, color, alpha):
        if x < 0 or y < 0 or x >= W or y >= W:
            return
        i = (y * W + x) * 3
        buf = self.buf
        if alpha >= 1.0:
            buf[i], buf[i + 1], buf[i + 2] = color
        else:
            inv = 1.0 - alpha
            buf[i] = int(color[0] * alpha + buf[i] * inv)
            buf[i + 1] = int(color[1] * alpha + buf[i + 1] * inv)
            buf[i + 2] = int(color[2] * alpha + buf[i + 2] * inv)

    def ellipse(self, cx, cy, rx, ry, color, alpha=1.0):
        """Filled axis-aligned ellipse, centre/radii in output pixels."""
        cx, cy, rx, ry = cx * SS, cy * SS, rx * SS, ry * SS
        x0 = max(0, int(cx - rx) - 1)
        x1 = min(W - 1, int(cx + rx) + 1)
        y0 = max(0, int(cy - ry) - 1)
        y1 = min(W - 1, int(cy + ry) + 1)
        for y in range(y0, y1 + 1):
            dy = (y - cy) / ry
            dx = math.sqrt(max(0.0, 1.0 - dy * dy)) * rx
            xa = int(cx - dx)
            xb = int(cx + dx)
            for x in range(max(x0, xa), min(x1, xb) + 1):
                self._set(x, y, color, alpha)

    def circle(self, cx, cy, r, color, alpha=1.0):
        self.ellipse(cx, cy, r, r, color, alpha)

    def soft_ellipse(self, cx, cy, rx, ry, color, alpha=0.25, steps=6):
        """A blurred-looking ellipse: concentric shells, fading outward."""
        for i in range(steps, 0, -1):
            f = i / steps
            self.ellipse(cx, cy, rx * f, ry * f, color,
                         alpha * (1.0 - f * 0.55) / steps * 2.2)

    def polygon(self, pts, color, alpha=1.0):
        """Filled polygon, points in output pixels."""
        pts = [(x * SS, y * SS) for x, y in pts]
        ys = [p[1] for p in pts]
        y0 = max(0, int(min(ys)))
        y1 = min(W - 1, int(max(ys)) + 1)
        n = len(pts)
        for y in range(y0, y1 + 1):
            xs = []
            for i in range(n):
                x1, y1p = pts[i]
                x2, y2p = pts[(i + 1) % n]
                if (y1p <= y < y2p) or (y2p <= y < y1p):
                    t = (y - y1p) / (y2p - y1p)
                    xs.append(x1 + t * (x2 - x1))
            xs.sort()
            for j in range(0, len(xs) - 1, 2):
                for x in range(max(0, int(xs[j])), min(W - 1, int(xs[j + 1])) + 1):
                    self._set(x, y, color, alpha)

    def capsule(self, x1, y1, x2, y2, r, color, alpha=1.0):
        """Thick line with round caps, in output pixels."""
        length = math.hypot(x2 - x1, y2 - y1)
        steps = max(2, int(length * SS / max(1.0, r * SS * 0.5)))
        for i in range(steps + 1):
            t = i / steps
            self.circle(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, r, color, alpha)

    def arc(self, cx, cy, r, a0, a1, color, thick=1.0, alpha=1.0):
        """Arc stroke (angles in radians), in output pixels."""
        span = abs(a1 - a0)
        steps = max(8, int(span * r * SS / 4))
        prev = None
        for i in range(steps + 1):
            a = a0 + (a1 - a0) * i / steps
            x = cx + r * math.cos(a)
            y = cy + r * math.sin(a)
            if prev is not None:
                self.capsule(prev[0], prev[1], x, y, thick, color, alpha)
            prev = (x, y)

    def vgrad(self, top, bottom):
        """Vertical gradient background, top colour to bottom colour."""
        for y in range(W):
            t = y / (W - 1)
            c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
            i = y * W * 3
            self.buf[i:(i + W * 3)] = bytes(c) * W

    def radial_glow(self, cx, cy, radius, color, alpha=0.35, steps=10):
        for i in range(steps, 0, -1):
            f = i / steps
            self.circle(cx, cy, radius * f, color,
                        alpha * (1.0 - f) / steps * 3.0)

    def png_bytes(self):
        """Downsample 2x (box average) and encode as PNG, stdlib only."""
        raw = bytearray()
        for y in range(SIZE):
            raw.append(0)  # filter: none
            for x in range(SIZE):
                for ch in range(3):
                    s = 0
                    for dy in range(SS):
                        base = ((y * SS + dy) * W + x * SS) * 3 + ch
                        for dx in range(SS):
                            s += self.buf[base + dx * 3]
                    raw.append(s // (SS * SS))

        def chunk(tag, data):
            out = struct.pack(">I", len(data)) + tag + data
            out += struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
            return out

        ihdr = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n"
        png += chunk(b"IHDR", ihdr)
        png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        png += chunk(b"IEND", b"")
        return png

# ---------------------------------------------------------------- cat parts

GINGER = (232, 148, 80)
GINGER_DARK = (198, 110, 52)
CREAM = (250, 232, 200)
PINK = (244, 164, 170)
PINK_DARK = (228, 120, 130)
DARK = (58, 42, 34)
WHITE = (255, 255, 255)


def ear(c, tip_x, tip_y, base_cx, base_cy, s, fur, inner=True):
    """One triangular ear: tip, base centre, size s (head scale)."""
    w = s * 0.34
    # base corners, fanned a little around the base centre
    bx1, by1 = base_cx - w, base_cy + s * 0.10
    bx2, by2 = base_cx + w, base_cy + s * 0.10
    # a slightly curved triangle: tip, mid-bulge points, base corners
    mx, my = (tip_x + base_cx) / 2, (tip_y + base_cy) / 2
    c.polygon([(tip_x, tip_y), (mx + w * 0.45, my + s * 0.06),
               (bx2, by2), (bx1, by1),
               (mx - w * 0.45, my + s * 0.06)], fur)
    if inner:
        # inner ear: a smaller triangle inset well inside the outer ear,
        # tip only ~55% of the way to the outer tip so no pink pokes out
        tix = base_cx + (tip_x - base_cx) * 0.55
        tiy = base_cy + (tip_y - base_cy) * 0.55
        c.polygon([(tix, tiy),
                   (base_cx + w * 0.42, base_cy + s * 0.06),
                   (base_cx - w * 0.42, base_cy + s * 0.06)], PINK)


def eye(c, cx, cy, r, iris):
    """One huge glossy eye: dark rim, coloured iris, pupil, highlights."""
    c.circle(cx, cy, r * 1.12, DARK)
    c.circle(cx, cy, r, iris)
    c.circle(cx, cy - r * 0.08, r * 0.55, (28, 20, 16))
    c.circle(cx - r * 0.32, cy - r * 0.38, r * 0.30, WHITE)
    c.circle(cx + r * 0.30, cy + r * 0.30, r * 0.14, WHITE)


def kitten_face(c, cx, cy, s, fur=GINGER, fur_dark=GINGER_DARK,
                iris=(176, 118, 34), bow=None, flop_left=False):
    """A big chubby kitten face, s = head half-width in output pixels."""
    # ears (behind the head) — tall and upright so the silhouette reads
    # "kitten" at a glance, not a round blob
    if flop_left:
        ear(c, cx - s * 1.05, cy - s * 0.55, cx - s * 0.62, cy - s * 0.55,
            s, fur)
    else:
        ear(c, cx - s * 0.80, cy - s * 1.06, cx - s * 0.55, cy - s * 0.55,
            s, fur)
    ear(c, cx + s * 0.80, cy - s * 1.06, cx + s * 0.55, cy - s * 0.55,
        s, fur)
    # head + chubby cheeks
    c.ellipse(cx, cy, s, s * 0.92, fur)
    c.ellipse(cx - s * 0.62, cy + s * 0.34, s * 0.42, s * 0.36, fur)
    c.ellipse(cx + s * 0.62, cy + s * 0.34, s * 0.42, s * 0.36, fur)
    c.ellipse(cx, cy + s * 0.52, s * 0.52, s * 0.30, CREAM, alpha=0.85)
    # flopped ear: drawn over the head edge, drooping down the side so the
    # flop is unmistakable (the behind-head ear alone gets swallowed).
    # It hangs OUTSIDE the head silhouette, with a darker outline so the
    # cream fur reads as an ear instead of blending into the head.
    if flop_left:
        ex, ey = cx - s * 1.02, cy - s * 0.30
        c.polygon([(ex - s * 0.16, ey - s * 0.34), (ex + s * 0.18, ey - s * 0.28),
                   (ex + s * 0.12, ey + s * 0.36), (ex - s * 0.20, ey + s * 0.30)],
                  fur_dark)
        c.polygon([(ex - s * 0.11, ey - s * 0.26), (ex + s * 0.13, ey - s * 0.21),
                   (ex + s * 0.08, ey + s * 0.28), (ex - s * 0.14, ey + s * 0.23)],
                  fur)
        c.polygon([(ex - s * 0.05, ey - s * 0.14), (ex + s * 0.06, ey - s * 0.11),
                   (ex + s * 0.03, ey + s * 0.16), (ex - s * 0.06, ey + s * 0.13)],
                  PINK)
    # forehead stripes
    for dx, tilt in ((-0.28, -0.25), (0.0, 0.0), (0.28, 0.25)):
        c.capsule(cx + dx * s, cy - s * 0.74, cx + dx * s + tilt * s,
                  cy - s * 0.56, s * 0.030, fur_dark, alpha=0.42)
    # cheek stripes
    c.capsule(cx - s * 0.80, cy - s * 0.05, cx - s * 0.58, cy + s * 0.02,
              s * 0.032, fur_dark, alpha=0.32)
    c.capsule(cx + s * 0.80, cy - s * 0.05, cx + s * 0.58, cy + s * 0.02,
              s * 0.032, fur_dark, alpha=0.32)
    # eyes — huge, set wide and low for maximum kitten
    er = s * 0.21
    eye(c, cx - s * 0.38, cy - s * 0.08, er, iris)
    eye(c, cx + s * 0.38, cy - s * 0.08, er, iris)
    # blush
    c.soft_ellipse(cx - s * 0.62, cy + s * 0.30, s * 0.20, s * 0.12,
                   PINK, alpha=0.55)
    c.soft_ellipse(cx + s * 0.62, cy + s * 0.30, s * 0.20, s * 0.12,
                   PINK, alpha=0.55)
    # nose: tiny pink triangle, then a little w-mouth
    c.polygon([(cx - s * 0.09, cy + s * 0.22), (cx + s * 0.09, cy + s * 0.22),
               (cx, cy + s * 0.34)], PINK_DARK)
    c.arc(cx - s * 0.075, cy + s * 0.34, s * 0.075, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.022)
    c.arc(cx + s * 0.075, cy + s * 0.34, s * 0.075, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.022)
    # whiskers — short, soft, never crossing the whole face
    for side in (-1, 1):
        for k, dy in enumerate((-0.02, 0.10, 0.22)):
            c.capsule(cx + side * s * 0.55, cy + s * (0.22 + dy),
                      cx + side * s * 0.95, cy + s * (0.12 + dy + k * 0.05),
                      s * 0.010, WHITE, alpha=0.6)
    # optional bow
    if bow:
        bx, by, bs = bow
        c.polygon([(bx, by), (bx - bs, by - bs * 0.7), (bx - bs, by + bs * 0.7)],
                  (214, 74, 92))
        c.polygon([(bx, by), (bx + bs, by - bs * 0.7), (bx + bs, by + bs * 0.7)],
                  (214, 74, 92))
        c.circle(bx, by, bs * 0.32, (178, 52, 70))


# ---------------------------------------------------------------- compositions

def draw_bokeh(c, spots):
    for x, y, r, color, a in spots:
        c.soft_ellipse(x, y, r, r, color, alpha=a, steps=5)


def comp_b():
    """B — Big-eyes portrait: ginger kitten face fills the frame, huge amber
    eyes, little red bow, soft sage background with bokeh. The cutest cat,
    nothing else competing with it."""
    c = Canvas()
    c.vgrad((178, 214, 178), (138, 186, 150))
    c.radial_glow(512, 470, 460, (255, 244, 214), alpha=0.5)
    draw_bokeh(c, [
        (150, 160, 46, WHITE, 0.20), (880, 130, 60, WHITE, 0.16),
        (920, 830, 52, WHITE, 0.18), (110, 840, 40, WHITE, 0.16),
        (830, 250, 26, (255, 240, 190), 0.25), (210, 330, 22, WHITE, 0.20),
        (700, 900, 30, WHITE, 0.14), (330, 90, 24, WHITE, 0.18),
    ])
    kitten_face(c, 512, 500, 330, bow=(810, 315, 44))
    return c


def comp_a():
    """A — Sunbeam nap: ginger kitten curled asleep in a golden sunbeam on
    a cream rug, eyes closed in a happy curve, tail wrapped around, paws
    tucked. Warmth and charm of the moment over a plain portrait."""
    c = Canvas()
    c.vgrad((255, 214, 150), (238, 178, 110))
    # sunbeam band across the scene
    c.polygon([(0, 120), (1024, 0), (1024, 260), (0, 420)],
              (255, 240, 190), alpha=0.45)
    c.polygon([(0, 520), (1024, 330), (1024, 470), (0, 700)],
              (255, 240, 190), alpha=0.28)
    # rug
    c.ellipse(512, 830, 430, 130, (250, 238, 214))
    c.ellipse(512, 830, 380, 104, (238, 214, 182))
    # dust motes in the beam
    for x, y, r in [(180, 260, 5), (300, 180, 4), (700, 210, 6),
                    (830, 300, 4), (420, 320, 5), (950, 180, 5),
                    (120, 420, 4), (620, 120, 4)]:
        c.circle(x, y, r, WHITE, alpha=0.7)
    # curled body: one big round loaf, tail wrapping the front
    bx, by = 512, 640
    c.ellipse(bx, by, 330, 210, GINGER)
    c.ellipse(bx - 200, by + 40, 150, 120, GINGER)   # haunch
    c.ellipse(bx + 210, by + 60, 120, 100, GINGER)   # shoulder
    # tail curling around the front, tip with cream
    c.capsule(bx + 300, by + 90, bx + 180, by + 185, 42, GINGER_DARK)
    c.capsule(bx + 180, by + 185, bx + 40, by + 200, 42, GINGER_DARK)
    c.circle(bx + 40, by + 200, 42, CREAM)
    # back stripes
    for dx in (-160, -60, 40):
        c.capsule(bx + dx, by - 170, bx + dx + 30, by - 90, 12,
                  GINGER_DARK, alpha=0.45)
    # head resting on the paws, tilted
    hx, hy, s = 512, 560, 235
    ear(c, hx - s * 0.72, hy - s * 0.98, hx - s * 0.55, hy - s * 0.55, s, GINGER)
    ear(c, hx + s * 0.72, hy - s * 0.98, hx + s * 0.55, hy - s * 0.55, s, GINGER)
    c.ellipse(hx, hy, s, s * 0.88, GINGER)
    c.ellipse(hx - s * 0.60, hy + s * 0.30, s * 0.40, s * 0.34, GINGER)
    c.ellipse(hx + s * 0.60, hy + s * 0.30, s * 0.40, s * 0.34, GINGER)
    # closed happy eyes: downward curves
    c.arc(hx - s * 0.38, hy - s * 0.10, s * 0.16, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.028)
    c.arc(hx + s * 0.38, hy - s * 0.10, s * 0.16, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.028)
    # forehead stripes, blush, nose, mouth
    for dx, tilt in ((-0.28, -0.25), (0.0, 0.0), (0.28, 0.25)):
        c.capsule(hx + dx * s, hy - s * 0.72, hx + dx * s + tilt * s,
                  hy - s * 0.48, s * 0.045, GINGER_DARK, alpha=0.55)
    c.soft_ellipse(hx - s * 0.60, hy + s * 0.28, s * 0.18, s * 0.11,
                   PINK, alpha=0.55)
    c.soft_ellipse(hx + s * 0.60, hy + s * 0.28, s * 0.18, s * 0.11,
                   PINK, alpha=0.55)
    c.polygon([(hx - s * 0.09, hy + s * 0.22), (hx + s * 0.09, hy + s * 0.22),
               (hx, hy + s * 0.34)], PINK_DARK)
    c.arc(hx - s * 0.075, hy + s * 0.34, s * 0.075, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.022)
    c.arc(hx + s * 0.075, hy + s * 0.34, s * 0.075, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.022)
    # front paws tucked under the chin
    c.ellipse(hx - 95, hy + 185, 62, 34, CREAM)
    c.ellipse(hx + 95, hy + 185, 62, 34, CREAM)
    for px in (hx - 95, hx + 95):
        c.capsule(px - 20, hy + 178, px - 20, hy + 196, 4, GINGER_DARK,
                  alpha=0.5)
        c.capsule(px + 20, hy + 178, px + 20, hy + 196, 4, GINGER_DARK,
                  alpha=0.5)
    return c


def comp_c():
    """C — Peekaboo box: cream kitten peeking over a cardboard box, paws
    draped over the rim, wide curious green eyes, one ear flopped. The
    freshest moment of the three: a story, not a pose."""
    c = Canvas()
    c.vgrad((250, 226, 196), (228, 196, 158))
    c.radial_glow(512, 420, 420, (255, 248, 228), alpha=0.55)
    draw_bokeh(c, [
        (140, 150, 40, WHITE, 0.18), (890, 170, 48, WHITE, 0.15),
        (920, 500, 26, WHITE, 0.16), (100, 480, 30, WHITE, 0.15),
    ])
    # kitten first: the box front is drawn OVER it, so the cat is really
    # inside the box — chin cut at the rim, paws gripping the front
    kitten_face(c, 512, 470, 300, fur=(246, 226, 196), fur_dark=(214, 178, 138),
                iris=(96, 148, 90))
    # cardboard box front (covers the cat below the rim) + rim band
    c.polygon([(120, 600), (904, 600), (874, 640), (150, 640)], (178, 134, 82))
    c.polygon([(150, 640), (874, 640), (874, 980), (150, 980)], (198, 152, 96))
    # tape strip + little heart on the box
    c.polygon([(490, 640), (534, 640), (534, 980), (490, 980)],
              (232, 205, 150), alpha=0.8)
    hx, hy = 690, 830
    c.circle(hx - 26, hy - 8, 26, PINK_DARK)
    c.circle(hx + 26, hy - 8, 26, PINK_DARK)
    c.polygon([(hx - 48, hy - 2), (hx + 48, hy - 2), (hx, hy + 48)],
              PINK_DARK)
    # paws draped over the rim, gripping the box front
    for px in (330, 700):
        c.ellipse(px, 660, 66, 44, (246, 226, 196))
        for dx in (-22, 0, 22):
            c.capsule(px + dx, 652, px + dx, 676, 4, (214, 178, 138),
                      alpha=0.55)
    return c


def comp_d():
    """D — Micro-kitten hugs a giant mug: a tiny ginger kitten with a head
    far too big for its body, arms wrapped around a mug twice its width,
    ears flattened by the steam. DeepSeek's scale joke: the hug is the story."""
    c = Canvas()
    c.vgrad((250, 232, 210), (232, 198, 160))
    c.radial_glow(560, 520, 440, (255, 246, 224), alpha=0.55)
    draw_bokeh(c, [
        (130, 150, 42, WHITE, 0.18), (900, 150, 46, WHITE, 0.15),
        (920, 820, 30, WHITE, 0.15), (110, 820, 34, WHITE, 0.16),
    ])
    # wooden table
    c.polygon([(0, 880), (1024, 880), (1024, 1024), (0, 1024)], (196, 148, 104))
    c.polygon([(0, 880), (1024, 880), (1024, 906), (0, 906)], (214, 168, 120))
    # steam curls above the mug
    for sx in (600, 690):
        c.arc(sx, 300, 46, 0.9 * math.pi, 1.9 * math.pi, WHITE,
              thick=10, alpha=0.45)
        c.arc(sx + 18, 210, 38, 1.1 * math.pi, 2.0 * math.pi, WHITE,
              thick=9, alpha=0.35)
    # the giant mug: big rounded body, handle on the right
    c.ellipse(640, 620, 250, 260, (238, 122, 96))
    c.ellipse(640, 620, 250, 260, (238, 122, 96))
    c.polygon([(390, 620), (890, 620), (890, 880), (390, 880)], (238, 122, 96))
    c.ellipse(640, 880, 250, 40, (214, 100, 76))
    c.ellipse(640, 360, 250, 40, (250, 150, 118))
    c.arc(890, 620, 110, -0.45 * math.pi, 0.45 * math.pi, (214, 100, 76),
          thick=34)
    # cream band + little heart on the mug
    c.polygon([(390, 700), (890, 700), (890, 790), (390, 790)], (250, 238, 214))
    hx, hy = 640, 745
    c.circle(hx - 18, hy - 6, 18, PINK_DARK)
    c.circle(hx + 18, hy - 6, 18, PINK_DARK)
    c.polygon([(hx - 33, hy - 1), (hx + 33, hy - 1), (hx, hy + 33)], PINK_DARK)
    # micro-kitten hugging the mug from the left: stubby body, giant head
    kx, ky, s = 400, 600, 175
    c.ellipse(kx, ky + 210, 120, 130, GINGER)          # stubby body
    c.ellipse(kx - 70, ky + 300, 60, 50, GINGER)      # haunch
    # flattened ears (steam-flattened, tips out low)
    ear(c, kx - s * 1.02, ky - s * 0.42, kx - s * 0.60, ky - s * 0.50, s, GINGER)
    ear(c, kx + s * 1.02, ky - s * 0.42, kx + s * 0.60, ky - s * 0.50, s, GINGER)
    c.ellipse(kx, ky, s, s * 0.92, GINGER)
    c.ellipse(kx - s * 0.60, ky + s * 0.32, s * 0.40, s * 0.34, GINGER)
    c.ellipse(kx + s * 0.60, ky + s * 0.32, s * 0.40, s * 0.34, GINGER)
    c.ellipse(kx, ky + s * 0.50, s * 0.50, s * 0.28, CREAM, alpha=0.85)
    for dx, tilt in ((-0.28, -0.25), (0.0, 0.0), (0.28, 0.25)):
        c.capsule(kx + dx * s, ky - s * 0.74, kx + dx * s + tilt * s,
                  ky - s * 0.56, s * 0.030, GINGER_DARK, alpha=0.42)
    er = s * 0.23
    eye(c, kx - s * 0.38, ky - s * 0.06, er, (176, 118, 34))
    eye(c, kx + s * 0.38, ky - s * 0.06, er, (176, 118, 34))
    c.soft_ellipse(kx - s * 0.60, ky + s * 0.28, s * 0.18, s * 0.11,
                   PINK, alpha=0.55)
    c.soft_ellipse(kx + s * 0.60, ky + s * 0.28, s * 0.18, s * 0.11,
                   PINK, alpha=0.55)
    c.polygon([(kx - s * 0.09, ky + s * 0.22), (kx + s * 0.09, ky + s * 0.22),
               (kx, ky + s * 0.34)], PINK_DARK)
    c.arc(kx - s * 0.075, ky + s * 0.34, s * 0.075, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.022)
    c.arc(kx + s * 0.075, ky + s * 0.34, s * 0.075, 0.15 * math.pi,
          0.85 * math.pi, DARK, thick=s * 0.022)
    # arms wrapped around the mug's left edge
    for py in (ky + 130, ky + 230):
        c.ellipse(470, py, 52, 34, GINGER)
        c.ellipse(470, py, 52, 34, GINGER)
    return c


COMPOSITIONS = {"A": comp_a, "B": comp_b, "C": comp_c, "D": comp_d}
DEFAULT_COMP = "B"


# ---------------------------------------------------------------- entry point

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comp", choices=sorted(COMPOSITIONS),
                        default=DEFAULT_COMP,
                        help="composition to render (default: %(default)s)")
    parser.add_argument("--out", default=OUTPUT_PATH,
                        help="output path (default: %(default)s)")
    args = parser.parse_args(argv)

    canvas = COMPOSITIONS[args.comp]()
    data = canvas.png_bytes()

    if len(data) > MAX_BYTES:
        print("gate fail: image is %d bytes, over the 1 MiB cap" % len(data),
              file=sys.stderr)
        return 1
    if len(data) < 100:
        print("gate fail: image suspiciously small (%d bytes)" % len(data),
              file=sys.stderr)
        return 1

    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "wb") as handle:
        handle.write(data)

    with open(args.out, "rb") as handle:
        written = handle.read()
    if written != data:
        print("gate fail: output does not match the rendered image",
              file=sys.stderr)
        return 1
    if written[:8] != b"\x89PNG\r\n\x1a\n":
        print("gate fail: output is not a PNG", file=sys.stderr)
        return 1

    print("wrote %s (composition %s, %dx%d, %d bytes, sha256 %s)"
          % (args.out, args.comp, SIZE, SIZE, len(data),
             hashlib.sha256(data).hexdigest()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
