"""Write twin/.env with new random keys, so no run that others can reach uses the public placeholder keys.

    python -m twin.make_env            # makes .env, refuses if one already exists
    python -m twin.make_env --force    # replaces the three TWIN_KEY_ lines, every other line of .env stays

The keys are never printed. Open .env to copy a key, and give each partner ONLY their own, over a private channel.
"""
import argparse
import os
import secrets
import sys
from pathlib import Path

from .settings import TWIN_ROOT

KEY_NAMES = ("TWIN_KEY_CITY_BRAIN", "TWIN_KEY_GUARDIAN", "TWIN_KEY_SCENARIO")
HEADER = (
    "# Made by `python -m twin.make_env`. NEVER commit this file (it is in .gitignore).\n"
    "# One secret per caller, so the Twin knows who is calling. Give each partner ONLY their own key, privately.\n"
)


def new_keys() -> dict[str, str]:
    """Three different random keys. token_urlsafe(24) is 24 random bytes written as 32 characters (letters, digits, - and _)."""
    return {name: secrets.token_urlsafe(24) for name in KEY_NAMES}


def merge_env(existing: str | None, keys: dict[str, str]) -> str:
    """The text of the new .env. With no old file, a fresh one. With an old file, only the key lines change:
    every other line (comments, database address, ...) stays where it is, and a missing key line is added at the end."""
    if existing is None:
        return HEADER + "".join(f"{name}={value}\n" for name, value in keys.items())
    lines: list[str] = []
    done: set[str] = set()
    for line in existing.splitlines():
        name = line.split("=", 1)[0].strip()
        if "=" in line and name in keys:
            if name not in done:                 # a key that appears twice keeps only the first spot
                lines.append(f"{name}={keys[name]}")
                done.add(name)
        else:
            lines.append(line)
    lines += [f"{name}={value}" for name, value in keys.items() if name not in done]
    return "\n".join(lines) + "\n"


def write_env(path: Path, force: bool = False) -> None:
    """Write the file. Raises FileExistsError when it exists and force is off. The file is only readable by its owner
    (on Windows the OS ignores that setting). It is written to a side file first, so a crash cannot leave half a .env."""
    exists = path.exists()
    if exists and not force:
        raise FileExistsError(str(path))
    text = merge_env(path.read_text(encoding="utf-8") if exists else None, new_keys())
    side = path.with_name(path.name + ".tmp")
    fd = os.open(side, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    try:
        os.chmod(side, 0o600)
    except OSError:
        pass
    os.replace(side, path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m twin.make_env", description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="replace the three keys in an existing .env (other lines stay)")
    ap.add_argument("--path", help="where to write (default: twin/.env)")
    a = ap.parse_args(argv)
    path = Path(a.path) if a.path else TWIN_ROOT / ".env"
    try:
        write_env(path, a.force)
    except FileExistsError:
        print(f"{path} already exists, so nothing was changed. Run again with --force to replace the three keys "
              f"(your other lines stay).", file=sys.stderr)
        return 1
    print(f"Wrote three new random keys to {path} (not shown here).")
    print("Give the City Brain only TWIN_KEY_CITY_BRAIN and the Guardian only TWIN_KEY_GUARDIAN, privately "
          "(never in the repo or a public chat). TWIN_KEY_SCENARIO stays with you. Restart the Twin to use them.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
