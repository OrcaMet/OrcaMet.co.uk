#!/usr/bin/env python3
"""
Venue wind-overlay generator (Tier 1: geometric / rule-based).

Reads a venue definition (obstacles as polygons + heights + types) and emits,
per wind direction:

  * an SVG plate showing shelter cores, disturbed wakes, edge acceleration,
    gap jets and wake convergence lines
  * a line in a text briefing giving the same information as prose with
    distances and speed ratios

plus an index contact sheet ranking directions by how much of the venue is
disturbed.

This is NOT a CFD solver. It is an explicit encoding of established shelter
rules of thumb, so every zone on the plate traces back to a named constant in
PARAMS / TYPES below and can be argued with. Treat the output as a briefing
aid, not a prediction: see the stability caveat printed on every plate.

Stdlib only. Usage:

    python generate.py --venue venues/example-bay.json
    python generate.py --venue venues/example-bay.json --directions 8
"""

import argparse
import json
import math
import os
import sys

# --------------------------------------------------------------------------
# Tuning. All lengths are multiples of obstacle height h unless stated.
# Overridable per-venue via the "params" key in the venue JSON.
# --------------------------------------------------------------------------

PARAMS = {
    # Shelter core: full lee, wind unreliable. Rule of thumb 2-3h.
    "core_length_h": 2.5,
    "core_spread_deg": 5.0,

    # Disturbed wake: reattaching, gusty, big direction swings. 15-20h.
    "wake_length_h": 17.0,
    "wake_spread_deg": 13.0,

    # Wake convergence: the two shear layers close on the centreline at
    # roughly the end of the disturbed zone and stay convergent a while.
    "converge_start_h": 17.0,
    "converge_end_h": 26.0,

    # Edge acceleration band outboard of each silhouette shoulder.
    "edge_band_width_h": 0.8,
    "edge_band_length_h": 2.5,

    # Gap jet: fires when the gap between two obstacles is narrow relative to
    # their mean height, and they sit side by side across the flow.
    "gap_max_h": 8.0,
    "gap_length_h": 10.0,
    "gap_spread_deg": 6.0,
    "gap_speed_ratio": 1.30,

    # Upwind shielding. An obstacle standing in another's wake meets slower,
    # already-disturbed flow, so it separates less violently and throws a
    # weaker shadow of its own. shield runs 0 (clear air) to 1 (fully
    # immersed in a taller obstacle's near wake); these set how much of the
    # shadow that removes at shield = 1.
    "shield_wake_reduction": 0.65,
    "shield_core_reduction": 0.50,

    # An obstacle shorter than this (metres) is ignored entirely.
    "min_height_m": 3.0,

    # Disturbed-coverage metric: grid resolution across the plot bounds.
    "coverage_grid": 90,

    # Rendering
    "px_per_m": None,        # None = auto-fit to canvas
    "canvas_w": 1000,
    "canvas_h": 760,
    "margin_px": 32,
}

# Obstacle types. A porous treeline and a sheer cliff of the same height do
# very different things: the cliff separates cleanly and throws a long, sharp
# lee, the treeline bleeds flow through itself and gives partial shelter over
# a shorter distance. core_mult / wake_mult scale the PARAMS lengths;
# core_speed is the speed ratio inside the shelter core, as a fraction of the
# undisturbed gradient wind.
TYPES = {
    "cliff":    {"core_mult": 1.20, "wake_mult": 1.05, "core_speed": 0.25,
                 "label": "cliff / sheer face"},
    "hill":     {"core_mult": 0.80, "wake_mult": 0.90, "core_speed": 0.40,
                 "label": "rounded hill"},
    "building": {"core_mult": 1.20, "wake_mult": 1.00, "core_speed": 0.25,
                 "label": "building / structure"},
    "treeline": {"core_mult": 0.60, "wake_mult": 0.60, "core_speed": 0.55,
                 "label": "treeline (porous)"},
}
DEFAULT_TYPE = "hill"

# Speed ratios for the zones that do not vary by obstacle type.
WAKE_SPEED = 0.80
EDGE_SPEED = 1.20

STYLE = {
    "land":     {"fill": "#e8e2d6", "stroke": "#b9ae99", "w": 1.0},
    "water":    {"fill": "#eef4f7", "stroke": "#cfdde4", "w": 1.0},
    "obstacle": {"fill": "#c9bda6", "stroke": "#8a7d64", "w": 1.4},
    "core":     {"fill": "#7b5aa6", "op": 0.42, "stroke": "#5d3f85"},
    "wake":     {"fill": "#9b8bc4", "op": 0.18, "stroke": "#7d6cae"},
    "gap":      {"fill": "#1b7a6e", "op": 0.22, "stroke": "#13584f"},
    "edge":     {"fill": "#d98014", "op": 0.30, "stroke": "#a25e08"},
    "converge": {"stroke": "#c0392b", "w": 3.0},
    "ink":      "#23303a",
    "muted":    "#6b7a85",
}

COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def bearing_name(deg):
    return COMPASS[int(round((deg % 360) / 22.5)) % 16]


def fmt_dist(m):
    return ("%.1f km" % (m / 1000.0)) if m >= 1000 else ("%d m" % round(m))


# --------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------

def project(polygons_latlon, lat0, lon0):
    """Equirectangular projection to local metres. Fine over a venue-sized area."""
    m_per_deg_lat = 111320.0
    m_per_deg_lon = 111320.0 * math.cos(math.radians(lat0))
    out = []
    for poly in polygons_latlon:
        out.append([((lon - lon0) * m_per_deg_lon, (lat - lat0) * m_per_deg_lat)
                    for lon, lat in poly])
    return out


def flow_axes(from_bearing_deg):
    """Unit vectors for a wind blowing FROM the given bearing (met convention).

    Returns (d, c) where d is the downwind direction and c is 90 deg left of
    it, both in map coords (x = east, y = north)."""
    t = math.radians(from_bearing_deg)
    d = (-math.sin(t), -math.cos(t))
    c = (-d[1], d[0])
    return d, c


def to_flow(pt, d, c):
    return (pt[0] * d[0] + pt[1] * d[1], pt[0] * c[0] + pt[1] * c[1])


def from_flow(uv, d, c):
    u, v = uv
    return (u * d[0] + v * c[0], u * d[1] + v * c[1])


def flow_extent(poly, d, c):
    """Along-wind and cross-wind extents of a polygon in the flow frame."""
    uv = [to_flow(p, d, c) for p in poly]
    us = [p[0] for p in uv]
    vs = [p[1] for p in uv]
    return min(us), max(us), min(vs), max(vs)


def wedge(u0, vc, half0, length, spread_deg, d, c, cap_steps=7):
    """A downwind-opening wedge with a rounded closure, in map coords.

    The rounded cap avoids implying the shadow stops dead at a hard line,
    which it does not."""
    half1 = half0 + length * math.tan(math.radians(spread_deg))
    u1 = u0 + length
    pts = [(u0, vc - half0)]
    bulge = min(half1 * 0.55, length * 0.25)
    for i in range(cap_steps + 1):
        a = -math.pi / 2 + math.pi * i / cap_steps
        pts.append((u1 + bulge * math.cos(a), vc + half1 * math.sin(a)))
    pts.append((u0, vc + half0))
    return [from_flow(p, d, c) for p in pts]


