#!/usr/bin/env bash
# Shared Raspberry Pi OS Python virtual-environment validator & self-healer.
# Sourced by setup_and_run.sh, scripts/run_backend.sh, and start_sortyx.sh.
# Guarantees imported or newly created .venv works cleanly on the target Pi OS.

sortyx_prepare_venv() {
  local root_dir="$1"
  local backend_dir="${root_dir}/backend"
  local venv_dir=""
  local sys_python

  sys_python="$(command -v python3 || true)"
  if [ -z "${sys_python}" ]; then
    echo "python3 not found on Raspberry Pi OS. Install python3 and python3-venv." >&2
    return 1
  fi

  if [ -d "${root_dir}/.venv" ]; then
    venv_dir="${root_dir}/.venv"
  elif [ -d "${backend_dir}/venv" ]; then
    venv_dir="${backend_dir}/venv"
  elif [ -d "${root_dir}/venv" ]; then
    venv_dir="${root_dir}/venv"
  else
    venv_dir="${root_dir}/.venv"
  fi

  # If the project folder was copied via Windows NTFS, POSIX symlinks in .venv/bin/python*
  # can flatten into plain text files. Restore matching symlinks if host Python minor matches.
  if [ -d "${venv_dir}/lib" ]; then
    local py_mm host_mm py_bin
    py_mm="$(find "${venv_dir}/lib" -maxdepth 1 -type d -name 'python3.*' -printf '%f\n' | head -n 1 || true)"
    host_mm="$("${sys_python}" -c 'import sys; print(f"python{sys.version_info.major}.{sys.version_info.minor}")')"
    if [ -n "${py_mm}" ] && [ "${py_mm}" = "${host_mm}" ]; then
      if [ ! -x "${venv_dir}/bin/python3" ] || [ ! -L "${venv_dir}/bin/python3" ]; then
        py_bin="$(command -v "${py_mm}" || echo "${sys_python}")"
        rm -f "${venv_dir}/bin/python" "${venv_dir}/bin/python3" "${venv_dir}/bin/${py_mm}"
        ln -s "${py_bin}" "${venv_dir}/bin/${py_mm}"
        ln -s "${py_mm}" "${venv_dir}/bin/python3"
        ln -s "python3" "${venv_dir}/bin/python"
        chmod +x "${venv_dir}/bin/"* 2>/dev/null || true
      fi
    fi
  fi

  local venv_python="${venv_dir}/bin/python3"
  local needs_rebuild=0

  if [ ! -x "${venv_python}" ]; then
    needs_rebuild=1
  elif ! "${venv_python}" -c "import fastapi, uvicorn, pydantic, pydantic_settings, httpx, edge_tts, yaml, cv2, supabase" >/dev/null 2>&1; then
    needs_rebuild=1
  fi

  if [ "${needs_rebuild}" -eq 1 ]; then
    echo "Preparing Raspberry Pi OS Python virtual environment at ${venv_dir}..."
    "${sys_python}" -m venv --clear "${venv_dir}"
    venv_python="${venv_dir}/bin/python3"
    "${venv_python}" -m pip install --upgrade pip
    if [ -f "${backend_dir}/requirements-rpi.txt" ]; then
      "${venv_python}" -m pip install -r "${backend_dir}/requirements-rpi.txt"
    else
      "${venv_python}" -m pip install -r "${backend_dir}/requirements.txt"
    fi
  fi

  SORTYX_VENV_DIR="${venv_dir}"
  SORTYX_VENV_PYTHON="${venv_python}"
  export SORTYX_VENV_DIR SORTYX_VENV_PYTHON
}
