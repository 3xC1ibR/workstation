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
  2. A reason the note can't print.
  3. The printer status followed by the note's length, as in "Ready · 31 mm".
  The page has no header, status dot or separate caption.
- **Recent:** the last 15 notes sent from this device, stored in its `localStorage` (their pictures in IndexedDB). Tapping one loads it, picture included, into the editor. It never prints directly.

## Tokens

Tokens are defined in `app.css` `:root`, in a light set and a dark set. Neutrals are hue-free greys; Ronnie rejected tinted palettes. The only hue is `--danger`, used for errors only. The UI uses the system sans-serif. The typeface labels on the segmented control are set in their own faces.

## Signature details

- The preview is the printed strip itself: a 1-bit canvas on white with straight edges, because the printer's auto-cutter makes a straight cut. It has a hairline edge and a 1 px shadow, and stays white in dark mode because it is paper.
- Labels for the typeface choices are set in that typeface.
- In dark mode the Print button is a dark grey fill with a light label, so the paper stays the only bright area at the bedside.
- The note field grows with its text, between 104 px and 30% of the screen height.

## Never

- Inline scripts or styles that the Content Security Policy would have to allow.
- Printing from the Recent list without the editor in between.
- Automatic retries or resubmission after an uncertain result.
- New colours outside the tokens, and decorative gradients or glows.
- Receipt props: torn or zig-zag edges, or heavy shadows.

## Decision log

- 2026-12-04: First version. It is served by the Pi print server instead of `:8447`, so the phone's own tailnet identity is the sender and the Mac does not need to be awake. It is registered in the personal applications launcher as a link.
- 2026-12-04: A blind critique scored the first version 6/10, and these changes followed:
  - The zig-zag edge, the placeholder and the header row were removed.
  - The status and the note's length moved into the line.
  - The Print button was dimmed in dark mode.
  - The caption contrast was raised (`--ink-3` #6b6b6b light, #9a9a9a dark).
  - The note field now grows with its text.
- 2026-12-04: Pictures and lists. Ronnie wants to print "anything", and a phone screenshot is the universal way to capture anything; at 576 dots an iPhone screenshot's body text stays readable. The note field became a composer with two tools (Checklist and Picture); picture settings appear only while a picture is attached.
