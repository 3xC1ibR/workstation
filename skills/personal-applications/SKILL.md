---
name: personal-applications
description: Publish, register, host, and manage personal web applications on Ronnie's private tailnet directory (:8447) so they appear automatically in his phone PWA launcher without touching Ribbon Field's origin. Use whenever building or updating a personal tool, dashboard, viewer, or utility web application for Ronnie's own use, or when operating the personal application directory service.
---

# Personal Applications

Publish personal web applications through one atomic command so hosting and
registration happen together, isolated on `https://rs-macbook-pro.tailffa31c.ts.net:8447`
(separate from Ribbon Field and Status on port `443`).

Do **not** manually invent a custom `LaunchAgent` plist and a new `tailscale serve`
path on port `443` for a personal single-user tool when this host can serve or
proxy it.

## Publish a static web application (default for single-file HTML or static builds)

```sh
personal-applications publish <identifier> <file-or-directory> \
  --title "Human-Readable Title" \
  --summary "One-sentence description" \
  --category life
```

- `<identifier>` must be lowercase ASCII letters, digits, and hyphens (for
  example `chicago-happenings`, `film-picker`, `morning-preview`).
- If `<file-or-directory>` is a single `.html` file, it is published as
  `index.html`. If it is a directory, it must contain `index.html`; `.git`,
  `node_modules`, and `__pycache__` are excluded automatically.
- Re-publishing the same `<identifier>` atomically updates the site while
  preserving pinned status, usage history, and persisted application state.
- The command prints the live tailnet URL (`https://<host>:8447/applications/<identifier>/`)
  and the directory viewer URL (`https://<host>:8447/open/<identifier>`).

### Built-in JSON state storage for static applications

Any static application hosted on `:8447` gets zero-backend persistence across
Mac and phone out of the box via same-origin JSON endpoints (up to 256 KB per
application):

```js
// Read state (returns { state: <object|null>, saved_at, revision })
const current = await fetch("/api/applications/<identifier>/state").then(r => r.json());

// Save state (replaces stored JSON value atomically)
await fetch("/api/applications/<identifier>/state", {
  method: "PUT",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ state: myState })
});
```

Use this instead of writing a custom backend server solely to save user
preferences, bookmarks, or shortlist state.

## Register a backend-served application

When an application genuinely needs its own local HTTP server (for example a
Python or Node API), register it once:

```sh
# Proxy through :8447/proxy/<identifier>/ (isolates from Ribbon Field; requires relative asset paths)
personal-applications register <identifier> --port 8820 --proxy \
  --title "Application Title" --summary "What it does"

# Or link an existing tailnet address directly (for legacy port-443 routes)
personal-applications register <identifier> --url https://rs-macbook-pro.tailffa31c.ts.net/mandarin \
  --title "Mandarin Acquisition" --summary "Daily Mandarin practice" --pin
```

## Promote an interactive document from Status

To graduate a self-contained `interactive.html` delivery or report from Status
into a standalone hosted application on `:8447`:

```sh
personal-applications promote <delivery-or-report-id> --id <identifier> --title "Title" --pin
```

## Automatic discovery

Even without explicit registration, the directory automatically discovers:
1. Active `tailscale serve` routes (excluding Ribbon Field `/` and Status
   `/status`, which appear as header links) with live TCP health probes and
   page `<title>` inspection. Unreachable routes sink into the collapsed
   *Offline and archived* section.
2. Interactive HTML documents from `~/.local/state/agent-status/inbox/`
   (deliveries and operation reports), linked directly back to Status so
   Status's Ribbon Field ask/reply controls remain untouched.

## Directory management and service operation

```sh
personal-applications list
personal-applications pin <identifier>
personal-applications unpin <identifier>
personal-applications archive <identifier>
personal-applications remove <identifier>

# Service management (macOS LaunchAgent: com.workstation.personal-applications)
personal-applications status
personal-applications start
personal-applications install --public-url https://rs-macbook-pro.tailffa31c.ts.net:8447
```

Runtime state lives outside Git in `~/.local/state/personal-applications/`
(overridable via `PERSONAL_APPLICATIONS_HOME`). Never commit runtime state,
logs, or user data to `workstation`.
