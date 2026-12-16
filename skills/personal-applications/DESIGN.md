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
  success: "#354d99"        # --positive: running or hosted state dot
typography:
  title:   { fontFamily: system-ui, fontSize: 30px, fontWeight: 650, lineHeight: 1.2 }
  heading: { fontFamily: system-ui, fontSize: 18px, fontWeight: 650, lineHeight: 1.25 }
  label:   { fontFamily: system-ui, fontSize: 13px, fontWeight: 500, lineHeight: 16px }  # icon labels (12.5px/15px phone, 11px/13px dock)
  meta:    { fontFamily: system-ui, fontSize: 13px, fontWeight: 400, lineHeight: 1.45 }
layout:
  page: 856px               # max launcher column: --grid-columns (6) x --tile-track (132px) + insets
  operations: 1040px        # --operations-width: Operations record column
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

A calm, standalone, mobile-first **launcher of application icons** in the workstation's
ivory-and-graphite visual language: warm ivory ground (`#f6f5f1`), neutral graphite
ink (`#1d1d1f`), system sans-serif labels, and hue-free chrome. It reads like a
phone Home Screen: icons first, names under them, nothing else on the face.
Transient launcher posture: open on phone or desktop, recognize the wanted icon in
under two seconds, tap, leave.

This directory is an independent service on its own tailnet origin (`:8447`)
with zero runtime coupling to any other workstation surface.

## Palette and typography

Inherits the workstation ivory-and-graphite tokens verbatim:
- Light theme: `#f6f5f1` canvas, `#ffffff` surfaces, `#ecebe6` quiet controls,
  `#1d1d1f` ink, `#4a4a50` secondary, `#5a5a60` tertiary, `#e0dfda` hairlines.
- Dark theme (`prefers-color-scheme: dark`): `#141416` canvas, `#1c1c1f` surface,
  `#2a2a2e` quiet controls, `#ededee` ink, `#c4c4c9` secondary, `#a8a8ae` tertiary.
- Chrome (search, shelf, dock, menus, toggles) stays hue-free. Accent blue
  (`#2c56c4` / `#93b2fb`) is reserved for focus rings and inline links. Semantic
  red (`--critical`) marks only the destructive Archive action and error banners.
- **Icon art is content and may carry color.** An application's own icon is shown
  as declared. Generated fallback tiles stay neutral (one fill per theme).
- System sans-serif throughout; monospace only for paths in the action menu header.

## Conceptual model

### Objects

| Object | Key attributes | Actions |
| --- | --- | --- |
| Application | title, short label, icon (declared or generated), summary, availability (`Hosted`, `Running`, `Offline`), address, pinned, archived, last opened time, open count | Open, Pin / Unpin, Rename, Copy link, Open direct (when a direct address is available), Archive / Restore |
| Application icon | declared by the application (`apple-touch-icon`, `icon` link, or a conventional file at a hosted site root) and served from `/api/icons/<id>`; otherwise a generated monogram tile | none (set by the application) |
| Application viewport (`/open/<id>`) | hosted or proxied application frame, title, back link to directory, direct-address escape link | Return to directory, Open direct (for standalone Home Screen install) |
| Job (a LaunchAgent in `~/Library/LaunchAgents`) | name, label, kind (`Service`, `Scheduled`, `On demand`), state (`Running · PID`, `Scheduled`, `Idle`, `Stopped`, `Failed · exit N`), schedule, project, ports and applications it serves, language model configuration, log | Run now, Restart, Stop (two-step), Resume, Show log |
| Application record (Operations) | the application above plus kind (`Service`, `Page`, `Artifact`, `No web interface`), health, repository or source, expiry, definition-of-done findings | Open, reveal its jobs |

### Lexicon

| Term | Means | Avoid |
| --- | --- | --- |
| Hosted | Static HTML/assets served directly by this directory on `:8447` | deployed, widget |
| Tailnet service | Local web server exposed via `tailscale serve` | port app, tunnel |
| Dock | The pinned applications group (bottom of the phone screen, top shelf on desktop) | favorites bar |
| Job | One LaunchAgent the user owns | daemon (in UI copy), plist, agent |
| Stopped | Unloaded with `launchctl bootout`; stays off until Resume | paused, disabled, killed |
| Protected core service | This directory and Status: restart only, never Stop | locked, system |
| Needs attention | Failed or stopped jobs and unreachable services, listed first | errors, alerts |

## Layout and hierarchy

