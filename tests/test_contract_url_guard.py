"""The live contract suite never dials production by accident (PR #158 review).

The real leg of ``tests/test_lithos_contract.py`` registers a test agent and
sends refused writes, so the server it dials is chosen by a dedicated
``LITHOS_CONTRACT_URL`` that ``make contracts-verify`` sets, never by a generic
``LITHOS_URL`` left in a shell. Production on this host is refused before any
client is built, whichever variable names it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import CONTRACT_URL_ENV, live_contract_url

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_a_generic_lithos_url_does_not_arm_the_live_leg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(CONTRACT_URL_ENV, raising=False)
    monkeypatch.setenv("LITHOS_URL", "http://localhost:8766")

    assert live_contract_url() == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8765",
        "http://localhost:8765/",
        "http://LOCALHOST:8765",
        "http://127.0.0.1:8765",
        "http://[::1]:8765",
        "http://host.docker.internal:8765",
        "http://lithos:8765",
    ],
)
def test_production_is_refused_before_anything_is_dialled(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv(CONTRACT_URL_ENV, url)

    with pytest.raises(pytest.fail.Exception, match="production Lithos"):
        live_contract_url()


@pytest.mark.parametrize(
    "url", ["http://localhost:8766", "http://127.0.0.1:8799", "https://lithos.example"]
)
def test_staging_and_other_servers_are_allowed(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv(CONTRACT_URL_ENV, url)

    assert live_contract_url() == url


def test_the_real_leg_skips_with_only_a_generic_lithos_url() -> None:
    """End to end, through the fixture: with ``LITHOS_URL`` set and nothing
    else, every real-leg test is skipped and none errors. The URL is a dead
    local port, so a regression that read it again would fail here on a
    refused connection instead of reaching any real server."""
    env = {**os.environ, "LITHOS_URL": "http://127.0.0.1:9"}
    env.pop(CONTRACT_URL_ENV, None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_lithos_contract.py",
            "-k",
            "real or live_tool_schemas",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    summary = result.stdout.strip().splitlines()[-1]
    assert result.returncode == 0, result.stdout[-2000:]
    assert "skipped" in summary
    assert "passed" not in summary
    assert "error" not in summary
