# Installed by workstation/tools/pyenv_launcher/install.py.
# pyenv reads this file whenever it rebuilds its shims. It keeps the compiled launcher
# in place of the `python` shims, also after an upgrade of pyenv has removed them all.
pyenv_launcher="${PYENV_ROOT}/launcher/pyenv_launcher"
if [ -x "$pyenv_launcher" ]; then
  for pyenv_launcher_target in "${PYENV_ROOT}"/versions/*/bin/python*; do
    pyenv_launcher_name="${pyenv_launcher_target##*/}"
    [[ "$pyenv_launcher_name" =~ ^python([0-9]+(\.[0-9]+)?)?$ ]] || continue
    cmp -s "$pyenv_launcher" "${SHIM_PATH}/${pyenv_launcher_name}" && continue
    # A rename replaces the file in one step, so no caller finds it missing.
    cp "$pyenv_launcher" "${PYENV_ROOT}/launcher/.${pyenv_launcher_name}.$$" &&
      mv -f "${PYENV_ROOT}/launcher/.${pyenv_launcher_name}.$$" "${SHIM_PATH}/${pyenv_launcher_name}" || true
  done
fi
