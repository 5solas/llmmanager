"""Turning the site file into generated files.

Each renderer module (``opencode``, ``hermes``, ``omo``, ``shared``) exposes
``build(site) -> List[Artifact]``. This package collects their artifacts, adds
INSTALL.md, and writes everything under an output folder. Nothing here writes
to the user's home; that is the job of `install`.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Dict, List, Optional

from llmmanager.contracts import KIND_DOC, Artifact
from llmmanager.errors import LlmManagerError
from llmmanager.render import installdoc
from llmmanager.site import Site, expand_path

Builder = Callable[[Site], list[Artifact]]

_RENDERERS = ("opencode", "hermes", "omo", "shared")


def _default_builders() -> list[Builder]:
    # Imported here, not at module import time, so that loading this package
    # never depends on the renderer modules.
    return [importlib.import_module("llmmanager.render.%s" % name).build for name in _RENDERERS]


def _reject_duplicates(artifacts: Sequence[Artifact]) -> None:
    by_relpath: dict[str, Artifact] = {}
    by_dest: dict[Any, Artifact] = {}
    for artifact in artifacts:
        if artifact.relpath in by_relpath:
            raise LlmManagerError("render produced two files with the same output path: %s" % artifact.relpath)
        by_relpath[artifact.relpath] = artifact
        if artifact.kind == KIND_DOC or not artifact.dest:
            continue
        # Compared as paths so that separator and (on Windows) case differences do not hide a clash.
        key = expand_path(artifact.dest)
        if key in by_dest:
            raise LlmManagerError(
                "two generated files would be installed to the same place %s: %s and %s; "
                "give them different folders under 'paths' in the site file"
                % (artifact.dest, by_dest[key].relpath, artifact.relpath)
            )
        by_dest[key] = artifact


def render_all(site: Site, builders: Sequence[Builder] | None = None) -> list[Artifact]:
    """Build every artifact for ``site`` and append INSTALL.md. Raises LlmManagerError on clashing paths."""
    if builders is None:
        builders = _default_builders()
    artifacts: list[Artifact] = []
    for build in builders:
        artifacts.extend(build(site))
    artifacts.append(installdoc.build(site, artifacts))
    _reject_duplicates(artifacts)
    return artifacts


def write_out(artifacts: Sequence[Artifact], out_dir: Path) -> list[Path]:
    """Write each artifact's content to ``out_dir/relpath`` (UTF-8, LF newlines). Returns the written paths."""
    out_dir = Path(out_dir)
    paths: list[Path] = []
    for artifact in artifacts:
        path = out_dir.joinpath(*artifact.relpath.split("/"))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(artifact.content.replace("\r\n", "\n"))
        except OSError as exc:
            raise LlmManagerError("cannot write %s: %s" % (path, exc))
        paths.append(path)
    return paths
