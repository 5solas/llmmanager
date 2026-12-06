"""Build an offline wheel bundle for llmmanager (run on a machine with internet access).

The lock file pins versions, but wheels chosen by environment markers (colorama on Windows only)
differ per platform, so one platform's download cannot serve both. This script exports the
requirements once and downloads wheels for Windows and Linux into one folder, together with the
build backend (setuptools) that `uv sync` needs to install the project itself.

    uv run --frozen python scripts/make-offline-bundle.py --out bundle
    uv run --frozen python scripts/make-offline-bundle.py --out bundle --dry-run   # print the commands only

On the offline machine, see INSTALL.md and docs/usage-ko.md ("오프라인 설치").
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

PYTHON_VERSION = "3.14"
PLATFORMS = ("win_amd64", "manylinux2014_x86_64")
# `uv pip` has no download command and a uv venv has no pip, so `uvx pip` (a throwaway pip) does the downloading.
PIP = ("uvx", "pip")
BUILD_REQUIREMENTS = ("setuptools>=61",)


def commands(out: Path, *, aarch64: bool = False) -> list[tuple[list[str], Path | None]]:
    """Each command with the file its stdout goes to (None for the terminal)."""
    # Environment markers are stripped from this file: pip would judge them for this machine, not the target. If a future
    # dependency is platform-only, markers are not enough to pick wheels per target; run one `uv export` per target then.
    requirements = out / "requirements.txt"
    wheels = out / "wheels"
    export = ["uv", "export", "--frozen", "--no-hashes", "--no-emit-project"]
    plan: list[tuple[list[str], Path | None]] = [(export, requirements)]
    platforms = list(PLATFORMS) + (["manylinux2014_aarch64"] if aarch64 else [])
    for platform in platforms:
        plan.append(
            (
                [
                    *PIP,
                    "download",
                    "--no-deps",
                    "--dest",
                    str(wheels),
                    "--platform",
                    platform,
                    "--python-version",
                    PYTHON_VERSION,
                    "--only-binary=:all:",
                    "--requirement",
                    str(requirements),
                ],
                None,
            )
        )
    plan.append(
        (
            [
                *PIP,
                "download",
                "--no-deps",
                "--dest",
                str(wheels),
                "--python-version",
                PYTHON_VERSION,
                "--only-binary=:all:",
                *BUILD_REQUIREMENTS,
            ],
            None,
        )
    )
    return plan


def _strip_markers(requirements: str) -> str:
    """Keep ``name==version`` only: platform-specific pins (colorama) must be downloaded for both targets."""
    lines = []
    for line in requirements.splitlines():
        line = line.split(" ;", 1)[0].split(";", 1)[0].strip()
        if line and not line.startswith(("#", "-")):
            lines.append(line)
    return "\n".join(lines) + "\n"


def find_uvx() -> str | None:
    """``uvx`` on PATH, else the file named uvx next to the uv that is on PATH."""
    found = shutil.which("uvx")
    if found:
        return found
    uv = shutil.which("uv")
    if uv:
        for name in ("uvx", "uvx.exe"):
            sibling = Path(uv).with_name(name)
            if sibling.is_file():
                return str(sibling)
    return None


def _real(command: list[str], uvx: str) -> list[str]:
    return [uvx, *command[1:]] if command[0] == "uvx" else command


def _show(command: list[str], target: Path | None) -> str:
    text = " ".join(shlex.quote(part) for part in command)
    return "%s > %s" % (text, shlex.quote(str(target))) if target else text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="folder to fill (created if missing)")
    parser.add_argument("--dry-run", action="store_true", help="print the commands and run nothing")
    parser.add_argument("--aarch64", action="store_true", help="also download manylinux2014_aarch64 wheels")
    args = parser.parse_args(argv)

    plan = commands(args.out, aarch64=args.aarch64)
    if args.dry_run:
        for command, target in plan:
            print(_show(command, target))
        print("# uv-managed Python and the uv executable are not in the bundle; carry them separately (INSTALL.md).")
        return 0

    uvx = find_uvx()
    if uvx is None:
        print(
            "uvx를 찾지 못했습니다. uv와 같은 폴더에 uvx가 있어야 합니다(uv를 다시 설치하거나 PATH에 추가하세요).",
            file=sys.stderr,
        )
        return 2
    (args.out / "wheels").mkdir(parents=True, exist_ok=True)
    for command, target in plan:
        print("+", _show(command, target), flush=True)
        if target is None:
            done = subprocess.run(_real(command, uvx), check=False)
        else:
            done = subprocess.run(command, capture_output=True, check=False)
            if done.returncode == 0:
                target.write_bytes(_strip_markers(done.stdout.decode("utf-8")).encode("utf-8"))
        if done.returncode != 0:
            print("failed (exit %d): %s" % (done.returncode, " ".join(command)), file=sys.stderr)
            return done.returncode
    print("bundle ready: %s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
