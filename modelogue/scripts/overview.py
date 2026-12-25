# SPDX-License-Identifier: MPL-2.0
"""Show the known sessions and models as text for people. Starts no client and changes nothing."""
from datetime import datetime, timezone

import model_settings
from programs import find

NAMES = {"claude": "Claude", "codex": "Codex", "ollama": "Ollama"}


def ago(session):
    if session["status"] == "offline":
        return "offline"
    seen = datetime.strptime(session["last_seen_utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    minutes = int((datetime.now(timezone.utc) - seen).total_seconds() // 60)
    for size, unit in ((1440, "day"), (60, "hour"), (1, "minute")):
        if minutes >= size:
            count = minutes // size
            return f"{count} {unit}{'s' if count > 1 else ''} ago"
    return "just now"


def models(client):
    if client not in NAMES:
        return ["  Models: not available, because Modelogue cannot read this client's list"]
    try:
        found = model_settings.catalog(client)
    except ValueError as error:
        return [f"  Models: {error}"]
    return ["  Models", *(f"    {name}{' (current)' if name == found['client_selection'] else ''}" for name in found["models"])]


def text(place, sessions, wanted):
    """Return the list for one client, or for all of them."""
    groups = {}
    for session in sessions:
        groups.setdefault(session["address"].split(" | ")[0].lower(), []).append(session)
    wanted = wanted.lower()
    if wanted != "all" and wanted not in groups and wanted not in NAMES:
        known = [NAMES.get(name) or rows[0]["address"].split(" | ")[0] for name, rows in groups.items()]
        raise ValueError(f"No session of {wanted} has used the inbox for {place}. "
                         f"Choose all, {', '.join(dict.fromkeys([*known, *NAMES.values()]))}")
    lines = [f"Inbox: {place}"]
    for client in [wanted] if wanted != "all" else [*NAMES, *(name for name in groups if name not in NAMES)]:
        rows = groups.get(client, [])
        # Without this, Ollama would cost everyone else a failed connection.
        if wanted == "all" and client == "ollama" and not rows and not find("ollama"):
            continue
        listed = models(client)
        if wanted == "all" and not rows and len(listed) == 1 and not find(client):
            continue
        width = max((len(row["address"]) for row in rows), default=0)
        lines += ["", NAMES.get(client) or rows[0]["address"].split(" | ")[0]]
        lines += ["  Sessions", *(f"    {row['address']:<{width}}  {ago(row)}" for row in rows)] if rows else [
            "  Sessions: none in this inbox yet"]
        lines += listed
    return "\n".join(lines)
