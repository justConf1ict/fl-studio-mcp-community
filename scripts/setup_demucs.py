"""Install the optional Demucs 4 worker using the invoking Python's existing torch."""

import importlib
import os
from pathlib import Path
import subprocess
import sys
import venv


def main():
    root = Path(__file__).resolve().parents[1]
    destination = root / ".venv-demucs"
    if sys.prefix != sys.base_prefix:
        raise SystemExit("Run with a base Python that already has torch and torchaudio.")
    for module in ("torch", "torchaudio", "numpy", "scipy", "soundfile", "pip", "setuptools"):
        # Check in clean processes. Importing pip before setuptools in the same
        # process can activate a conflicting distutils shim.
        result = subprocess.run([sys.executable, "-B", "-s", "-c", f"import {module}"],
                                stdin=subprocess.DEVNULL)
        if result.returncode:
            raise SystemExit(f"Missing/incompatible {module} in {sys.executable}.")
    torch = importlib.import_module("torch")
    if tuple(int(part) for part in torch.__version__.split(".")[:2]) < (2, 6):
        raise SystemExit("Use torch 2.6 or newer for the restricted checkpoint loader.")
    if destination.exists() and not (destination / "pyvenv.cfg").is_file():
        raise SystemExit(f"Existing destination is not a Python environment: {destination}")
    venv.EnvBuilder(system_site_packages=True, with_pip=False).create(destination)
    python = destination / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    temp = root / ".cache" / "install-temp"
    temp.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp),
               PIP_CACHE_DIR=str(root / ".cache" / "demucs-pip"), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    subprocess.run([str(python), "-m", "pip", "install", "--no-build-isolation", "demucs==4.0.1"],
                   check=True, stdin=subprocess.DEVNULL, env=env)
    subprocess.run([str(python), "-c", "from demucs.htdemucs import HTDemucs; "
                    "from demucs.apply import apply_model; import scipy, soundfile"],
                   check=True, stdin=subprocess.DEVNULL, env=env)
    print(f"Demucs worker ready at {python}")


if __name__ == "__main__":
    main()
