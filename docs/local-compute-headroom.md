# Local compute admission

Use the admission gate immediately before starting Metal inference, a browser
suite, or a heavy build on the 16 GiB Mac.

```sh
python3 scripts/check_local_compute_headroom.py --profile metal-inference && \
  llama-server -ngl 99
```

The command emits one JSON object and returns exit status 0 for admission or
75 (`EX_TEMPFAIL`) for deferral. The `reason` field gives the first failed
condition, and `reasons` lists all failed conditions. A deferral sets
`recommended_action` to `offload_remote_or_defer_to_sleep`. Missing required
measurements cause deferral. The gate is a point-in-time check. Concurrent
launchers still need to serialize admission and startup.

| Profile | Minimum HID idle | Minimum memory free | Minimum allocated swap free | Maximum swap used | Maximum wired RAM |
| --- | ---: | ---: | ---: | ---: | ---: |
| `metal-inference` | 900 s | 35% | 2 GiB | 75% | 7 GiB |
| `browser-suite` | 0 s | 20% | 1 GiB | 90% | 9 GiB |
| `heavy-build` | 0 s | 25% | 1 GiB | 85% | 8 GiB |

Run `--help` for the five threshold overrides. A system with no allocated swap
passes the swap check. All profiles defer while an inference process is running.
Browser suites and heavy builds also defer when another process in their own
class is running. The JSON process inventory lists only process identifiers.
`--allow-interactive` bypasses the HID idle condition while keeping the resource
limits in effect.

Use `--wait --timeout 300` to wait up to five minutes for a new admissible
sample. Polling starts at one second and doubles to a 60-second maximum. Each
system command has a three-second execution limit. The measurements include
free, speculative, compressor, and wired memory from `vm_stat`, swap from
`sysctl`, system-wide free percentage from `memory_pressure -Q`, and
`HIDIdleTime` from `ioreg`.

Optional sleep evidence comes from recent local Agent OS watcher or frame
caches. Supply `--sleep-cache PATH` for a different local cache. The cache is
advisory. Its absence, age, or classification does not bypass HID or memory
checks. All probes read the local machine and require no network access.
