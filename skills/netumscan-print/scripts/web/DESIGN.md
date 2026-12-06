# Bedside Printer page: design contract

Before changing `index.html`, `app.css` or `app.js`, read this file and follow the interface-design skill: use tokens, render the states and look at the screenshots.

## Job and posture

This is a transient, single-purpose phone tool. You open it from the iPhone home screen, type a note, check the preview and tap Print. It has to read at a glance, and one-handed. The primary element is the **Print** button. The preview is secondary, and everything else is tertiary.

## Conceptual model

- **Note:** text, an optional picture, and three text settings:
  - typeface: Plain, Cute or Typewriter;
  - size: S, M, L or XL, which are 24, 32, 44 and 64 dots;
  - alignment: left or centre. Checklist items and bullets stay left-aligned.
- **Text lines:** `# ` prints as a heading (bold, 1.3x), `[ ] ` and `[x] ` as an empty or ticked box, and `- ` as a bullet, each with a hanging indent. The Checklist tool turns the selected lines into `[ ] ` items, or back.
- **Picture:** one picture per note, printed edge to edge at 576 dots above the text, which becomes its caption. It comes from the photo library, the camera, a file, a paste or a drop. It has two settings:
  - style: **Photo** (the tones hand-tuned for this printer in Print Composer, then Atkinson dithering) or **Text** (a sharp threshold for screenshots, documents and drawings; a mostly dark picture is inverted so it prints as dark marks on paper). The page suggests a style from the picture and you can change it;
  - brightness: five steps, Darker and Lighter.
  The picture is kept at printer width in IndexedDB, for the draft and for each recent note.
- **Preview:** the exact 1-bit, 576-dot image that will print. It is never an approximation.
- **Print:** one job, with a new Job-Id generated in the browser. If the response is lost, the page queries that Job-Id instead of resubmitting.
- **Printer status:** ready, quiet hours, busy, a fault, unreachable, or this device not allowed.
- **The line:** one line of text above the Print button, which carries every state, in this order:
  1. The last print's outcome. It stays until the note changes.
  2. A reason the note can't print. An empty editor with a ready printer reads "Ready · add a note or picture".
  3. The printer status followed by the note's length, as in "Ready · 31 mm".
  A successful print reads "Printed · 27 mm" in primary ink and semibold, after a check mark. Errors use `--danger`. The page has no header, status dot or separate caption.
- **Recent:** the last 15 notes sent from this device, stored in its `localStorage` (their pictures in IndexedDB). Tapping one loads it, picture included, into the editor. It never prints directly.

## Tokens

Tokens are defined in `app.css` `:root`, in a light set and a dark set. Neutrals are hue-free greys; Ronnie rejected tinted palettes. The only hue is `--danger`, used for errors only. The UI uses the system sans-serif. The typeface labels on the segmented control are set in their own faces.

- `--page` is the work surface (#f2f2f2 light, #141414 dark). The composer and phone dock use `--surface` (#ffffff / #202020). Recent sits directly on the page. Paper uses `--paper` (#ffffff) with a `--paper-edge` hairline and a maximum display width of `--paper-width` (320 px).
- `--button`, `--button-edge` and `--button-ink` define the armed action. At night these are #545454, #545454 and #fafafa: a dim fill with no bright ring, so the paper stays the only bright area. Disabled Print is an outline in `--rule` with `--disabled-ink` (#686868 light, #959595 dark), so it does not match the filled Picture button. Print and the Picture button are 54 px tall.
- The Picture button has a fixed width (`--picture-button`, 124 px) whether it reads Picture or Replace, so Print never moves.
- `--related`, `--inset` and `--section` define 8, 16 and 24 px spacing. The phone gutter is 20 px. The composer has a 16 px radius, the segmented controls 8 px and the paper square corners.
- Text sizes follow the device's root size. The editor uses 1.125 rem, Print and the Recent heading 1.0625 rem, controls and history .9375 rem, and metadata .8125 rem.
- At 720 px the workspace and history occupy separate columns in a 3:2 ratio. The dock stays aligned with the workspace. Long history titles can wrap in the side column.

## Signature details

- The preview is the printed strip itself: a 1-bit canvas on white with straight edges, because the printer's auto-cutter makes a straight cut. It has a hairline edge, and stays white in dark mode because it is paper.
- Labels for the typeface choices are set in that typeface.
- In dark mode the Print button is a dark grey fill with a light label, so the paper stays the only bright area at the bedside.
- The empty note field reserves `--note-min` (the larger of 4.2 em and 18% of the viewport) and grows to 30% of the viewport. With a picture attached it shrinks to a caption line.
- The composer's tool row holds two labelled tools: the Aa formatting disclosure, whose summary names the typeface and size ("Plain · M"), and Checklist. Typeface, size and alignment open beneath it.
- The dock holds the line, the Picture button and Print, so the two actions that start and finish a job sit in the thumb zone. An attached picture shows as a thumbnail in the Picture button, which then reads Replace.
- Picture settings sit under the paper they change: Style (Photo or Text) and a Brightness stepper (Darker, five marks, Lighter; the current mark is filled and the others are rings), then Remove picture, aligned left.
- Recent rows are unboxed and share one leading edge. A picture note shows a trailing 28 px thumbnail before its time.

## Never

- Inline scripts or styles that the Content Security Policy would have to allow.
- Printing from the Recent list without the editor in between.
- Automatic retries or resubmission after an uncertain result.
- New colours outside the tokens, and decorative gradients or glows.
- Receipt props: torn or zig-zag edges, or heavy shadows.

## Decision log

- 2026-12-05: The shared Feedback link opens the private application hub's bug
  and feature form in a separate tab. It stays above the print dock, with 128 px
  clearance, and introduces no printer API access or inline application code.

- 2026-12-04: First version. It is served by the Pi print server instead of `:8447`, so the phone's own tailnet identity is the sender and the Mac does not need to be awake. It is registered in the personal applications launcher as a link.
- 2026-12-04: A blind critique scored the first version 6/10, and these changes followed:
  - The zig-zag edge, the placeholder and the header row were removed.
  - The status and the note's length moved into the line.
  - The Print button was dimmed in dark mode.
  - The caption contrast was raised (`--ink-3` #6b6b6b light, #9a9a9a dark).
  - The note field now grows with its text.
- 2026-12-04: Pictures and lists. Ronnie wants to print "anything", and a phone screenshot is the universal way to capture anything; at 576 dots an iPhone screenshot's body text stays readable. The note field became a composer with two tools (Checklist and Picture); picture settings appear only while a picture is attached.

- 2026-12-04: Installed editor. Typeface, size and alignment share the 44-point touch target. The editor shell can reopen offline with the local draft. Readiness and job submission always consult the printer service.
- 2026-12-05: Design hill climb (blind two-critic scoring, Codex and Claude; record in `/opt/projects/out/bedside-printer-climb-2026-12-04/.design/hill-climb/`). The phone now follows the physical sequence of writing, proofing on paper and printing: a composer sheet, paper immediately below that collapses completely when empty, then Recent; at tablet width Recent sits beside the working column. Formatting moved behind the Aa disclosure. Picture and Print share the dock, and picture settings sit under the paper. A round that hid Replace and Remove in a menu lost clarity and was reverted; picture actions stay in view. Scores: 7.15 at the start, 7.90 after the three-way tournament, 7.95, then 8.15. The last refinement round (shorter empty note, #808080 dark Print edge) was reverted: the critics split on both changes, which marked a plateau.
