"""The play client's command on Windows (runner.agent_side.client_argv): the program is found on PATH, and an npm
batch shim is refused, since cmd.exe would cut the multi-line prompt at its first line break."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from unittest import mock

import pytest
from bg3harness.runner import agent_side as A  # noqa: N812

CMD = ["claude", "-p", "line one\nline two", "--settings", '{"permissions": {"deny": ["Bash"]}}']


def resolved(path: str) -> Callable[[list[str], Mapping[str, str]], list[str]]:
    def resolve(cmd: list[str], env: Mapping[str, str]) -> list[str]:
        return [path, *cmd[1:]]

    return resolve


def test_windows_runs_the_client_executable() -> None:
    with mock.patch.object(A.hostos, "WINDOWS", True), \
            mock.patch.object(A.hostos, "resolve_command", resolved(r"C:\Users\p\.local\bin\claude.exe")):  # fmt: skip
        assert A.client_argv(CMD, {}) == [r"C:\Users\p\.local\bin\claude.exe", *CMD[1:]]


@pytest.mark.parametrize("shim", [r"C:\Users\p\AppData\Roaming\npm\claude.cmd", r"C:\tools\CLAUDE.BAT"])
def test_windows_refuses_a_batch_shim(shim: str) -> None:
    with (
        mock.patch.object(A.hostos, "WINDOWS", True),
        mock.patch.object(A.hostos, "resolve_command", resolved(shim)),
        pytest.raises(OSError, match=r"batch file: cmd\.exe would cut the prompt"),
    ):
        A.client_argv(CMD, {})


def test_linux_is_unchanged() -> None:
    with mock.patch.object(A.hostos, "WINDOWS", False):
        assert A.client_argv(CMD, {"PATH": "/usr/bin"}) == CMD
