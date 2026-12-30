---
name: ipad-presentation
description: Bring an App Hub artifact or installed app to the foreground on a paired iPad from a Mac over Wi-Fi or USB. Can also request an HTTPS page in Safari. Use for a requested screen presentation or an authorized intervention.
---

# iPad presentation

Run `~/.agents/skills/ipad-presentation/scripts/present.py` or its installed alias `ipad-presentation` on the paired Mac. Requires uv with Python 3.12 installed, Xcode, an unlocked iPad with Developer Mode enabled, and USB or a reachable local network. Pairing and security settings belong to the owner.

Use `--check` to test readiness without launching anything. Remove it to present once. Add `--device 'Exact iPad name'` if several are paired. Only an iPad is eligible. Apply the caller's interruption rules just before delivery. Never infer use from reachability.

Taking over the screen is allowed, including while the user is using it. The user wants agents to do this, and to see what they are doing first so they can choose the moment. Run `--check` and read `home`: whether Adaptive Home is in front, the kind of screen (`browser` is its Attention Browser, `reading` an article, `board` the main page) and the seconds since the last touch. Weigh that against what you are bringing. `in_use` is information, not a refusal. With another app in front, use is unknown.

```sh
ipad-presentation --check --app aos
ipad-presentation --check --bundle-id com.apple.calculator
ipad-presentation --check --url 'https://example.org/reading'
```

Prefer `--app` for a published artifact. Supply its active App Hub catalog ID, without a path or fragment. The Mac checks the local catalog on port 8768. The iPad also needs access to the destination over the private network. For native launches use the exact bundle ID. For public pages, Safari URL handling is best effort. Keep credentials out of arguments.

Read the JSON receipt. `ready` is a non-presenting check. `accepted` means the OS accepted the launch. `opened` also means the catalog recorded a new open of this ID since dispatch. That counter is shared across devices. Neither proves visible content or attention. `unavailable` means no launch was attempted. `unverified` means it could have taken effect. Check before a retry or fallback. The last 250 failures are in `~/.local/state/ipad-presentation/failures.sqlite3`.
