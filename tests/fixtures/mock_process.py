"""Mock Process Runner for unit testing."""

from pathlib import Path


class MockProcessRunner:
    """Implements ``IProcessRunner`` with call recording."""

    def __init__(
        self,
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        error: BaseException | None = None,
    ):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.error = error

        self.call_count = 0
        self.cancel_called = False
        self.last_cmd_args: list[str] = []
        self.last_cwd: Path | None = None
        self.last_timeout: int | None = None
        self.last_env: dict[str, str] | None = None
        self.last_stdin_bytes: bytes | None = None
        self.last_is_isolated: bool = False

    async def cancel_all(self) -> None:
        self.cancel_called = True

    async def run(
        self,
        cmd_args: list[str],
        cwd: Path,
        timeout: int,
        env: dict[str, str] | None = None,
        *,
        stdin_bytes: bytes | None = None,
        is_isolated: bool = False,
    ) -> tuple[str, str, int]:
        self.call_count += 1
        self.last_cmd_args = cmd_args
        self.last_cwd = cwd
        self.last_timeout = timeout
        self.last_env = env
        self.last_stdin_bytes = stdin_bytes
        self.last_is_isolated = is_isolated

        if self.error is not None:
            raise self.error
        return self.stdout, self.stderr, self.returncode

    def reset(self) -> None:
        self.call_count = 0
        self.cancel_called = False
        self.last_cmd_args = []
        self.last_cwd = None
        self.last_timeout = None
        self.last_env = None
        self.last_stdin_bytes = None
        self.last_is_isolated = False


__all__ = ["MockProcessRunner"]
