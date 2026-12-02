"""Regression guard: Windows venv console-script layout in the build scripts.

Windows virtualenvs expose console scripts under ``Scripts/`` (with an ``.exe``
suffix), not ``bin/``. ``python/compile.sh`` hardcoded ``.venv/bin/pyinstaller``,
so the native Windows release build aborted with "PyInstaller not found" even
though Poetry had installed it: ``release.yml`` runs ``poetry install`` then the
build script without activating the venv, so the PATH fallback misses too.
``run.sh`` hardcoded the same ``bin/`` layout for the console script.

Consumers: hsync-rendezvous maintainers (regression guard; the root build script
is covered separately by ``test_compile_script.py``).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PY_COMPILE = _ROOT / "python" / "compile.sh"
_RUN = _ROOT / "run.sh"


def test_pyinstaller_lookup_is_windows_aware() -> None:
    script = _PY_COMPILE.read_text(encoding="utf-8")
    assert 'if [[ "${OS_NAME}" == "windows" ]]; then' in script
    assert 'PYINSTALLER="${VENV_DIR}/Scripts/pyinstaller.exe"' in script
    assert 'PYINSTALLER="${VENV_DIR}/bin/pyinstaller"' in script


def test_pyinstaller_missing_hint_is_os_agnostic() -> None:
    script = _PY_COMPILE.read_text(encoding="utf-8")
    assert ".venv/bin/pip install pyinstaller" not in script
    assert "poetry install --with build" in script


def test_run_script_console_path_is_windows_aware() -> None:
    script = _RUN.read_text(encoding="utf-8")
    assert 'VENV_BIN_DIR="Scripts"' in script
    assert 'BIN_EXT=".exe"' in script
    assert 'readonly BIN="${PY_DIR}/.venv/${VENV_BIN_DIR}/hsync-rendezvous${BIN_EXT}"' in script


_WINDOWS = _ROOT / "packaging" / "windows"


def test_frozen_service_passes_the_keys_file() -> None:
    """WinSW cannot inherit a descriptor: the installed service uses the file."""
    xml = (_WINDOWS / "hsync-rendezvous-service-frozen.xml").read_text(encoding="utf-8")
    assert "--keys-file %ProgramData%\\hsync-rendezvous\\group-keys" in xml


def test_source_service_documents_the_keys_file() -> None:
    """The gating switches are documented inside a comment, so a fresh service
    starts in open mode (``test_packaging_defaults.py`` asserts none is active)."""
    xml = (_WINDOWS / "hsync-rendezvous-service.xml").read_text(encoding="utf-8")
    assert "HSYNC_RENDEZVOUS_KEYS_FILE" in xml
    commented = "".join(re.findall(r"<!--.*?-->", xml, re.DOTALL))
    assert "HSYNC_RENDEZVOUS_PRIVATE" in commented


def test_windows_service_xml_is_well_formed() -> None:
    """Comments must not contain ``--``: WinSW would refuse a malformed XML."""
    for name in ("hsync-rendezvous-service.xml", "hsync-rendezvous-service-frozen.xml"):
        ET.parse(_WINDOWS / name)


def test_windows_installer_provisions_and_protects_the_keys_file() -> None:
    """The frozen service needs the file present, read-only for LocalService."""
    script = (_WINDOWS / "hsync-rendezvous.iss").read_text(encoding="utf-8")
    assert "group-keys" in script
    assert "CurStepChanged" in script
    assert "ssPostInstall" in script
    assert "*S-1-5-19:R" in script
