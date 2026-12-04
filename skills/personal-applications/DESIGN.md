---
name: Personal application directory
colors:
  primary: "#1d1d1f"        # --action: primary graphite control (ink-white in dark)
  accent: "#2c56c4"         # --accent: links and keyboard focus
  bg: "#f6f5f1"             # --canvas: warm ivory ground
  surface: "#ffffff"        # --surface: elevated surfaces and menus
  surface-quiet: "#ecebe6"  # --surface-quiet: row hover and quiet controls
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

A calm, standalone, mobile-first application launcher in the workstation's
ivory-and-graphite visual language: warm ivory ground (`#f6f5f1`), neutral
graphite ink (`#1d1d1f`), semibold sans-serif titles, fine hairline dividers,
and zero decorative card chrome. Transient launcher posture: open on phone or
desktop, locate the desired application in under two seconds, tap to launch, and
stay out of the way.

This directory is an independent service on its own tailnet origin (`:8447`)
with zero runtime coupling to any other workstation surface.

## Palette and typography

Inherits the workstation ivory-and-graphite tokens verbatim:
- Light theme: `#f6f5f1` canvas, `#ffffff` surfaces, `#ecebe6` quiet controls,
  `#1d1d1f` ink, `#4a4a50` secondary, `#5a5a60` tertiary, `#e0dfda` hairlines.
- Dark theme (`prefers-color-scheme: dark`): `#141416` canvas, `#1c1c1f` surface,
  `#2a2a2e` quiet controls, `#ededee` ink, `#c4c4c9` secondary, `#a8a8ae` tertiary.
- Accent blue (`#2c56c4` / `#93b2fb`) is reserved for focus rings and inline
  links. Semantic green (`#17693f` / `#6fcf97`) appears only on the 7 px
  availability dot for running or hosted applications; semantic red appears only
  for error banners or destructive menu actions.
- No gradients, no glow, no decorative icons per row, no badge walls. System
  sans-serif throughout; monospace only for paths and ports.

## Conceptual model

### Objects

| Object | Key attributes | Actions |
| --- | --- | --- |
| Application | title, summary, availability (`Hosted`, `Running`, `Offline`), address, pinned, archived, last opened time, open count | Open, Pin / Unpin, Rename, Copy link, Open direct (when a direct address is available), Archive / Restore |
| Application viewport (`/open/<id>`) | hosted or proxied application frame, title, back link to directory, direct-address escape link | Return to directory, Open direct (for standalone Home Screen install) |

### Lexicon

| Term | Means | Avoid |
| --- | --- | --- |
| Hosted | Static HTML/assets served directly by this directory on `:8447` | deployed, widget |
| Tailnet service | Local web server exposed via `tailscale serve` | port app, tunnel |

## Layout and hierarchy

1. **Ruled header**: Title (`Applications`) with active count on the baseline
   and a quiet `Refresh` button on the right, followed by a single search field.
   No source-mechanics filter tabs that split apps by hosting implementation.
2. **Sections (ordered by utility)**:
   - **Pinned**: Shown first whenever at least one application is pinned.
   - **All applications**: Every active hosted application and running Tailnet
     service in one unified list, ordered by most recently opened then recency
     and title. When no items are pinned, the list renders directly below the
     header rule without a redundant heading.
   - **Offline and archived**: Native `<details>` disclosure collapsed by default
     (auto-opens when searching) holding unreachable Tailnet routes and archived
     applications so seasonal or dead routes never clutter the shelf.
3. **Row grammar**:
   - Single 7 px availability dot in a 16 px left gutter.
   - One 16 px medium-weight title line + right-aligned quiet timestamp/usage cue.
   - One 14 px secondary line carrying address/path in quiet ink and optional
     summary (clamped to one line on desktop, two on phone).
   - Row utility actions (`Pin`, `More` menu for Rename / Open direct / Copy link
     / Archive) sit cleanly on the trailing edge with 44 px touch targets on
     phone and quiet hover/focus reveal on desktop.
4. **Hosted application viewer (`/open/<id>`)**:
   - Slim 44 px top bar (`← Applications`, centered title, `Direct ↗`) over a
     `100dvh - 44px` full-bleed same-origin iframe so iOS standalone PWA users
     always retain navigation back to the directory.

## States

Default, loading, empty, search-no-match, offline-service, error banner with
retry, and dark/light themes at 390 px phone and 1280 px desktop viewports are
verified with headless browser captures. Reduced motion disables transitions.

## Decision record

- 2026-12-02: **Initial directory contract.** Established on a dedicated tailnet
  port (`:8447`) to isolate agent-built personal web applications from port `443`
  origins. Adopted the workstation ivory-and-graphite palette and `/open/<id>`
  navigation chrome so iOS standalone PWA users always retain a way back.
- 2026-12-02: **Standalone decoupling and unified list.** Removed all Status
  inbox discovery, header links, and source-filter pills (`Hosted` / `Services`
  / `From Status`). Users should see all their applications in one unified shelf
  with search, without hosting-implementation tabs or coupling to another app.
