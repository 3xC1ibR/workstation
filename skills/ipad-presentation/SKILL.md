---
name: ipad-presentation
description: Bring an App Hub artifact or installed app to the foreground on a paired iPad from a Mac over Wi-Fi or USB. Can also request an HTTPS page in Safari. Use for a requested screen presentation or an authorized intervention.
---

# iPad presentation

Run `~/.agents/skills/ipad-presentation/scripts/present.py` or its installed alias `ipad-presentation` on the paired Mac. Requires uv with Python 3.12 installed, Xcode, an unlocked iPad with Developer Mode enabled, and USB or a reachable local network. Pairing and security settings belong to the owner.

Use `--check` to test readiness without launching anything. Remove it to present once. Add `--device 'Exact iPad name'` if several are paired. Only an iPad is eligible. Apply the caller's interruption rules just before delivery. Never infer use from reachability.

The command does not take the screen while the user is using Adaptive Home on the iPad, including its Attention Browser. It returns `in_use` with the screen's kind and the seconds since the last touch. Publish the item in Home instead, where it can appear as a pop-up without closing what they are reading. Add `--requested` only when the user asked to see this on the iPad now. `home` in a receipt says only whether Home is in front. With another app in front, use is unknown.

```sh
ipad-presentation --check --app aos
ipad-presentation --check --bundle-id com.apple.calculator
ipad-presentation --check --url 'https://example.org/reading'
```

Prefer `--app` for a published artifact. Supply its active App Hub catalog ID, without a path or fragment. The Mac checks the local catalog on port 8768. The iPad also needs access to the destination over the private network. For native launches use the exact bundle ID. For public pages, Safari URL handling is best effort. Keep credentials out of arguments.

Read the JSON receipt. `ready` is a non-presenting check. `accepted` means the OS accepted the launch. `opened` also means the catalog recorded a new open of this ID since dispatch. That counter is shared across devices. Neither proves visible content or attention. `unavailable` means no launch was attempted. `unverified` means it could have taken effect. Check before a retry or fallback. The last 250 failures are in `~/.local/state/ipad-presentation/failures.sqlite3`.
