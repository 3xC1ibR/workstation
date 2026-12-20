# Personal application interfaces, version 1

The unit of integration is an action a person can finish. Keep the full application independently useful. Let another surface borrow the smallest working part. A host such as Adaptive Home decides when a control is relevant. Only deliberate submissions or separately authorized automation may act.

## Before building

List the user's real tasks, including how to undo, stop or return to normal. For each, identify the owner of state, targets, inputs, observed state, expected effect, conflict check and what the owner can actually verify. Check existing capabilities with `personal-applications interfaces`. Reuse owners rather than copying their preferences or implementing a second writer.

## Four interfaces, one owner

1. **Standalone**. Ship the complete personal workflow through the normal launcher or native entry point. Include manual access even when no prediction exists.
2. **Embeddable components**. Export at least one focused, reusable control and a working host example. A task can be a single button. Render against live owner state. Accept an explicit scope, isolate styles, support touch and keyboard, and return the outcome to the host. Do not make the host reproduce business logic. Loading, resizing, discovery, refreshing, prediction and restoration are read-only. Keep a full-app path. Validate sender, origin, request and message type for cross-window communication. Only import trusted, reviewed code.
3. **Executable actions**. Publish typed read and write operations with stable identifiers, accepted fields, units, bounds, target semantics, side effects, errors and receipts. Resolve the current scope at submission. Reject ambiguity, stale revisions and invalid combinations before writes. Preserve request identity across retries, guard against duplicates across restarts, and expose partial or unknown outcomes. Use one serialized executor for conflicting actions, including older commands and persistent background work. Distinguish accepted, sent, verified and completed where they differ. Provide safe previews for consequential operations.
4. **Agents**. Provide a discoverable JSON command or equivalent client plus a short app-owned skill. Make common actions possible in a single invocation, including state and capability discovery. Provide structured input for composition. Agents must be able to perform the same tasks without reading source or driving the UI. Document scope, permission, ambiguity, verification limits and retry behavior. Keep credentials in the owner. Symlink the skill and install the command on PATH.

## Home tasks

A host such as Adaptive Home opens an application's task in place. The task replaces the host's cards in the same window, and one Back returns to them. A separate page or window is an exception: the owner declares `"presentation": "page"` with a `"reason"`, such as a third-party site or a sign-in flow that cannot run in a frame. Split views are outside version 1.

- **Views.** Serve each focused task from the owner, for example at `?embedded=lesson`, rendered against live owner state in the host's palette and type. Omit the owner's navigation. Grading, validation and state stay with the owner.
- **Full application.** The `app` presentation shows the complete application in the same document, so work in progress survives the switch. The host owns the switch control in its title area and fills the screen for `app`.
- **Messages.** Use one namespace per owner and exchange only these messages with the host origin. Check origin, source and type on both sides. The owner sends `<namespace>/ready` and `<namespace>/presentation` with `presentation` set to the view name or `app`. The host sends `<namespace>/explore` for the full application and `<namespace>/focus` to return.
- **Sections.** Name the sections that can be opened directly, so a request such as "open the Mandarin reading section" lands there.
- **Requests.** When the owner has its own model or search, the host routes the person's words unchanged. The host sends `<namespace>/request` with `turn` and `message`. The owner answers `<namespace>/accepted` or `<namespace>/unconfirmed` for that turn and renders the result in its view.
- Record submissions made in a host view with source `home`.

Declare the task in `interfaces.json`:

```json
"home": {
  "namespace": "mandarin",
  "views": {"lesson": "?embedded=lesson"},
  "sections": {"read": "#read", "drill": "#drill"},
  "requests": false,
  "presentation": "in-place"
}
```

## Record results at the owner

Record one event per intentional submission across all entry points. Include a monotonic cursor, timestamp, request ID, source interface, operation, resolved scope, minimal parameters and relevant before/after state, outcome, duration and per-target partial results where meaningful. Keep sources separate from actor identity and authorization. Mark unchanged, rejected, failed, unconfirmed and interrupted attempts distinctly. Never count every animation frame, state poll, render, preview, duplicate retry or background refresh as a new decision.

