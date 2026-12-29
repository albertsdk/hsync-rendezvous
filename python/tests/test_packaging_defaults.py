"""Every shipped deployment unit must boot an *open* rendezvous node.

The protected-bucket / private policy is opt-in (``--protected-bucket``,
``--private`` / ``HSYNC_RENDEZVOUS_PRIVATE=1``), so the artifacts that provision
a running node — the two systemd units (packaged and source install), the
launchd plist, the WinSW definitions and the repository ``compose.yaml`` — must
not gate a single frame out of the box: the first test of the platform would
otherwise ask the operator for group keys before anything can be synced. An
empty group-keys source yields zero keys (open mode), and no unit may carry an
active private switch.

Structural assertions, in the spirit of ``test_systemd_units.py``: these
artifacts are shipped text, so the contract is asserted against the files.

Consumers: ``packaging/{systemd,deb,launchd,windows}``, ``compose.yaml``.
"""

from __future__ import annotations

import plistlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SYSTEMD_UNITS = [
    REPO / "packaging" / "deb" / "usr" / "lib" / "systemd" / "system" / "hsync-rendezvous.service",
    REPO / "packaging" / "systemd" / "hsync-rendezvous.service",
]
LAUNCHD_PLIST = REPO / "packaging" / "launchd" / "it.hsync.rendezvous.plist"
WINDOWS_XMLS = [
    REPO / "packaging" / "windows" / "hsync-rendezvous-service.xml",
    REPO / "packaging" / "windows" / "hsync-rendezvous-service-frozen.xml",
]
COMPOSE = REPO / "compose.yaml"
LAUNCHD_KEYS = "/etc/hsync-rendezvous/group-keys"

# Settings that make the node refuse anonymous frames.
GATING_ENV = ("HSYNC_RENDEZVOUS_PRIVATE", "HSYNC_RENDEZVOUS_PROTECTED_BUCKETS")
GATING_FLAGS = ("--private", "--protected-bucket")


def _unit_id(path: Path) -> str:
    return str(path.relative_to(REPO))


def _service_section(path: Path) -> list[str]:
    unit = path.read_text(encoding="utf-8")
    match = re.search(r"\[Service\]\n(.*?)\n\[", unit, re.DOTALL)
    assert match is not None, f"{path.name} is missing a [Service] section"
    return match.group(1).splitlines()


def _assigned_values(lines: list[str], key: str) -> list[str]:
    """Values of the uncommented ``key=value`` assignments (comments excluded)."""
    pattern = re.compile(rf"^\s*{re.escape(key)}=(.*)$")
    return [m.group(1).strip() for line in lines if (m := pattern.match(line))]


def _launchd_plist() -> dict[str, object]:
    with LAUNCHD_PLIST.open("rb") as handle:
        return plistlib.load(handle)


@pytest.mark.parametrize("path", SYSTEMD_UNITS, ids=_unit_id)
def test_systemd_units_default_to_open(path: Path) -> None:
    """The packaged group-keys credential exists on every install, so the unit
    pins the protected-bucket list explicitly empty and keeps private commented."""
    service = _service_section(path)
    environment = _assigned_values(service, "Environment")
    assert "HSYNC_RENDEZVOUS_PROTECTED_BUCKETS=" in environment, path
    private = [value for value in environment if value.startswith("HSYNC_RENDEZVOUS_PRIVATE")]
    assert not private, path
    exec_start = _assigned_values(service, "ExecStart")
    assert exec_start, path
    for flag in GATING_FLAGS:
        assert not any(flag in command for command in exec_start), path


def test_launchd_plist_defaults_to_open() -> None:
    plist = _launchd_plist()
    environment = plist["EnvironmentVariables"]
    assert isinstance(environment, dict)
    assert environment["HSYNC_RENDEZVOUS_PROTECTED_BUCKETS"] == ""
    assert "HSYNC_RENDEZVOUS_PRIVATE" not in environment
    command = plist["ProgramArguments"][-1]
    assert isinstance(command, str)
    for flag in GATING_FLAGS:
        assert flag not in command


def test_launchd_wrapper_opens_the_keys_file_only_when_it_exists() -> None:
    """launchd has no credential mechanism, so the keys descriptor is guarded.

    An unconditional ``3</etc/...`` redirection fails the whole start when the
    operator never provisioned keys, which would break the open-mode default
    every other unit keeps bootable (decisions.md #53).
    """
    command = _launchd_plist()["ProgramArguments"][-1]
    assert isinstance(command, str)
    assert f"[ -r {LAUNCHD_KEYS} ]" in command
    guarded, _, fallback = command.partition("; else ")
    assert guarded and fallback, command
    assert "--keys-fd" in guarded
    assert "--keys-fd" not in fallback


@pytest.mark.parametrize("path", WINDOWS_XMLS, ids=lambda path: path.name)
def test_windows_service_units_default_to_open(path: Path) -> None:
    """The private/protected env block is a commented example: ElementTree skips
    comments, so any ``<env>`` it sees is an active setting."""
    service = ET.parse(path).getroot()
    active = {element.get("name", "") for element in service.iter("env")}
    for name in GATING_ENV:
        assert name not in active, path
    arguments = service.findtext("arguments") or ""
    for flag in GATING_FLAGS:
        assert flag not in arguments, path


def test_repo_compose_starts_an_open_node() -> None:
    command = [
        line for line in COMPOSE.read_text(encoding="utf-8").splitlines() if "command:" in line
    ]
    assert command, "compose.yaml has no command line"
    joined = "\n".join(command)
    for flag in GATING_FLAGS:
        assert flag not in joined


@pytest.mark.parametrize("path", [COMPOSE, REPO / "install.sh"], ids=lambda path: path.name)
def test_compose_confines_the_node_like_the_service_units(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    unit = (REPO / "packaging" / "systemd" / "hsync-rendezvous.service").read_text("utf-8")
    assert "MemoryMax=512M" in unit and "TasksMax=256" in unit
    for setting in (
        "cap_drop:\n      - ALL",
        "security_opt:\n      - no-new-privileges:true",
        "mem_limit: 512m",
        "pids_limit: 256",
    ):
        assert setting in text, setting


def test_docker_script_confines_the_node_like_compose() -> None:
    text = (REPO / "docker.sh").read_text(encoding="utf-8")
    for option in (
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--memory 512m",
        "--pids-limit 256",
    ):
        assert option in text, option
