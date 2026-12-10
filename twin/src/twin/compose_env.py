"""Write twin/compose.env, the keys the root docker-compose.yml reads.

    python -m twin.compose_env          # makes compose.env, refuses if one already exists
    python -m twin.compose_env --force  # replaces an existing compose.env

The values come from twin/.env (made by `python -m twin.make_env`) and, when it exists, from
../brain/secrets/demo-keys.env. The script prints only the names it wrote and each value's length,
never a value.
"""
import argparse
import os
import secrets
import subprocess
import sys
from pathlib import Path

from .settings import TWIN_ROOT

TWIN_KEY_NAMES = ("TWIN_KEY_CITY_BRAIN", "TWIN_KEY_GUARDIAN", "TWIN_KEY_SCENARIO", "TWIN_KEY_RELAY")
SHARED_KEY_NAMES = ("TWIN_HMAC_KEY", "TWIN_API_KEY", "GUARDIAN_HMAC_KEY", "BRAIN_API_KEY", "OPS_API_KEY",
                    "TWIN_TOOLS_API_KEY")
MAX_ENV_BYTES = 1_000_000        # a local key file is tiny; a huge file is a mistake, not a key list


class ComposeError(SystemExit):
    """A refused input or value. It exits with code 2 without printing from the pure builder."""

    def __init__(self, message: str):
        super().__init__(2)
        self.message = message

    def __str__(self) -> str:
        return self.message


def _checked(name: str, value: str) -> str:
    """A NAME=value line cannot hold whitespace, quotes, '#' or '$', and the services refuse values under 8 characters."""
    if len(value) < 8:
        raise ComposeError(f"{name} is shorter than 8 characters, so the relay or the Guardian would refuse it")
    if any(ch.isspace() for ch in value) or any(ch in value for ch in "'\"#$"):
        raise ComposeError(f"{name} contains whitespace, a quote, '#' or '$', so it cannot go in compose.env")
    return value


def build_env(twin_env: dict[str, str], shared: dict[str, str], uid: int, gid: int) -> dict[str, str]:
    """The 12 lines of compose.env, in order. Pure: it never prints and never reads or writes a file."""
    missing = [name for name in TWIN_KEY_NAMES if name not in twin_env]
    if missing:
        raise ComposeError("missing from twin/.env: " + ", ".join(missing))
    env = {"HOST_UID": str(uid), "HOST_GID": str(gid)}
    for name in TWIN_KEY_NAMES:
        env[name] = _checked(name, twin_env[name])
    for name in SHARED_KEY_NAMES:
        value = shared[name] if name in shared else secrets.token_hex(24)
        env[name] = _checked(name, value)
    return env


def read_env_file(path: Path) -> dict[str, str]:
    """Read a NAME=value file. Blank lines and lines starting with # are ignored. Refuses an oversized file."""
    if path.stat().st_size > MAX_ENV_BYTES:
        raise ComposeError(f"{path.name} is larger than {MAX_ENV_BYTES} bytes, so it is not a key file")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value
    return values


def write_env(path: Path, env: dict[str, str]) -> None:
    """Write the file through a side file created with mode 0o600, then print each name and value length."""
    text = "".join(f"{name}={value}\n" for name, value in env.items())
    side = path.with_name(path.name + ".tmp")
    fd = os.open(side, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        try:
            os.chmod(side, 0o600)
        except OSError:
            pass
        os.replace(side, path)
    except BaseException:
        try:
            os.unlink(side)
        except OSError:
            pass
        raise
    for name, value in env.items():
        print(f"{name}: {len(value)} characters")


def output_is_ignored(path: Path) -> bool:
    """True when git says the output file is ignored. A missing git counts as not ignored."""
    try:
        result = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=path.parent,
                                capture_output=True, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m twin.compose_env", description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="replace an existing compose.env")
    a = ap.parse_args(argv)

    twin_env_path = TWIN_ROOT / ".env"
    shared_path = TWIN_ROOT.parent / "brain" / "secrets" / "demo-keys.env"
    out = TWIN_ROOT / "compose.env"

    if not twin_env_path.exists():
        print("twin/.env does not exist; run python -m twin.make_env first", file=sys.stderr)
        return 2
    if out.exists() and not a.force:
        print(f"{out} already exists, so nothing was changed. Run again with --force to replace it.", file=sys.stderr)
        return 2
    try:
        twin_env = read_env_file(twin_env_path)
        shared = read_env_file(shared_path) if shared_path.exists() else {}
        env = build_env(twin_env, shared, os.getuid(), os.getgid())
    except ComposeError as exc:
        print(exc.message, file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print("An input file is not valid UTF-8 text.", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Could not read an input file: {exc}", file=sys.stderr)
        return 2

    if not output_is_ignored(out):
        print("twin/compose.env is not ignored by git, so it could be committed. Add this line to twin/.gitignore:",
              file=sys.stderr)
        print("compose.env", file=sys.stderr)
        return 2

    write_env(out, env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