def point_in_poly(x, y, poly):
    """Ray-cast point-in-polygon."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            if x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
        j = i
    return inside


# --------------------------------------------------------------------------
# Upwind shielding
# --------------------------------------------------------------------------

def shielding(obstacles, ext, P):
    """How immersed each obstacle is in another obstacle's wake, 0..1.

    An obstacle standing in a taller obstacle's near wake already sits in
    slow, disturbed air, so it cannot separate as strongly and its own shadow
    is correspondingly weaker. Three factors multiply:

      overlap  - how much of this obstacle sits across the upwind wake
      height   - a taller upwind obstacle immerses this one more completely
      distance - the effect decays to nothing by the end of the upwind wake
    """
    shield = {}
    for name in ext:
        umin, umax, vmin, vmax, h = ext[name]
        width = max(vmax - vmin, 1e-6)
        worst = 0.0
        for other in ext:
            if other == name:
                continue
            o_umin, o_umax, o_vmin, o_vmax, oh = ext[other]
            if o_umax >= umin:
                continue                       # not upwind of us
            gap = umin - o_umax
            reach = P["wake_length_h"] * oh
            if gap >= reach:
                continue                       # its wake has recovered
            overlap = max(0.0, min(vmax, o_vmax) - max(vmin, o_vmin)) / width
            height_f = min(1.0, oh / max(h, 1e-6))
            dist_f = 1.0 - gap / reach
            worst = max(worst, overlap * height_f * dist_f)
        shield[name] = worst
    return shield


# --------------------------------------------------------------------------
# Feature generation for one wind direction
# --------------------------------------------------------------------------

def build_features(obstacles, from_bearing, P):
    """Return a list of feature dicts for this wind direction."""
    d, c = flow_axes(from_bearing)
    feats = []
    ext = {}

    for ob in obstacles:
        ext[ob["name"]] = flow_extent(ob["poly"], d, c) + (ob["height_m"],)

    shield = shielding(obstacles, ext, P)

    for ob in obstacles:
        name = ob["name"]
        h = ob["height_m"]
        t = TYPES[ob["type"]]
        umin, umax, vmin, vmax, _ = ext[name]
        vc = (vmin + vmax) / 2.0
        half = (vmax - vmin) / 2.0
        s = shield[name]

        wake_len = (P["wake_length_h"] * h * t["wake_mult"]
                    * (1.0 - P["shield_wake_reduction"] * s))
        core_len = (P["core_length_h"] * h * t["core_mult"]
                    * (1.0 - P["shield_core_reduction"] * s))

        # Shielded flow is slower to begin with, so the lee is relatively
        # less extreme than the type alone would suggest.
        core_speed = t["core_speed"] + (1.0 - t["core_speed"]) * 0.5 * s

        feats.append({
            "kind": "wake", "name": name, "shield": s,
            "length_m": wake_len, "speed": WAKE_SPEED,
            "poly": wedge(umax, vc, half, wake_len, P["wake_spread_deg"], d, c),
        })
        feats.append({
            "kind": "core", "name": name, "shield": s,
            "length_m": core_len, "speed": core_speed,
            "poly": wedge(umax, vc, half, core_len, P["core_spread_deg"], d, c),
        })

        # Edge acceleration bands, outboard of each shoulder. A porous
        # obstacle bleeds flow through rather than round, so its shoulders
        # accelerate less; scale the band with the type's core multiplier.
        bw = P["edge_band_width_h"] * h * t["core_mult"]
        bl = P["edge_band_length_h"] * h * t["core_mult"]
        for sign, edge_v in ((-1.0, vmin), (1.0, vmax)):
            quad = [(umin, edge_v), (umax + bl, edge_v),
                    (umax + bl, edge_v + sign * bw), (umin, edge_v + sign * bw)]
            feats.append({
                "kind": "edge", "name": name, "speed": EDGE_SPEED,
                "poly": [from_flow(p, d, c) for p in quad],
            })

        # Wake convergence line on the centreline, downwind of wake closure.
        # It tracks the shortened wake when the obstacle is shielded.
        scale = wake_len / max(P["wake_length_h"] * h, 1e-6)
        c0 = P["converge_start_h"] * h * scale
        c1 = P["converge_end_h"] * h * scale
        feats.append({
            "kind": "converge", "name": name,
            "start_m": c0, "end_m": c1,
            "line": (from_flow((umax + c0, vc), d, c),
                     from_flow((umax + c1, vc), d, c)),
        })

    # Gap jets between side-by-side obstacles.
    names = list(ext.keys())
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a_umin, a_umax, a_vmin, a_vmax, ha = ext[names[i]]
            b_umin, b_umax, b_vmin, b_vmax, hb = ext[names[j]]

            # Must overlap along-wind, i.e. actually form a gate.
            if min(a_umax, b_umax) < max(a_umin, b_umin):
                continue
            # Must be separated across-wind.
            if a_vmax > b_vmin and b_vmax > a_vmin:
                continue

            if a_vmax <= b_vmin:
                g0, g1 = a_vmax, b_vmin
            else:
                g0, g1 = b_vmax, a_vmin
            gap = g1 - g0
            hmean = (ha + hb) / 2.0
            if gap <= 0 or gap > P["gap_max_h"] * hmean:
                continue

            u0 = max(a_umax, b_umax)
            length = P["gap_length_h"] * hmean
            feats.append({
                "kind": "gap", "name": "%s / %s" % (names[i], names[j]),
                "gap_m": gap, "length_m": length, "speed": P["gap_speed_ratio"],
                "poly": wedge(u0, (g0 + g1) / 2.0, gap / 2.0, length,
                              P["gap_spread_deg"], d, c),
            })

    return feats


def disturbed_coverage(feats, aoi, P):
    """Fraction of the area of interest inside a shelter core or wake.

    Measured over the racing / work area rather than the whole plot, so the
    number answers "how much of the water I actually care about is dirty"
    and can meaningfully rank one direction against another."""
    xs = [p[0] for p in aoi]
    ys = [p[1] for p in aoi]
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    n = P["coverage_grid"]
    polys = [f["poly"] for f in feats if f["kind"] in ("core", "wake")]
    if not polys:
        return 0.0
    hit = inside = 0
    for iy in range(n):
        y = ymin + (ymax - ymin) * (iy + 0.5) / n
        for ix in range(n):
            x = xmin + (xmax - xmin) * (ix + 0.5) / n
            if not point_in_poly(x, y, aoi):
                continue
            inside += 1
            for poly in polys:
                if point_in_poly(x, y, poly):
                    hit += 1
                    break
    return hit / float(inside) if inside else 0.0


# --------------------------------------------------------------------------
# SVG rendering
# --------------------------------------------------------------------------

def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def wrap(text, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return lines


class Canvas:
    def __init__(self, bounds, P):
        xmin, ymin, xmax, ymax = bounds
        self.W, self.H = P["canvas_w"], P["canvas_h"]
        self.pad = P["margin_px"]
        self.legend_w = 232
        avail_w = self.W - 2 * self.pad - self.legend_w
        avail_h = self.H - 2 * self.pad - 46
        sx = avail_w / max(xmax - xmin, 1e-6)
        sy = avail_h / max(ymax - ymin, 1e-6)
        self.s = P["px_per_m"] or min(sx, sy)
        self.xmin, self.ymax = xmin, ymax
        self.ox = self.pad + (avail_w - (xmax - xmin) * self.s) / 2.0
        self.oy = self.pad + 46 + (avail_h - (ymax - ymin) * self.s) / 2.0

    def pt(self, p):
        return (self.ox + (p[0] - self.xmin) * self.s,
                self.oy + (self.ymax - p[1]) * self.s)

    def path(self, poly):
        return " ".join(("M" if i == 0 else "L") + "%.1f,%.1f" % self.pt(p)
                        for i, p in enumerate(poly)) + " Z"


def render_svg(venue, from_bearing, feats, coverage, bounds, P):
    cv = Canvas(bounds, P)
    o = []
    a = o.append
    a('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
      'viewBox="0 0 %d %d" font-family="Helvetica,Arial,sans-serif">'
      % (cv.W, cv.H, cv.W, cv.H))
    a('<rect width="%d" height="%d" fill="#ffffff"/>' % (cv.W, cv.H))

    # Title block
    a('<text x="%d" y="30" font-size="19" font-weight="600" fill="%s">%s</text>'
      % (cv.pad, STYLE["ink"], esc(venue["name"])))
    a('<text x="%d" y="30" font-size="19" font-weight="600" fill="%s" '
      'text-anchor="end">Wind from %s (%03d&#176;)</text>'
      % (cv.W - cv.pad, STYLE["ink"], bearing_name(from_bearing), from_bearing))
    a('<line x1="%d" y1="40" x2="%d" y2="40" stroke="#d5dde2" stroke-width="1"/>'
      % (cv.pad, cv.W - cv.pad))

    # Basemap
    for bm in venue["basemap"]:
        st = STYLE.get(bm["type"], STYLE["land"])
        a('<path d="%s" fill="%s" stroke="%s" stroke-width="%.1f"/>'
          % (cv.path(bm["poly"]), st["fill"], st["stroke"], st["w"]))

    # Area of interest: the water the coverage figure is measured over.
    if not venue["aoi_default"]:
        a('<path d="%s" fill="none" stroke="#5b6b76" stroke-width="1.4" '
          'stroke-dasharray="5 4" stroke-opacity="0.8"/>' % cv.path(venue["aoi"]))

    # Zones, painted back to front.
    for kind in ("wake", "gap", "edge", "core"):
        st = STYLE[kind]
        for f in feats:
            if f["kind"] != kind:
                continue
            a('<path d="%s" fill="%s" fill-opacity="%.2f" stroke="%s" '
              'stroke-width="1" stroke-opacity="0.55"/>'
              % (cv.path(f["poly"]), st["fill"], st["op"], st["stroke"]))

    # Obstacles on top of their own shadows.
    shield = {f["name"]: f.get("shield", 0.0) for f in feats if f["kind"] == "core"}
    for ob in venue["obstacles"]:
        st = STYLE["obstacle"]
        a('<path d="%s" fill="%s" stroke="%s" stroke-width="%.1f"/>'
          % (cv.path(ob["poly"]), st["fill"], st["stroke"], st["w"]))
        cx = sum(p[0] for p in ob["poly"]) / len(ob["poly"])
        cy = sum(p[1] for p in ob["poly"]) / len(ob["poly"])
        px, py = cv.pt((cx, cy))
        a('<text x="%.1f" y="%.1f" font-size="10.5" font-weight="600" '
          'fill="#4a4032" text-anchor="middle">%s</text>'
          % (px, py, esc(ob["name"])))
        sub = "%dm" % ob["height_m"]
        if shield.get(ob["name"], 0.0) > 0.15:
            sub += " &#183; shielded"
        a('<text x="%.1f" y="%.1f" font-size="9" fill="#6f6353" '
          'text-anchor="middle">%s</text>' % (px, py + 11, sub))

    # Convergence lines.
    st = STYLE["converge"]
    for f in feats:
        if f["kind"] != "converge":
            continue
        p0, p1 = cv.pt(f["line"][0]), cv.pt(f["line"][1])
        a('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
          'stroke-width="%.1f" stroke-linecap="round" stroke-dasharray="9 5"/>'
          % (p0[0], p0[1], p1[0], p1[1], st["stroke"], st["w"]))

    # Wind arrow
    d, _ = flow_axes(from_bearing)
    ax, ay = cv.W - cv.pad - cv.legend_w - 74, cv.pad + 92
    ex, ey = ax + d[0] * 46, ay - d[1] * 46
    a('<defs><marker id="wa" markerWidth="7" markerHeight="7" refX="5.5" '
      'refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="%s"/></marker></defs>'
      % STYLE["ink"])
    a('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
      'stroke-width="3" marker-end="url(#wa)"/>' % (ax, ay, ex, ey, STYLE["ink"]))
    a('<text x="%.1f" y="%.1f" font-size="10" fill="%s" text-anchor="middle">'
      'wind</text>' % (ax, ay - 56, STYLE["muted"]))

    # Scale bar
    target = (cv.W * 0.12) / cv.s
    mag = 10 ** math.floor(math.log10(max(target, 1)))
    nice = min([m * mag for m in (1, 2, 5, 10)], key=lambda x: abs(x - target))
    sbx, sby = cv.pad, cv.H - cv.pad + 8
    a('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="2.5"/>'
      % (sbx, sby, sbx + nice * cv.s, sby, STYLE["ink"]))
    a('<text x="%.1f" y="%.1f" font-size="10" fill="%s">%s</text>'
      % (sbx, sby - 6, STYLE["muted"], fmt_dist(nice)))

    # Coverage readout
    scope = "venue extent" if venue["aoi_default"] else "area of interest"
    a('<text x="%.1f" y="%.1f" font-size="10.5" fill="%s" text-anchor="end">'
      'Disturbed: %d%% of %s</text>'
      % (cv.W - cv.pad, sby, STYLE["muted"], round(coverage * 100), scope))

    # Legend, with speed ratios so the zones mean something numeric.
    lx = cv.W - cv.pad - cv.legend_w
    ly = cv.pad + 150
    items = [
        ("core", "Shelter core", "~25-55% of gradient. Unreliable."),
        ("wake", "Disturbed wake", "~80%, but gusty with big shifts."),
        ("edge", "Edge acceleration", "~120% round the shoulder."),
        ("gap", "Gap jet", "~130%. Persistent, not a gust."),
    ]
    a('<text x="%.1f" y="%.1f" font-size="11" font-weight="700" fill="%s">'
      'ZONES</text>' % (lx, ly - 12, STYLE["ink"]))
    for kind, label, note in items:
        st = STYLE[kind]
        a('<rect x="%.1f" y="%.1f" width="15" height="15" fill="%s" '
          'fill-opacity="%.2f" stroke="%s"/>'
          % (lx, ly, st["fill"], st["op"], st["stroke"]))
        a('<text x="%.1f" y="%.1f" font-size="11" font-weight="600" fill="%s">%s</text>'
          % (lx + 22, ly + 11, STYLE["ink"], label))
        a('<text x="%.1f" y="%.1f" font-size="9.5" fill="%s">%s</text>'
          % (lx + 22, ly + 24, STYLE["muted"], esc(note)))
        ly += 42
    a('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
      'stroke-width="3" stroke-dasharray="9 5"/>'
      % (lx, ly + 7, lx + 15, ly + 7, STYLE["converge"]["stroke"]))
    a('<text x="%.1f" y="%.1f" font-size="11" font-weight="600" fill="%s">'
      'Convergence</text>' % (lx + 22, ly + 11, STYLE["ink"]))
    a('<text x="%.1f" y="%.1f" font-size="9.5" fill="%s">'
      'Wake closure. Expect a shift.</text>' % (lx + 22, ly + 24, STYLE["muted"]))
    ly += 58

    # Confidence + the caveat that stops this being read as truth.
    a('<text x="%.1f" y="%.1f" font-size="11" font-weight="700" fill="%s">'
      'CONFIDENCE: %s</text>'
      % (lx, ly, STYLE["ink"], esc(venue["confidence"].upper())))
    ly += 16
    caveat = ("Geometric estimate, neutral stability, no thermal forcing. "
              "Unstable or afternoon conditions shrink the shelter zones and "
              "sharpen convergence; stable mornings extend them well beyond "
              "what is drawn. Speed ratios are indicative. Not a flow "
              "simulation.")
    for line in wrap(caveat, 34):
        a('<text x="%.1f" y="%.1f" font-size="9.5" fill="%s">%s</text>'
          % (lx, ly, STYLE["muted"], esc(line)))
        ly += 12

    a('</svg>')
    return "\n".join(o)


# --------------------------------------------------------------------------
# Text briefing
# --------------------------------------------------------------------------

def briefing_section(venue, from_bearing, feats, coverage):
    """Prose summary of one direction, for lifting into the guide text."""
    downwind = (from_bearing + 180) % 360
    out = ["## Wind from %s (%03d&deg;)" % (bearing_name(from_bearing), from_bearing),
           "",
           "Flow sets toward %03d&deg; (%s). Disturbed coverage %d%% of the area of interest."
           % (downwind, bearing_name(downwind), round(coverage * 100)),
           ""]

    by_name = {}
    for f in feats:
        if f["kind"] in ("core", "wake", "converge"):
            by_name.setdefault(f["name"], {})[f["kind"]] = f

    for ob in venue["obstacles"]:
        z = by_name.get(ob["name"])
        if not z:
            continue
        core, wake, conv = z.get("core"), z.get("wake"), z.get("converge")
        bits = ["**%s** (%d m, %s):" % (ob["name"], ob["height_m"],
                                        TYPES[ob["type"]]["label"])]
        bits.append("shelter core to %s at about %d%% of gradient,"
                    % (fmt_dist(core["length_m"]), round(core["speed"] * 100)))
        bits.append("disturbed wake to %s." % fmt_dist(wake["length_m"]))
        if conv:
            bits.append("Wake convergence %s to %s downwind - expect a shift there."
                        % (fmt_dist(conv["start_m"]), fmt_dist(conv["end_m"])))
        if wake.get("shield", 0) > 0.15:
            bits.append("Shadow reduced %d%%: this obstacle stands in another's wake."
                        % round(wake["shield"] * 100))
        out.append("- " + " ".join(bits))

    gaps = [f for f in feats if f["kind"] == "gap"]
    for g in gaps:
        out.append("- **Gap jet, %s:** %s gap, accelerated corridor running %s "
                   "downwind at roughly %d%% of gradient. Persistent, not a gust."
                   % (g["name"], fmt_dist(g["gap_m"]), fmt_dist(g["length_m"]),
                      round(g["speed"] * 100)))
    if not gaps:
        out.append("- No gap jets in this direction.")

    out.append("")
    return "\n".join(out)


def write_briefing(outdir, venue, sections, ranked):
    o = ["# %s - wind overlay briefing" % venue["name"], "",
         "Geometric estimate under neutral stability with no thermal forcing. "
         "Shelter distances scale with obstacle height; speed ratios are "
         "indicative fractions of the undisturbed gradient wind. This is a "
         "briefing aid, not a flow simulation.", "",
         "Confidence: **%s**" % venue["confidence"], "",
         "## Directions ranked by disturbed coverage", ""]
    o.append("| Direction | Disturbed coverage |")
    o.append("|---|---|")
    for brg, cov in ranked:
        o.append("| %s (%03d&deg;) | %d%% |"
                 % (bearing_name(brg), brg, round(cov * 100)))
    o.append("")
    o.extend(sections)
    with open(os.path.join(outdir, "briefing.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(o))


# --------------------------------------------------------------------------
# Venue loading and validation
# --------------------------------------------------------------------------

def validate(v):
    """Collect every problem with the venue file, so one run reports them all."""
    errs = []

    def check_poly(poly, where):
        if not isinstance(poly, list) or len(poly) < 3:
            errs.append("%s: polygon needs at least 3 points." % where)
            return
        for k, p in enumerate(poly):
            if (not isinstance(p, list) or len(p) != 2
                    or not all(isinstance(q, (int, float)) for q in p)):
                errs.append("%s: point %d is not a [x, y] number pair." % (where, k))
                return

    if v.get("crs", "latlon") not in ("latlon", "metres"):
        errs.append("crs must be 'latlon' or 'metres', got %r." % v.get("crs"))

    if not v.get("obstacles"):
        errs.append("Venue has no obstacles.")

    for i, o in enumerate(v.get("obstacles", [])):
        where = "obstacle %d (%s)" % (i, o.get("name", "unnamed"))
        if not o.get("name"):
            errs.append("%s: missing 'name'." % where)
        h = o.get("height_m")
        if not isinstance(h, (int, float)) or h <= 0:
            errs.append("%s: 'height_m' must be a positive number, got %r." % (where, h))
        t = o.get("type", DEFAULT_TYPE)
        if t not in TYPES:
            errs.append("%s: unknown type %r. Use one of: %s."
                        % (where, t, ", ".join(sorted(TYPES))))
        check_poly(o.get("polygon"), where)

    names = [o.get("name") for o in v.get("obstacles", []) if o.get("name")]
    for n in set(names):
        if names.count(n) > 1:
            errs.append("Duplicate obstacle name %r; names must be unique." % n)

    if v.get("area_of_interest") is not None:
        check_poly(v["area_of_interest"], "area_of_interest")

    for i, b in enumerate(v.get("basemap", [])):
        where = "basemap %d (%s)" % (i, b.get("name", "unnamed"))
        if b.get("type", "land") not in ("land", "water"):
            errs.append("%s: type must be 'land' or 'water'." % where)
        check_poly(b.get("polygon"), where)

    return errs


def load_venue(path, P):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            v = json.load(fh)
    except FileNotFoundError:
        sys.exit("Venue file not found: %s" % path)
    except json.JSONDecodeError as e:
        sys.exit("Venue file is not valid JSON: %s\n  line %d, column %d: %s"
                 % (path, e.lineno, e.colno, e.msg))

    errs = validate(v)
    if errs:
        sys.exit("Problems in %s:\n" % path
                 + "\n".join("  - " + e for e in errs))

    P.update(v.get("params", {}))

    obs_polys = [o["polygon"] for o in v["obstacles"]]
    bm_polys = [b["polygon"] for b in v.get("basemap", [])]
    raw_aoi = v.get("area_of_interest")
    aoi_list = [raw_aoi] if raw_aoi else []

    if v.get("crs", "latlon") == "latlon":
        allpts = [p for poly in obs_polys + bm_polys for p in poly]
        lon0 = sum(p[0] for p in allpts) / len(allpts)
        lat0 = sum(p[1] for p in allpts) / len(allpts)
        obs_polys = project(obs_polys, lat0, lon0)
        bm_polys = project(bm_polys, lat0, lon0)
        aoi_list = project(aoi_list, lat0, lon0)
    else:
        obs_polys = [[tuple(p) for p in poly] for poly in obs_polys]
        bm_polys = [[tuple(p) for p in poly] for poly in bm_polys]
        aoi_list = [[tuple(p) for p in poly] for poly in aoi_list]

    aoi_poly = aoi_list[0] if aoi_list else None

    obstacles, skipped = [], []
    for o, poly in zip(v["obstacles"], obs_polys):
        if o["height_m"] < P["min_height_m"]:
            skipped.append(o["name"])
            continue
        obstacles.append({"name": o["name"], "height_m": o["height_m"],
                          "type": o.get("type", DEFAULT_TYPE), "poly": poly})

    basemap = [{"type": b.get("type", "land"), "poly": poly}
               for b, poly in zip(v.get("basemap", []), bm_polys)]

    if not obstacles:
        sys.exit("No obstacles above min_height_m (%.1f m)." % P["min_height_m"])

    aoi, aoi_default = aoi_poly, False
    if aoi is None:
        # No area of interest given: fall back to the tight extent of the
        # venue geometry, which at least excludes the plot margin.
        pts = [p for ob in obstacles for p in ob["poly"]]
        pts += [p for bm in basemap for p in bm["poly"]]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        aoi = [(min(xs), min(ys)), (max(xs), min(ys)),
               (max(xs), max(ys)), (min(xs), max(ys))]
        aoi_default = True

    return {"name": v.get("name", "Unnamed venue"),
            "confidence": v.get("confidence", "moderate"),
            "obstacles": obstacles, "basemap": basemap, "skipped": skipped,
            "aoi": aoi, "aoi_default": aoi_default}


def compute_bounds(venue, P):
    """Bounds wide enough to hold the longest possible wake in any direction."""
    pts = [p for ob in venue["obstacles"] for p in ob["poly"]]
    pts += [p for bm in venue["basemap"] for p in bm["poly"]]
    hmax = max(ob["height_m"] * TYPES[ob["type"]]["wake_mult"]
               for ob in venue["obstacles"])
    pad = P["converge_end_h"] * hmax * 0.55
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


# --------------------------------------------------------------------------

def write_index(outdir, venue, plates, ranked):
    rank_pos = {brg: i for i, (brg, _) in enumerate(ranked)}
    o = ['<!doctype html><meta charset="utf-8">',
         '<title>%s - wind overlays</title>' % esc(venue["name"]),
         '<style>body{font:14px Helvetica,Arial,sans-serif;margin:28px;'
         'background:#fbfaf8;color:#23303a}h1{font-size:20px;margin:0 0 4px}'
         'h2{font-size:14px;margin:26px 0 8px}p.sub{color:#6b7a85;margin:0 0 22px}'
         'table{border-collapse:collapse;margin:0 0 22px;font-size:13px}'
         'th,td{text-align:left;padding:4px 14px 4px 0;border-bottom:1px solid #e3e8eb}'
         '.bar{display:inline-block;height:9px;background:#9b8bc4;vertical-align:middle}'
         '.g{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));'
         'gap:18px}figure{margin:0;background:#fff;border:1px solid #e3e8eb;'
         'border-radius:6px;padding:8px}img{width:100%;display:block}'
         'figcaption{font-size:12px;color:#6b7a85;padding:6px 2px 0}</style>',
         '<h1>%s</h1>' % esc(venue["name"]),
         '<p class="sub">Geometric wind-shadow overlays, %d directions. '
         'Briefing aid only &#8212; see the caveat on each plate, and '
         '<a href="briefing.md">briefing.md</a> for the prose version.</p>'
         % len(plates),
         '<h2>Directions ranked by disturbed coverage</h2>',
         '<table><tr><th>Direction</th><th>Disturbed</th><th></th></tr>']
    for brg, cov in ranked:
        o.append('<tr><td>%s (%03d&#176;)</td><td>%d%%</td>'
                 '<td><span class="bar" style="width:%dpx"></span></td></tr>'
                 % (bearing_name(brg), brg, round(cov * 100), round(cov * 220)))
    o.append('</table><h2>Plates</h2><div class="g">')
    for brg, fname, n_gap, cov in plates:
        cap = "%s &#183; %03d&#176; &#183; %d%% disturbed" % (
            bearing_name(brg), brg, round(cov * 100))
        if n_gap:
            cap += " &#183; %d gap jet%s" % (n_gap, "" if n_gap == 1 else "s")
        if rank_pos[brg] == 0:
            cap += " &#183; worst"
        o.append('<figure><img src="%s" alt="%s"><figcaption>%s</figcaption></figure>'
                 % (fname, esc(cap), cap))
    o.append('</div>')
    with open(os.path.join(outdir, "index.html"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(o))


def main():
    ap = argparse.ArgumentParser(description="Generate venue wind-shadow overlays.")
    ap.add_argument("--venue", required=True, help="Path to venue JSON.")
    ap.add_argument("--out", default="output", help="Output directory.")
    ap.add_argument("--directions", type=int, default=16,
                    help="Number of evenly spaced wind directions (default 16).")
    args = ap.parse_args()

    if args.directions < 1:
        sys.exit("--directions must be at least 1.")

    P = dict(PARAMS)
    venue = load_venue(args.venue, P)
    bounds = compute_bounds(venue, P)

    slug = os.path.splitext(os.path.basename(args.venue))[0]
    outdir = os.path.join(args.out, slug)
    os.makedirs(outdir, exist_ok=True)

    if venue["skipped"]:
        print("Skipped (below min_height_m): %s" % ", ".join(venue["skipped"]))

    step = 360.0 / args.directions
    plates, sections, covs = [], [], []
    for i in range(args.directions):
        brg = int(round(i * step)) % 360
        feats = build_features(venue["obstacles"], brg, P)
        cov = disturbed_coverage(feats, venue["aoi"], P)
        svg = render_svg(venue, brg, feats, cov, bounds, P)
        fname = "%s-%03d-%s.svg" % (slug, brg, bearing_name(brg))
        with open(os.path.join(outdir, fname), "w", encoding="utf-8") as fh:
            fh.write(svg)
        n_gap = sum(1 for f in feats if f["kind"] == "gap")
        plates.append((brg, fname, n_gap, cov))
        covs.append((brg, cov))
        sections.append(briefing_section(venue, brg, feats, cov))
        print("  %-4s %03d deg  %3d%% disturbed  ->  %s%s"
              % (bearing_name(brg), brg, round(cov * 100), fname,
                 ("   [%d gap jet%s]" % (n_gap, "" if n_gap == 1 else "s"))
                 if n_gap else ""))

    ranked = sorted(covs, key=lambda t: -t[1])
    write_index(outdir, venue, plates, ranked)
    write_briefing(outdir, venue, sections, ranked)
    print("\n%d plates + briefing.md written to %s" % (len(plates), outdir))
    print("Worst direction: %s (%03d deg), %d%% disturbed."
          % (bearing_name(ranked[0][0]), ranked[0][0], round(ranked[0][1] * 100)))


if __name__ == "__main__":
    main()
