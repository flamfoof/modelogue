# SPDX-License-Identifier: MPL-2.0
"""Modelogue discussion settings, independent of the host client's configuration."""
import json
import re


EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
}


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
        raise ValueError("Discussion settings support Claude and Codex")
    # Null delegates to the CLI. Preserve the previous Claude low-effort default.
    defaults = {"model": None, "effort": "low" if client == "claude" else None}
    return defaults | profiles.get(client, {}) | profiles.get(key, {})
