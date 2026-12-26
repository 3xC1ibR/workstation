# Compiled launcher for pyenv's `python` commands

`~/.pyenv/shims/python3` is normally a script. Each call starts about nine scripts on
Walle, and up to 16 elsewhere, to choose a Python version. On macOS 26.0.1 the kernel keeps 1 KB for every
start of a `#!` script, and only a restart of the Mac returns it. The memory is wired,
so it cannot be swapped out. On 2026-12-25, 11 days after a restart, Walle held 4.9 GB
of it, out of 16 GB. Others report the same leak on macOS 15.7 to 26.7
([pyenv issue 3674](https://github.com/pyenv/pyenv/issues/3674)); no fixed release is known.

`pyenv_launcher.c` makes the same choice without starting a script. It replaces only
`python`, `python3` and `python3.N`. Other shims, such as `pip`, stay pyenv's own.

## Use

```sh
python3 tools/pyenv_launcher/install.py            # build and install, or update
python3 tools/pyenv_launcher/install.py --check    # exit status 1 if a script is back
python3 tools/pyenv_launcher/install.py --remove   # restore pyenv's own shims
```

Installation adds `~/.pyenv/launcher/` and a rehash hook in `~/.pyenv/pyenv.d/rehash/`.
pyenv reads the hook on every rehash, so the launcher stays in place when Python
versions are added and when an upgrade of pyenv rebuilds its shims.

## Behavior

- It decides the plain cases: the system Python, or one installed version named exactly
  or as `major.minor`, from `PYENV_VERSION`, `.python-version` or `~/.pyenv/version`.
- It hands everything else to pyenv: several versions, versions that are not installed,
  comments in version files, `PYENV_DEBUG`, and commands that do not exist.
- It sets `PYENV_ROOT`, `PYENV_DIR`, `PYENV_VERSION` and `PATH` as pyenv does, except that
  it leaves out `PYENV_HOOK_PATH` and the directories of pyenv's own subcommands.
- It does not run pyenv's `exec`, `which` or `version-name` hooks. The only one here
  concerns `pip`. `install.py` refuses to install when it finds another.

`tests/test_pyenv_launcher.py` compares it with pyenv in a temporary pyenv root.

## Measuring the leak

`measure_exec_leak.py 1000 2` counts the blocks kept per start, by kind of start. To see
the current total, multiply the seventh column (elements in use) by 1 KB:

```sh
zprint data_shared.kalloc.1024
```

To avoid the leak elsewhere, start a script as `/bin/sh <script>` or with its
interpreter, not through its `#!` line, wherever it is started often.
