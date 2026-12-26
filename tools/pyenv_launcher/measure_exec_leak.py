"""Measure kernel blocks (data_shared.kalloc.1024) kept per program start, by kind of start.

Usage: measure_exec_leak.py [starts per kind and round] [rounds] [parts of kind names]
Kinds are interleaved over rounds; 'control' sleeps for a similar time and shows the background rate.
"""
import os, subprocess, sys, tempfile, time

ZONE = "data_shared.kalloc.1024"

def blocks():
    out = subprocess.run(["/usr/bin/zprint", ZONE], capture_output=True, text=True).stdout
    return next(int(l.split()[6]) for l in out.splitlines() if l.startswith(ZONE + " "))

def script(directory, name, text):
    path = os.path.join(directory, name)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, 0o755)
    return path

def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    with tempfile.TemporaryDirectory() as d:
        leaf = script(d, "leaf", "#!/bin/sh\nexit 0\n")
        kinds = {
            "control (no start)": None,
            "binary /usr/bin/true": ["/usr/bin/true"],
            "script #!/bin/sh": [leaf],
            "script #!/usr/bin/env bash": [script(d, "env", "#!/usr/bin/env bash\nexit 0\n")],
            "/bin/sh <script>": ["/bin/sh", leaf],
            "script execs binary": [script(d, "eb", "#!/bin/sh\nexec /usr/bin/true\n")],
            "script execs script": [script(d, "es", f"#!/bin/sh\nexec {leaf}\n")],
            "script starts script": [script(d, "ss", f"#!/bin/sh\n{leaf}\nexit 0\n")],
            "script execs /bin/sh script": [script(d, "esh", f"#!/bin/sh\nexec /bin/sh {leaf}\n")],
        }
        shim = os.path.expanduser("~/.pyenv/shims/python3")
        real = os.path.realpath(sys.executable)
        slow = {}
        if os.path.exists(shim):
            kinds["pyenv shim python3"] = [shim, "-S", "-c", ""]
            kinds["python3 itself"] = [real, "-S", "-c", ""]
            slow = {"pyenv shim python3": 25, "python3 itself": 5}
        if len(sys.argv) > 3:
            kinds = {k: v for k, v in kinds.items() if v is None or any(w in k for w in sys.argv[3].split(","))}
        totals = {k: [0, 0.0] for k in kinds}
        for _ in range(rounds):
            for kind, command in kinds.items():
                before, start = blocks(), time.time()
                if command is None:
                    time.sleep(4)
                else:
                    for _ in range(count // slow.get(kind, 1)):
                        os.waitpid(os.posix_spawn(command[0], command, os.environ), 0)
                totals[kind][0] += blocks() - before
                totals[kind][1] += time.time() - start
        rate = totals["control (no start)"][0] / totals["control (no start)"][1]
        print(f"background {rate:.1f} blocks/s; {count * rounds} starts per kind")
        for kind, (kept, seconds) in totals.items():
            if kind.startswith("control"):
                continue
            print(f"{kind:30} kept {kept:6} in {seconds:5.1f} s  per start {(kept - rate * seconds) / (count // slow.get(kind, 1) * rounds):6.2f}")

main()