Make history readable as bounded JSON pages with a continuation cursor. Document the time and event limits, storage and known blind spots. Keep it private under the application's state directory. Avoid message bodies, note text, credentials, raw requests, precise locations and unrelated device identifiers. Use IDs or categories for sensitive inputs. Keep diagnostic failures separate. An app open is weak evidence. Evaluate completed intentions, time to completion, immediate reversals and corrections, and success across surfaces. A prediction never grants permission.

## Discovery and release

Put `interfaces.json` at the repository root. Web apps also serve it relative to their entry point. The file is data. Do not automatically execute commands or import modules from untrusted manifests. The minimum shape is illustrated below. Replace entries with real paths and supported operation definitions.

```json
{
  "version": 1,
  "owner": "example",
  "standalone": "./",
  "components": {"module":"controls.js","example":"embed.html","elements":["example-player"]},
  "actions": {
    "state":"status","submit":"actions","method":"POST",
    "operations":{"pause":{"description":"Pause the specified output","required":["output"]}}
  },
  "agent":{"command":"example","skill":"skills/example/SKILL.md"},
  "history":{"read":"history","cursor":"after","maxDays":90,"maxEvents":10000},
  "verification":["tests/test_interfaces.py"]
}
```

Owner matches the application directory. Routes resolve against the owner, not the embedding page. Native/local applications can use native module names, examples and operation names. Provide equivalent local interfaces without adding a web server solely to pass a check. If a surface is genuinely inapplicable, document the reason and the alternative in the application design before making any exception. Avoid fake operations or empty placeholders.

Run `personal-applications interfaces <name>` to inspect the declaration. Run `personal-applications check <name> --interfaces` for the manifest, installation and standard delivery checks. Ordinary checks also validate a manifest when present. Existing apps without one continue to work. The checker validates structure, repository paths and installation. It never executes application commands or tests.

Separately exercise all four interfaces against isolated data. Test one end-to-end action, a reversal, a stale write, a duplicate after restart, concurrent callers, unavailable targets, partial outcomes, safe previews, and history exclusion. Compare the served manifest with source. Confirm load and restore cause zero changes. Report what was observed on real systems versus simulators. Use the private Lights application as a working example on Walle.

## Comparing use across applications

Run `personal-applications usage --days 30`. This local read never runs a manifest or submits an action. It counts submissions, distinct Chicago calendar days with standalone, Home or component submissions, agent submissions, completed operations, individual operations and outcomes. A submission can be rejected. Keep accepted, sent, device-reported and unknown separate from completed. An agent surface does not identify who initiated a task. Do not treat missing coverage as inactivity, add counts from different observation windows, or infer attention from playback or request duration.

For a local HTTP owner, use the private SQLite journal in `scripts/action_history.py` or implement the equivalent projection. Serve pages at `action-history?after=0&limit=50`. Store the cursor, requestId, at (Unix milliseconds), digest and reduced JSON event in the actions table of actions.sqlite3. Event fields include operation, source, scope, parameters, outcome, before, after and durationMs. Bound both rows and age. Use separate source values standalone, home, component, agent and automation. Record only allowlisted parameters. Reconcile accepted tasks with their owner state. Distinguish local media gestures from progress updates. Count a submitted decision once even if it triggers multiple network requests. Put test journals inside the isolated application fixture.

An installed owner may import scripts/action_client.py from its explicit executable and supply a fixed loopback port. Operations declare method, relative path, required fields and optional fixed values. Types include bool, id, uuid, text:maximum, int:min:max, number:min:max and arrays of choices. The client generates a UUID, supports a supplied retry identity and validates previews without network access. Retain application-specific checks and supply an owner adapter where needed. Never redirect writes or use a port provided by a caller.
