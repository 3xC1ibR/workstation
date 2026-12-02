---
name: Personal application directory
colors:
  primary: "#1d1d1f"        # --action: primary graphite control (ink-white in dark)
  accent: "#2c56c4"         # --accent: links, active filter, keyboard focus
  bg: "#f6f5f1"             # --canvas: warm ivory ground
  surface: "#ffffff"        # --surface: elevated surfaces and menus
  surface-quiet: "#ecebe6"  # --surface-quiet: row hover, active filter, search input
  fg: "#1d1d1f"             # --ink: graphite primary text
  fg-muted: "#4a4a50"       # --ink-secondary: summaries and controls
  fg-faint: "#5a5a60"       # --ink-tertiary: paths, origins, timestamps (AA+ on all light surfaces)
  border: "#e0dfda"         # --rule: single hairlines
  border-strong: "#b4b3ad"  # --rule-strong: control outlines
  danger: "#c0341d"         # --critical: offline or failure state
  warning: "#9a5300"        # --attention: archived or stale notice
  success: "#17693f"        # --positive: running or hosted state dot
typography:
  title:   { fontFamily: system-ui, fontSize: 30px, fontWeight: 650, lineHeight: 1.2 }
  heading: { fontFamily: system-ui, fontSize: 18px, fontWeight: 650, lineHeight: 1.25 }
  row:     { fontFamily: system-ui, fontSize: 16px, fontWeight: 500, lineHeight: 1.35 }
  meta:    { fontFamily: system-ui, fontSize: 13px, fontWeight: 400, lineHeight: 1.45 }
layout:
  page: 840px               # --page-width: calm single-column launcher measure
  gutter: 24px
rounded:
  sm: 4px
  control: 6px
  container: 12px
spacing:
  1: 4px
  2: 8px
  3: 12px
  4: 16px
  5: 24px
  6: 32px
---

# Personal application directory design contract

Before any UI change, read this contract and follow the `interface-design` skill.
Style values live in `assets/tokens.css`.

## Direction and posture

A calm, mobile-first application launcher in the workstation's ivory-and-graphite
visual language: warm ivory ground (`#f6f5f1`), neutral graphite ink (`#1d1d1f`),
semibold sans-serif titles, fine hairline dividers, and zero decorative card chrome.
Transient launcher posture: open on phone or desktop, locate the desired personal
application in under two seconds, tap to launch, and stay out of the way.

This surface is deliberately separate from the Status review page (`/status`):
Status is an inbox for triage and decisions (sharing Ribbon Field's origin so
paired browsers can resolve asks); this directory is a launcher shelf on its own
tailnet origin (`:8447`) so agent-built personal web applications are isolated
from Ribbon Field's privileged session.

## Palette and typography

Inherits the workstation ivory-and-graphite tokens verbatim:
- Light theme: `#f6f5f1` canvas, `#ffffff` surfaces, `#ecebe6` quiet controls,
  `#1d1d1f` ink, `#4a4a50` secondary, `#5a5a60` tertiary, `#e0dfda` hairlines.
- Dark theme (`prefers-color-scheme: dark`): `#141416` canvas, `#1c1c1f` surface,
  `#2a2a2e` quiet controls, `#ededee` ink, `#c4c4c9` secondary, `#a8a8ae` tertiary.
- Accent blue (`#2c56c4` / `#93b2fb`) is reserved for focus rings, active filter
  state, and inline links. Semantic green (`#17693f` / `#6fcf97`) appears only on
  the 7 px availability dot for running/hosted applications; semantic red appears
  only for error banners or offline markers.
- No gradients, no glow, no decorative icons per row, no badge walls. System
  sans-serif throughout; monospace only for paths and ports.

## Conceptual model

### Objects

| Object | Key attributes | Actions |
| --- | --- | --- |
| Application | title, summary, origin kind (`Hosted`, `Tailnet service`, `Status document`), availability (`Hosted`, `Running`, `Offline`), address, pinned, archived, last opened time, open count | Open, Pin / Unpin, Promote to host (Status documents), Rename, Copy link, Archive / Restore |
| Application viewport (`/open/<id>`) | hosted or proxied application frame, title, back link to directory, direct-address escape link | Return to directory, Open direct (for standalone Home Screen install) |

### Lexicon

| Term | Means | Avoid |
| --- | --- | --- |
| Hosted | Static HTML/assets served directly by this directory on `:8447` | deployed, widget |
| Tailnet service | Local web server exposed via `tailscale serve` | port app, tunnel |
| Status document | Interactive HTML document published inside a Status delivery or report | attachment, report app |
| Promote | Copy a Status interactive document onto the `:8447` host as a hosted application | fork, import |

## Layout and hierarchy

1. **Ruled header**: Title (`Applications`) with active count on the baseline;
   quiet utility links (`Status`, `Ribbon Field`) and `Refresh` + `Search` on the
   right. On phones, header stays compact (56 px) with 44 px touch targets.
2. **Quiet filter strip**: Flat token-styled pills (`All`, `Hosted`, `Services`,
   `Documents`) that scroll horizontally on narrow viewports without wrapping.
3. **Sections (ordered by utility, not creation spam)**:
   - **Pinned**: Shown first whenever at least one application is pinned.
   - **Active**: Hosted applications and running Tailnet services, ordered by
     most recently opened then recency.
   - **From Status**: Interactive documents discovered from Status deliveries and
     operation reports, newest first, with a one-tap option to pin or promote.
   - **Offline and archived**: Native `<details>` disclosure collapsed by default
     (auto-opens when searching) holding unreachable Tailnet routes and archived
     applications so seasonal or dead routes never clutter the shelf.
4. **Row grammar**:
   - Single 7 px availability dot in a 16 px left gutter.
   - One 16 px medium-weight title line + right-aligned quiet timestamp/usage cue.
   - One 14 px secondary line carrying source/path in quiet ink and optional
     summary (clamped to one line on desktop, two on phone).
   - Row utility actions (`Pin`, `More` menu for Rename / Promote / Copy link /
     Archive) sit cleanly on the trailing edge with 44 px touch targets on phone
     and quiet hover/focus reveal on desktop.
5. **Hosted application viewer (`/open/<id>`)**:
   - Slim 44 px top bar (`← Applications`, centered title, `Direct ↗`) over a
     `100dvh - 44px` full-bleed same-origin iframe so iOS standalone PWA users
     always retain navigation back to the directory.

## States

Default, loading, empty, search-no-match, offline-service, error banner with
retry, and dark/light themes at 390 px phone and 1280 px desktop viewports are
verified with headless browser captures. Reduced motion disables transitions.

## Decision record

- 2026-12-02: **Initial directory contract.** Established on a dedicated tailnet
  port (`:8447`) to isolate agent-built personal web applications from Ribbon
  Field's origin (`:443`) while preserving Status's shared-origin integration
  with Ribbon Field. Adopted the workstation ivory-and-graphite palette so the
  launcher feels native alongside Status. Added `/open/<id>` navigation chrome
  for hosted apps to avoid the iOS standalone PWA trapped-page defect.
