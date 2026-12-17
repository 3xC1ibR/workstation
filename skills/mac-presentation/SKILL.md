---
name: mac-presentation
description: Bring an App Hub destination, HTTPS page, local document or installed application to the foreground on the local Mac. Use for a requested screen presentation or an authorized intervention.
---

# Mac presentation

Run `~/.agents/skills/mac-presentation/scripts/present.py` on the target Mac, or its installed alias `mac-presentation`. Requires uv with Python 3.12 installed and a logged-in, unlocked graphical session. No resident process is needed.

Use `--check` to resolve a destination and test the session without opening anything. Remove it to present once. Use the relevant caller's interruption rules immediately before delivery. Opening an app can shift keyboard focus. Leave active work undisturbed unless a foreground change is intended.

```sh
mac-presentation --check --app aos
mac-presentation --check --url 'https://example.org/reading#introduction'
mac-presentation --check --file "$HOME/Documents/agenda.pdf"
mac-presentation --check --bundle-id com.apple.Calculator
```

For an App Hub ID, use the active catalog on localhost port 8768. For a page section use its complete HTTPS URL. Use trusted, display-only destinations. Keep credentials out of arguments. Local files may be documents, images or HTML.

The JSON receipt reports `ready` for a check or `foreground` when the intended handler is frontmost after the open request. A foreground application alone cannot establish the selected tab, a successful render or human attention. Check destination-specific evidence when needed. `unavailable` means no launch was attempted. `unverified` means the command could have taken effect. Inspect before retrying. The last 250 failures are in `~/.local/state/mac-presentation/failures.sqlite3`.
