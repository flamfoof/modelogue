# SPDX-License-Identifier: MPL-2.0
"""Modelogue discussion settings, independent of the host client's configuration."""
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import local_models

EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
    "ollama": (),
}

# A profile names an effort level and never changes the model.
PROFILES = {"economy": "low", "balanced": "medium", "performance": "high"}


def load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise ValueError(f"Invalid {path}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("models.json must map clients or session addresses to settings")
    profiles = {}
    for name, options in data.items():
        parts = [part.strip() for part in name.lower().split("|")]
        client = parts[0]
        key = " | ".join(parts)
        if (client not in EFFORTS or len(parts) > 2 or not all(parts)
                or not name.isprintable() or key in profiles):
            raise ValueError(f"Invalid or duplicate models.json address: {name!r}")
        if not isinstance(options, dict) or options.keys() - {"model", "effort"}:
            raise ValueError(f"Expected model and/or effort settings for {name}")
        model = options.get("model")
        if model is not None and not (isinstance(model, str) and
                                      re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*", model)):
            raise ValueError(f"Invalid model ID for {name}")
        effort = options.get("effort")
        if effort is not None and effort not in EFFORTS[client]:
            raise ValueError(f"Invalid effort for {name}. Choose from {', '.join(EFFORTS[client])}")
        profiles[key] = options
    return profiles


def resolve(profiles, address):
    key = address.lower()
    client = key.split(" | ")[0]
    if client not in EFFORTS:
        raise ValueError("Discussion settings support Claude, Codex and Ollama")
    # Null delegates to the CLI. Preserve the previous Claude low-effort default.
    defaults = {"model": None, "effort": "low" if client == "claude" else None}
    return defaults | profiles.get(client, {}) | profiles.get(key, {})


def catalog(client):
    """Read just the local picker data. Never start a client to populate a cache."""
    if client == "ollama":
        names = [name for name, found in local_models.models().items() if not found["problem"]]
        if not names:
            raise ValueError("Ollama has no local model yet. Run: ollama pull NAME")
        return dict(fetched_at=datetime.now(timezone.utc).isoformat(), client_selection=names[0] if len(names) == 1 else None,
                    models={name: [] for name in names}, provider_suggested_effort={})
    home = Path.home()
    selected = None
    try:
        if client == "codex":
            folder = Path(os.environ.get("CODEX_HOME") or home / ".codex")
            cache = json.loads((folder / "models_cache.json").read_bytes())
            fetched = cache["fetched_at"]
            models = {m["slug"]: [e["effort"] for e in m["supported_reasoning_levels"]]
                      for m in cache["models"] if m.get("visibility") == "list"}
            suggested = {m["slug"]: m.get("default_reasoning_level") for m in cache["models"]}
            try:
                import tomllib
                with (folder / "config.toml").open("rb") as stream:
                    selected = tomllib.load(stream).get("model")
            except (ImportError, OSError, ValueError):
                pass  # Python 3.10 can still list models and select an explicit ID.
        else:
            folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
            latest = None
            for path in (folder / "cache/model-catalog").glob("*.json"):
                try:
                    entry = json.loads(path.read_bytes())
                except (OSError, ValueError):
                    continue
                data = entry.get("catalog", {}) if isinstance(entry, dict) else {}
                if data.get("surface") != "cc" or "state" not in data:
                    continue
                if latest is None or entry["fetchedAt"] > latest["fetchedAt"]:
                    latest = entry
            if latest is None:
                raise ValueError("No Claude Code catalog")
            fetched = datetime.fromtimestamp(latest["fetchedAt"] / 1000, timezone.utc).isoformat()
            data = latest["catalog"]
            selected = data["state"].get("model")
            models = {m["id"]: [e["id"] for e in (m.get("thinking") or {}).get("effort_options", [])]
                      for m in data["config"]["models"]}
            suggested = {m["id"]: e["id"] for m in data["config"]["models"]
                         for e in (m.get("thinking") or {}).get("effort_options", [])
                         if (e.get("badge") or {}).get("message") == "Recommended"}
        if not models:
            raise ValueError("Empty catalog")
        models = {name: [level for level in levels if level in EFFORTS[client]]
                  for name, levels in models.items() if isinstance(name, str)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError(f"No readable {client} catalog. Open the client's model picker and retry.") from error
    # The provider's own hint, not a measured Modelogue recommendation.
    suggested = {name: suggested[name] for name, levels in models.items() if suggested.get(name) in levels}
    return dict(fetched_at=fetched, client_selection=selected if selected in models else None,
                models=models, provider_suggested_effort=suggested)


def profile_of(settings):
    return next((name for name, effort in PROFILES.items() if effort == settings["effort"]), "custom")


def describe(path, address, available=False):
    settings = resolve(load(path), address)
    client = address.split(" | ")[0].lower()
    settings["profile"] = "local" if client == "ollama" else profile_of(settings)
    if available:
        settings.update(catalog(client))
    return settings


def choose(path, address, selection, effort):
    """Return validated profiles without saving. A None selection keeps the current model."""
    profiles = load(path)
    key = address.lower()
    client = key.split(" | ")[0]
    current = resolve(profiles, address)
    if selection == "current" and current["model"]:
        raise ValueError("A model is already pinned. Specify an explicit ID to change it.")
    if effort is not None and not EFFORTS[client]:
        raise ValueError("Local models have no effort level or profile to choose")
    if effort is not None and effort not in EFFORTS[client]:
        raise ValueError(f"Invalid effort. Choose from {', '.join(EFFORTS[client])}")
    model = current["model"] if selection is None else None if selection == "default" else selection
    levels = None
    try:
        available = catalog(client) if model else None
    except ValueError:
        if selection is not None:
            raise
        available = None  # An effort change alone should not depend on a cached list.
    if available:
        if client == "ollama" and model != "current":
            model = local_models.tagged(model)
        if model == "current":
            model = available["client_selection"]
        if selection is not None and (not model or model not in available["models"]):
            raise ValueError("Choose a visible model ID from models --list")
        levels = available["models"].get(model)
    if effort is None:
        effort = current["effort"]
    if effort and levels and effort not in levels:
        raise ValueError(f"{model} does not list effort {effort}")
    if selection is None:
        # Only effort changes, so a session keeps inheriting its client's model.
        profiles[key] = dict(profiles.get(key, {}), effort=effort)
    else:
        profiles[key] = dict(model=model, effort=effort)
    return profiles


def save(path, profiles):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        candidate = Path(tmp.name)
    try:
        candidate.write_text(json.dumps(profiles, indent=2) + "\n", encoding="utf-8")
        load(candidate)  # Validate discovered values before replacing any user settings.
        candidate.replace(path)
    finally:
        candidate.unlink(missing_ok=True)


def copy(path, old, new, replace):
    """Give a renamed session its earlier settings. The old name keeps them for other inboxes."""
    profiles = load(path)
    if old.lower() in profiles and (replace or new.lower() not in profiles):
        save(path, dict(profiles, **{new.lower(): profiles[old.lower()]}))


def initialize(path, address, selection, effort):
    if selection == "default":
        raise ValueError("Choose a visible model ID from models --list")
    profiles = choose(path, address, selection, effort)
    save(path, profiles)
    return profiles[address.lower()]
