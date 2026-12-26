"""Install, check or remove the compiled launcher for pyenv's `python` shims.

    install.py            build the launcher, install the rehash hook, replace the shims
    install.py --check    report shims that are not the launcher (exit status 1)
    install.py --remove   restore pyenv's own shims
"""
import argparse
import filecmp
import os
from pathlib import Path
import re
import subprocess
import sys

SOURCE = Path(__file__).resolve().parent
NAME = re.compile(r"python(\d+(\.\d+)?)?")


def paths(root):
    return root / "launcher" / "pyenv_launcher", root / "pyenv.d" / "rehash" / "compiled_launcher.bash"


def build(root, pyenv, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    new = output.with_name(f".{output.name}.{os.getpid()}")
    subprocess.run(
        ["/usr/bin/clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
         f'-DPYENV_ROOT_PATH="{root}"', f'-DPYENV_PROGRAM_PATH="{pyenv}"',
         "-o", str(new), str(SOURCE / "pyenv_launcher.c")],
        check=True,
    )
    new.replace(output)


def names(root):
    return sorted({p.name for p in root.glob("versions/*/bin/python*") if NAME.fullmatch(p.name)})


def rehash(root, pyenv):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("PYENV_")}
    subprocess.run([str(pyenv), "rehash"], check=True, env=environment | {"PYENV_ROOT": str(root)})


def outdated(root):
    launcher, _ = paths(root)
    shims = root / "shims"
    return [n for n in names(root)
            if not (launcher.is_file() and (shims / n).is_file()
                    and filecmp.cmp(launcher, shims / n, shallow=False))]


def install(root, pyenv):
    # The launcher does not run hooks, so refuse when one could change the choice of version.
    for kind in ("exec", "which", "version-name"):
        found = subprocess.run([str(pyenv), "hooks", kind], capture_output=True, text=True,
                               env=os.environ | {"PYENV_ROOT": str(root)}).stdout.split("\n")
        other = [h for h in found if h and not h.endswith("/exec/pip-rehash.bash")]
        if other:
            sys.exit(f"pyenv has {kind} hooks that the launcher would skip: {', '.join(other)}")
    launcher, hook = paths(root)
    build(root, pyenv, launcher)
    hook.parent.mkdir(parents=True, exist_ok=True)
    new = hook.with_name(f".{hook.name}.{os.getpid()}")
    new.write_bytes((SOURCE / "rehash_hook.bash").read_bytes())
    new.replace(hook)
    rehash(root, pyenv)


def remove(root, pyenv):
    launcher, hook = paths(root)
    replaced = [n for n in names(root) if n not in outdated(root)]
    hook.unlink(missing_ok=True)
    # `pyenv rehash` only adds missing shims, so copy one of its scripts over each launcher.
    script = next(p for p in sorted((root / "shims").iterdir())
                  if p.is_file() and p.read_bytes().startswith(b"#!") and b"/pyenv\" exec " in p.read_bytes())
    for name in replaced:
        new = root / "launcher" / f".{name}.{os.getpid()}"
        new.write_bytes(script.read_bytes())
        new.chmod(0o755)
        new.replace(root / "shims" / name)
    launcher.unlink(missing_ok=True)
    rehash(root, pyenv)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.home() / ".pyenv")
    parser.add_argument("--pyenv", type=Path, default=Path("/opt/homebrew/opt/pyenv/bin/pyenv"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true")
    action.add_argument("--remove", action="store_true")
    options = parser.parse_args()
    if options.remove:
        remove(options.root, options.pyenv)
        print("pyenv's own shims are restored")
        return
    if not options.check:
        install(options.root, options.pyenv)
    missing = outdated(options.root)
    if missing:
        sys.exit(f"not the compiled launcher: {', '.join(missing)}")
    print(f"compiled launcher in place: {', '.join(names(options.root))}")


if __name__ == "__main__":
    main()