1. **Launcher bar**: one search field (placeholder `Search`, labelled "Search
   applications") and a square icon-only Refresh button whose edge meets the
   shelf's right edge. No visible page title, no
   counts, no helper copy. Typing anywhere starts a search; Enter opens the first
   result; Escape clears.
2. **Pinned applications (Dock)**:
   - Phone (≤ 640 px): a floating dock fixed in the thumb zone above the safe area,
     five equal slots (about 66 px at 390 px wide), icon plus a short label that
     wraps to at most two lines between words.
   - Desktop: a white shelf card at the top of the centered column, sharing the
     grid's columns and right edge.
   - The dock is first in DOM order and labelled "Dock" for assistive technology.
3. **All applications**: an icon grid (4 columns on phone; centered
   132 px tracks of 84 px icons on desktop, up to six per row) ordered by most recently opened,
   then recency and title. Labels sit under icons, wrap to at most two lines,
   and reserve two lines so rows stay aligned.
4. **Offline and archived**: a quiet secondary-ink disclosure
   ("Offline and archived · N") below the grid, collapsed by default and opened
   automatically while searching; its tiles are dimmed.
5. **Icon grammar**:
   - Rounded-square tiles (continuous corner ratio token `--icon-corner`) with a
     1 px inset hairline on every tile so light tiles never dissolve into the page.
   - Declared icons render as `<img src="/api/icons/<id>?v=…">`. Art drawn on a
     transparent field (a disc, a mark) sits on a tile filled with its own color.
   - Generated fallback: one neutral fill per theme with a monogram from the
     short label (one or two letters, a CJK first character, or a short numeral).
6. **Short labels**: derived from the title (the part after ` | `, else the part
   before ` · `, ` — `, or `:`). The full title is always in `aria-label`, the
   tooltip, and the action menu header.
7. **Per-application actions**: desktop shows a corner `…` button on hover or
   focus and supports right-click; touch uses a long-press (480 ms) that lifts
   the icon over a dimmed page. The popover header carries the full title, last
   opened time, and path; Archive is last, in red, after a separator.
8. **Hosted application viewer (`/open/<id>`)**: slim 44 px top bar
   (`← Applications`, centered title, `Direct ↗`) over a `100dvh - 44px`
   full-bleed same-origin iframe so iOS standalone users always retain a way back.

9. **Operations view (`/operations`)**: the accounting and control surface, reached from
   a square icon-only `Operations` button (pulse glyph) in the launcher bar between search
   and the bell. Nothing else on the launcher face changes, and the launcher fetches no
   operations data.
   - Header: `‹ Applications` back link and Refresh on one line, the `Operations` title
     (title token) beneath.
   - A two-segment control (`Jobs N` · `Applications N`, hash-addressable) and a Filter
     field share one row on desktop and stack full width on phone.
   - One summary line of counts in secondary ink; only failures use `--critical`, only
     stopped jobs use `--attention`.
   - Records are ruled rows in white cards grouped under headings. `Needs attention`
     comes first, its card marked by a 3 px `--critical` leading rule; then Jobs group by
     kind (Services, Scheduled, On demand) and Applications by kind (Services, Pages,
     Artifacts by expiry, No web interface). Third-party jobs and archived or expired
     pages sit in collapsed disclosures.
   - Desktop rows are a grid (status dot, name over label, then State · Schedule · Model
     or Health · Last opened · Definition of done); the first group heading carries the
     column labels on the same grid. Rows show exceptions, not repetition: `Running`
     without the PID, empty cells where nothing applies. Phone rows fold the columns
     into one tertiary line under the name and keep the dot and chevron; rows are at
     least 60 px tall.
   - Status dots: `--positive` running or reachable, `--critical` failed or unreachable,
     a hollow `--attention` ring for stopped, `--rule-strong` for scheduled and idle.
   - A row expands in place (`<details>`): actions first, then a term/value list that
     omits what the row already says; paths use monospace. Actions are equal outline
     buttons (44 px on phone); Stop is red text, 128 px wide, and needs a second tap
     within 4 s (`Confirm stop`, filled red). Protected and third-party jobs say why
     their actions are limited. Show log opens the last 40 lines in a quiet inset.
     Definition-of-done findings list only warnings and failures, else one summary line.
   - The view reads live state on load, Refresh and return to the tab; it never polls.
     The definition-of-done check loads separately (about 15 s) and fills its column.

## States

Default, loading, empty, search-no-match, offline-service, error banner with
retry, action popover (desktop hover and phone long-press), and dark/light themes
at 390 px phone and 1440 px desktop viewports are verified with deterministic
Playwright captures and functional invariants (see the climb record in
`/opt/projects/out/personal-applications-grid-climb-2026-12-04/`). Reduced motion
disables transitions.

## Decision record

- 2026-12-02: **Initial directory contract.** Established on a dedicated tailnet
  port (`:8447`) to isolate agent-built personal web applications from port `443`
  origins. Adopted the workstation ivory-and-graphite palette and `/open/<id>`
  navigation chrome so iOS standalone PWA users always retain a way back.
- 2026-12-02: **Standalone decoupling and unified list.** Removed all Status
  inbox discovery, header links, and source-filter pills (`Hosted` / `Services`
  / `From Status`). Users should see all their applications in one unified shelf
  with search, without hosting-implementation tabs or coupling to another app.
- 2026-12-04: **Icon launcher replaces the ruled list (user request: "a
  grid/desktop of icons").** The directory discovers and serves each
  application's own icon; applications without one get a neutral monogram tile.
  Chosen by a blind design tournament of three icon-grid directions (Home Screen
  with dock, desktop shelf with edit mode, tile gallery with tinted monograms) and
  two refinement rounds; blind critics scored the launcher 7.60 against 6.10 for
  the list (same blind call). Timestamps, paths, and status dots moved off the face into the action
  menu header. Colored fallback monograms were the runner-up direction and remain
  an option; fallback tiles stay neutral until the user chooses otherwise.
  Search stays at the top on phone; a bottom search bar above the dock (thumb
  reach) is an open option pending a real-device keyboard test.

### Notifications · 2026-12-04

Unread count is an attribute of the application icon. The trailing bell opens the notification drawer for the whole directory. Mute belongs in the existing individual icon menu. The drawer uses the dialog surface, existing control sizes and system color scheme.

### Feedback · 2026-12-16

Every application has a quiet Feedback action. Hosted and proxied documents inherit a shared,
isolated link; standalone web apps use the same SDK and native apps use an existing menu.
The launcher also offers Send feedback in each application's existing action menu, including
offline applications. Feedback opens over the current page in a native modal dialog.
Close restores the previous focus and scroll position. After saving, Done closes the dialog.
The standalone form offers a return link to the source page or application before and after saving.
Use a 44 px target anchored 12 px from the bottom-right corner plus safe-area insets. The SDK
rises above a fixed or bottom-sticky bar under that corner, 12 px clear of it; `data-clearance`
sets a minimum offset. On mobile the SDK tracks the visible edge when browser controls reduce
the space available to a fixed element. Nested drawing documents defer to the
surrounding application's link. The shared form uses the existing directory tokens, one type
selector and one note field, both at least 16 px. It retains drafts and retry IDs, shows saving/error/saved
states, and confirms success only after durable acknowledgement. No counters or badges are
added to the application chrome.

### Operations view · 2026-12-09

The user asked for one place to inspect and control every personal application,
published page and LaunchAgent from phone or desktop, without coupling this plumbing into
Ribbon Field or Stoic. It is a second page of this directory rather than a launcher tab,
so the launcher keeps its icons-only face and loads nothing extra (the 2026-12-02
decision against hosting-implementation tabs stands for the launcher). The page reuses
the launcher's bar buttons, search field, banner, toast and tokens; new tokens are only
the record column widths and heights. Control is same-origin and token protected like
the launcher's mutations. This directory and Status cannot be stopped from the page,
because doing so from a phone would remove the means of restarting them.

### Feedback placement · 2026-12-06

A fixed 88 px phone offset made the Feedback control float above the corner on every app
without a bottom bar (user report from iPhone Safari: "it doesn't sit in the bottom corner,
it like floats"). The control now sits in the corner by default on every viewport. The SDK
measures what occupies the corner (`elementsFromPoint` over the control's corner box) and
rises 12 px above a fixed or bottom-sticky layer no taller than half the viewport. Top-sticky
headers, full-screen scrims and sheets do not move it. This replaces per-app offsets,
including the launcher's 128 px, which also floated on desktop where the dock is a top shelf.

2026-12-14. Use blue for positive state. Application artwork in assets/icons takes precedence for missing or unsuitable site icons. Use the catalog ID as filename, spelling the tailnet prefix as tailnet--. Preserve distinct silhouettes at phone size.

### E-ink display · 2026-12-15

Display is a browser preference in the existing Operations header. One native
select uses Auto, Standard or E-ink. Keep the launcher and app chrome free of
new controls. E-ink uses a white page, solid ink, stronger rules, larger labels
and stationary state changes. Preserve each app's navigation, touch targets
and typography. Use the same display preference across ports on this host.
