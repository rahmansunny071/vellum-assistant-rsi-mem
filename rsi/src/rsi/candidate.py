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

[models]                           # call site = profile from rsi/eval/profiles.toml
memoryRetrospective = "claude-sonnet"
```

A `[models]` entry routes one LLM call site to a profile: the overlay writes the profile's
definition to `llm.profiles.<name>` and sets `llm.callSites.<site>.profile`. Routing a write-path
call site (the retrospective, consolidation or sweep) changes the built memory, so it is part of
the write signature and gets its own snapshots.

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

# Call sites a candidate may route, and which of them write memory (routing those rebuilds it).
CALL_SITES = {
    "mainAgent",
    "memoryRetrospective",
    "memoryV2Consolidation",
    "memoryV2Sweep",
    "memoryV3SelectL2",
    "recall",
}
WRITE_CALL_SITES = {"memoryRetrospective", "memoryV2Consolidation", "memoryV2Sweep"}
PROFILES_FILE = Path(__file__).resolve().parents[2] / "eval" / "profiles.toml"
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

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
    models: dict[str, str] = field(default_factory=dict)
    """call site -> profile name."""
    profiles: dict[str, dict] = field(default_factory=dict)
    """profile name -> its definition, for the profiles `models` uses."""

    @property
    def surfaces(self) -> list[str]:
        return (
            sorted(self.prompts)
            + (["config"] if self.config else [])
            + (["models"] if self.models else [])
        )

    @property
    def write_path(self) -> bool:
        """True when the candidate changes how memory is written, so memory must be rebuilt."""
        if any(SURFACES[s][1] for s in self.prompts):
            return True
        if any(site in WRITE_CALL_SITES for site in self.models):
            return True
        return any(not key.startswith(READ_PREFIXES) for key in self.config)

    @property
    def has_read_path(self) -> bool:
        """True when the candidate also changes read-path prompts or keys."""
        if any(not SURFACES[s][1] for s in self.prompts):
            return True
        if any(site not in WRITE_CALL_SITES for site in self.models):
            return True
        return any(key.startswith(READ_PREFIXES) for key in self.config)

    @property
    def overlays_every_site(self) -> bool:
        """True when `[models]` sets every memory call site and nothing else touches the read path.

        Such a candidate re-sets every read-path key a snapshot could carry, so its snapshots can be
        shared with candidates of the same kind (the write signature marks them)."""
        if set(self.models) != set(CALL_SITES):
            return False
        if any(not SURFACES[s][1] for s in self.prompts):
            return False
        return not any(key.startswith(READ_PREFIXES) for key in self.config)

    @property
    def snapshot_shareable(self) -> bool:
        """Whether the memory snapshots this candidate builds may be cached for others."""
        return not self.has_read_path or self.overlays_every_site

    def write_signature(self) -> dict:
        """What of this candidate shapes the built memory: write-path prompt hashes and keys."""
        prompts = {
            s: hashlib.sha256((self.folder / f).read_bytes()).hexdigest()
            for s, f in sorted(self.prompts.items())
            if SURFACES[s][1]
        }
        config = {k: v for k, v in sorted(self.config.items()) if not k.startswith(READ_PREFIXES)}
        # Every site but the main agent runs while memory is built (consolidation calls `recall`
        # and its turns get v3 selection), so an every-site candidate keys all of them.
        build_sites = CALL_SITES - {"mainAgent"} if self.overlays_every_site else WRITE_CALL_SITES
        models = {
            site: {"profile": p, **self.profiles[p]}
            for site, p in sorted(self.models.items())
            if site in build_sites
        }
        out: dict = {"prompts": prompts, "config": config} if prompts or config else {}
        if models:
            out = {"prompts": prompts, "config": config, "models": models}
            if self.overlays_every_site:
                out["every_site"] = True
        return out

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
        # Profiles first, so a call site never points at a profile the instance doesn't have.
        # The `rsi-` prefix keeps them apart from the instance's managed profiles.
        for name in sorted(set(self.models.values())):
            args += ["--config", f"llm.profiles.rsi-{name}={json.dumps(self.profiles[name])}"]
        for site, name in sorted(self.models.items()):
            # The whole entry, so a model or provider pinned on the instance can't override it.
            args += ["--config", f"llm.callSites.{site}={json.dumps({'profile': f'rsi-{name}'})}"]
            if site == "mainAgent":
                # The resolver puts `llm.activeProfile` above the call-site profile for mainAgent.
                args += ["--config", f"llm.activeProfile={json.dumps(f'rsi-{name}')}"]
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
            "models": {
                s: {"profile": p, **self.profiles[p]} for s, p in sorted(self.models.items())
            },
            "prompts": {
                s: hashlib.sha256((self.folder / f).read_bytes()).hexdigest()
                for s, f in sorted(self.prompts.items())
            },
        }


def load_profiles(path: Path = PROFILES_FILE) -> dict[str, dict]:
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise CandidateError(f"no profiles file at {path}") from None
    for name, body in data.items():
        if not PROFILE_RE.match(name) or not isinstance(body, dict):
            raise CandidateError(f"{path}: profile {name!r} must be a [table] with a simple name")
        if not isinstance(body.get("provider"), str) or not isinstance(body.get("model"), str):
            raise CandidateError(f"{path}: profile {name!r} needs a provider and a model")
    return data


def load_candidate(folder: str | Path, profiles_file: Path = PROFILES_FILE) -> Candidate:
    folder = Path(folder).expanduser().resolve()
    path = folder / "candidate.toml"
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise CandidateError(f"no candidate.toml in {folder}") from None
    except tomllib.TOMLDecodeError as err:
        raise CandidateError(f"{path}: {err}") from None
    unknown = set(data) - {"id", "parent", "description", "prompts", "config", "models"}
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
    models = data.get("models", {})
    if not isinstance(models, dict):
        raise CandidateError(f"{path}: [models] must be a table")
    profiles: dict[str, dict] = {}
    if models:
        known = load_profiles(profiles_file)
        for site, name in models.items():
            if site not in CALL_SITES:
                raise CandidateError(
                    f"{path}: unknown call site {site!r} in [models], use {sorted(CALL_SITES)}"
                )
            if not isinstance(name, str) or name not in known:
                raise CandidateError(
                    f"{path}: [models] {site} names unknown profile {name!r}, "
                    f"use one of {sorted(known)} ({profiles_file.name})"
                )
            profiles[name] = known[name]
    if not prompts and not config and not models:
        raise CandidateError(
            f"{path}: a candidate changes at least one prompt, config key or call-site model"
        )
    return Candidate(
        id=cid,
        parent=parent,
        folder=folder,
        description=str(data.get("description", "")),
        prompts=dict(prompts),
        config=dict(config),
        models=dict(models),
        profiles=profiles,
    )
