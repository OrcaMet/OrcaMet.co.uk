# Venue wind overlays

Generates per-wind-direction wind-shadow / convergence overlays for a sailing
or working-at-height venue, for dropping into venue guide PDFs.

Standalone: pure Python 3 stdlib, no dependencies, no install step.

```bash
python generate.py --venue venues/example-bay.json
```

Options:

| flag | default | meaning |
|---|---|---|
| `--venue` | *(required)* | path to the venue JSON |
| `--out` | `output` | output directory |
| `--directions` | `16` | evenly spaced wind directions to render |

## Output

Written to `output/<venue-slug>/`:

- **one SVG plate per direction** — zones, convergence lines, scale bar, speed
  ratios, confidence and caveat
- **`briefing.md`** — the same information as prose, with distances and speed
  ratios per obstacle, for lifting into the guide text
- **`index.html`** — contact sheet with all plates plus a table ranking
  directions by disturbed coverage

SVG keeps text selectable and scales cleanly into print. To annotate a plate
before it goes into a guide, open it in Inkscape or Illustrator — every zone is
a separate path.

## What it is, and what it is not

This is **Tier 1: geometric, rule-based**. It is not a fluid dynamics solver.
It encodes established shelter rules of thumb as explicit named constants in
`PARAMS` and `TYPES` at the top of `generate.py`, then draws the result. The
value is that every zone traces back to a number you can point at and argue
with — which is what you want in a client-facing document, as opposed to a
colour-contoured field whose provenance nobody can interrogate.

Consequences worth being honest about:

- Flow is **neutrally stable and steady**. Real venues are neither. Every
  plate carries a stability caveat saying so.
- There is **no thermal forcing**. Sea breeze, valley winds and diurnal
  restratification are exactly what this cannot see, and at many venues they
  dominate by mid-afternoon. This is the single biggest limitation.
- **Speed ratios are indicative**, not computed — representative values for
  each zone type, not a solution for this geometry.
- Shadow lengths scale with height and type. Real separation also depends on
  windward slope steepness and upwind fetch, neither of which is an input.
- Obstacle interaction is limited to **upwind shielding and gap jets**. Wakes
  that overlap side by side are drawn independently and not combined.

Use it to structure and draw the briefing. Use your own judgement to decide
whether the drawing is right.

## Zones generated

| zone | rule | speed ratio | on the water |
|---|---|---|---|
| Shelter core | 0 → 2.5h, ±5° | 0.25–0.55 | full lee; light and unreliable |
| Disturbed wake | 0 → 17h, ±13° | ~0.80 | gusty, big direction swings |
| Edge acceleration | 0.8h band outboard of each shoulder | ~1.20 | fast band round the corner |
| Wake convergence | centreline, 17h → 26h | — | shear layers close; expect a shift |
| Gap jet | gap < 8h between side-by-side obstacles | ~1.30 | persistent accelerated corridor |

`h` is obstacle height in metres. Speed ratio is a fraction of the undisturbed
gradient wind. Core length and speed vary by obstacle type; see below.

### Obstacle types

A porous treeline and a sheer cliff of the same height behave very differently:
the cliff separates cleanly and throws a long sharp lee, the treeline bleeds
flow through itself and gives partial shelter over a much shorter distance.

| type | core length | wake length | core speed |
|---|---|---|---|
| `cliff` | ×1.20 | ×1.05 | 0.25 |
| `building` | ×1.20 | ×1.00 | 0.25 |
| `hill` *(default)* | ×0.80 | ×0.90 | 0.40 |
| `treeline` | ×0.60 | ×0.60 | 0.55 |

### Upwind shielding

An obstacle standing in another's wake already meets slow, disturbed air, so it
cannot separate as strongly and throws a weaker shadow of its own. Shielding
runs 0 (clear air) to 1 (fully immersed in a taller obstacle's near wake) as the
product of three factors: how much of the obstacle sits across the upwind wake,
the upwind obstacle's height relative to it, and how far downwind it sits as a
fraction of that wake's length. At full shielding the wake is cut 65% and the
core 50%. Shielded obstacles are labelled on the plate and in the briefing.

## Venue file format

```jsonc
{
  "name": "Venue name shown on each plate",
  "crs": "latlon",          // or "metres" for a local x=east/y=north frame
  "confidence": "moderate", // printed on every plate: low | moderate | high

  "params": { "wake_length_h": 20.0 },   // optional per-venue overrides

  "area_of_interest": [[lon, lat], ...], // racing / work area (see below)

  "basemap": [               // context only, casts no shadow
    { "type": "land", "name": "North shore", "polygon": [[lon, lat], ...] }
  ],

  "obstacles": [             // these cast the shadows
    { "name": "West Head", "height_m": 62, "type": "cliff",
      "polygon": [[lon, lat], ...] }
  ]
}
```

- `crs: "latlon"` takes `[longitude, latitude]` pairs and projects to local
  metres (equirectangular about the venue centroid — accurate at venue scale).
  `crs: "metres"` takes `[x, y]` in metres, x east, y north.
- `area_of_interest` is the water you actually care about. Disturbed coverage
  is measured over it, which is what makes the direction ranking meaningful —
  without it the metric is diluted by empty plot margin and barely
  discriminates. If omitted it falls back to the venue geometry extent.
- `type` defaults to `hill`. `basemap` `type` is `land` or `water`.
- Obstacles below `min_height_m` (default 3 m) are skipped and reported.
- Polygons need not be closed; the last point joins back to the first.

The venue file is validated on load and **all** problems are reported at once,
with the offending obstacle named.

### Tracing a real venue

Trace the coastline and each significant headland, cliff or treeline off a
chart or satellite image as a rough polygon — 5–8 points per obstacle is
plenty, since the shadow rules are far cruder than the outline. Get the
**heights and types** right; they drive every length and speed on the plate and
are the inputs most worth spending time on.

## Tuning

Every rule lives in `PARAMS` and `TYPES` at the top of `generate.py`, each with
a comment giving its reasoning. Override globally by editing them, or per venue
via the `params` key in the venue JSON. If local knowledge says a particular
headland's lee runs longer than the generic rule, raise `wake_length_h` for
that venue rather than fudging the geometry.
