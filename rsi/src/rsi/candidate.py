"""Candidates: prompt files and memory config keys scored on the test instance.

A candidate is a folder with `candidate.toml` and the prompt files it names:

```toml
id = "selector-v2"
parent = "baseline"                # the record or candidate it was derived from
description = "Shorter selector prompt"

[prompts]                          # surface = file in this folder
selector = "selector.md"

[config]                           # memory keys, set with `assistant config set`
"memory.v3.someLaneSize" = 12
```

`rsi eval --candidate <folder>` hands it to `vellum_eval` as an overlay (`--workspace-file`,
`--config`), which applies it after every restore of the clean bundle, so each run starts from the
clean instance and nothing has to be undone afterwards. Optimizers only write these folders; they
never touch Vellum code.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# Surface -> (config key that points at the override file, writes memory?)
SURFACES: dict[str, tuple[str, bool]] = {
    "selector": ("memory.v3.selectorPromptPath", False),
    "router": ("memory.v2.router.router_prompt_path", False),
    "consolidation": ("memory.substrate.consolidation_prompt_path", True),
    "retrospective": ("memory.retrospective.promptPath", True),
}

# Keys that only shape retrieval. Any other memory key is treated as a write-path change.
READ_PREFIXES = ("memory.v3.", "memory.v2.router.")

# Keys the harness itself sets to build memory and then freeze it; a candidate can't move them.
HARNESS_KEYS = {
    "memory.retrospective.enabled",
    "memory.retrospective.sweepIntervalMs",
    "memory.retrospective.sweepLookbackMs",
    "memory.substrate.sweep_enabled",
    "memory.substrate.consolidation_max_buffer_lines",
}

WORKSPACE_DIR = "rsi-candidate"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_PROMPT_BYTES = 1024 * 1024


class CandidateError(ValueError):
    pass


@dataclass(frozen=True)
class Candidate:
    id: str
    parent: str | None
    folder: Path
    description: str = ""
    prompts: dict[str, str] = field(default_factory=dict)
    """surface -> file name in `folder`."""
    config: dict[str, object] = field(default_factory=dict)

    @property
    def surfaces(self) -> list[str]:
        return sorted(self.prompts) + (["config"] if self.config else [])

    @property
    def write_path(self) -> bool:
        """True when the candidate changes how memory is written, so memory must be rebuilt."""
        if any(SURFACES[s][1] for s in self.prompts):
            return True
        return any(not key.startswith(READ_PREFIXES) for key in self.config)

    @property
    def has_read_path(self) -> bool:
        """True when the candidate also changes read-path prompts or keys."""
        if any(not SURFACES[s][1] for s in self.prompts):
            return True
        return any(key.startswith(READ_PREFIXES) for key in self.config)

    def write_signature(self) -> dict:
        """What of this candidate shapes the built memory: write-path prompt hashes and keys."""
        prompts = {
            s: hashlib.sha256((self.folder / f).read_bytes()).hexdigest()
            for s, f in sorted(self.prompts.items())
            if SURFACES[s][1]
        }
        config = {k: v for k, v in sorted(self.config.items()) if not k.startswith(READ_PREFIXES)}
        return {"prompts": prompts, "config": config} if prompts or config else {}

    def _dest(self, surface: str) -> str:
        return f"{WORKSPACE_DIR}/{self.id}/{Path(self.prompts[surface]).name}"

    def overlay_args(self) -> list[str]:
        """`vellum_eval` options that apply this candidate after every restore."""
        args: list[str] = []
        for surface in sorted(self.prompts):
            src = (self.folder / self.prompts[surface]).resolve()
            args += ["--workspace-file", f"{src}={self._dest(surface)}"]
        for surface in sorted(self.prompts):
            args += ["--config", f"{SURFACES[surface][0]}={json.dumps(self._dest(surface))}"]
        for key, value in self.config.items():
            args += ["--config", f"{key}={json.dumps(value)}"]
        return args

    def meta(self) -> dict:
        """What the record keeps: ids, keys, values and file hashes, never prompt text."""
        return {
            "id": self.id,
            "parent": self.parent,
            "description": self.description,
            "surfaces": self.surfaces,
            "write_path": self.write_path,
            "config": dict(self.config),
            "prompts": {
                s: hashlib.sha256((self.folder / f).read_bytes()).hexdigest()
                for s, f in sorted(self.prompts.items())
            },
        }


def load_candidate(folder: str | Path) -> Candidate:
    folder = Path(folder).expanduser().resolve()
    path = folder / "candidate.toml"
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise CandidateError(f"no candidate.toml in {folder}") from None
    except tomllib.TOMLDecodeError as err:
        raise CandidateError(f"{path}: {err}") from None
    unknown = set(data) - {"id", "parent", "description", "prompts", "config"}
    if unknown:
        raise CandidateError(f"{path}: unknown fields {sorted(unknown)}")
    cid = data.get("id")
    if not isinstance(cid, str) or not ID_RE.match(cid) or cid == "baseline":
        raise CandidateError(
            f"{path}: id must be lowercase letters, digits, '.', '_' or '-' (not 'baseline')"
        )
    parent = data.get("parent")
    if parent is not None and not isinstance(parent, str):
        raise CandidateError(f"{path}: parent must be a string")
    prompts = data.get("prompts", {})
    config = data.get("config", {})
    if not isinstance(prompts, dict) or not isinstance(config, dict):
        raise CandidateError(f"{path}: [prompts] and [config] must be tables")
    for surface, name in prompts.items():
        if surface not in SURFACES:
            raise CandidateError(
                f"{path}: unknown prompt surface {surface!r}, use {sorted(SURFACES)}"
            )
        if not isinstance(name, str) or Path(name).name != name:
            raise CandidateError(f"{path}: prompt {surface} must be a file name in the folder")
        file = folder / name
        if not file.is_file() or file.is_symlink():
            raise CandidateError(f"{path}: prompt file {name} is missing or a symlink")
        size = file.stat().st_size
        if size == 0 or size > MAX_PROMPT_BYTES:
            raise CandidateError(f"{path}: prompt file {name} is empty or over 1 MiB")
    # The v2 twin of the consolidation prompt key is a prompt path too.
    prompt_keys = {key for key, _ in SURFACES.values()} | {"memory.v2.consolidation_prompt_path"}
    for key, value in config.items():
        if not key.startswith("memory."):
            raise CandidateError(f"{path}: config key {key!r} is outside memory.*")
        if key in HARNESS_KEYS:
            raise CandidateError(f"{path}: {key} is set by the eval harness, not by a candidate")
        if key in prompt_keys:
            raise CandidateError(f"{path}: set {key} through [prompts], not [config]")
        if isinstance(value, dict):
            raise CandidateError(f"{path}: config {key} must be a single value, not a table")
    if not prompts and not config:
        raise CandidateError(f"{path}: a candidate changes at least one prompt or config key")
    return Candidate(
        id=cid,
        parent=parent,
        folder=folder,
        description=str(data.get("description", "")),
        prompts=dict(prompts),
        config=dict(config),
    )
