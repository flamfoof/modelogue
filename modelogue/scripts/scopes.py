# SPDX-License-Identifier: MPL-2.0
"""Choose which sessions share an inbox: one folder, one Git project, or the whole account.

Each scope has its own database, so a query cannot reach mail from another one.
This keeps mail apart. It does not protect it from other programs under the same account.
"""
import hashlib
import json
import os
import re
import secrets
import time
from collections import namedtuple
from pathlib import Path
from urllib.parse import urlsplit


MODES = {"project": "sessions working in the same Git repository", "directory": "sessions started in the same folder",
         "global": "every session on this computer"}
# On these services every form of an address leads to the same repository, whatever its letter case.
SERVICES = ("github.com", "gitlab.com", "bitbucket.org")
PORTS = {"ssh": 22, "https": 443, "http": 80, "git": 9418}
Place = namedtuple("Place", "folder scope name detail origin git", defaults=(None, None))
GLOBAL = Place(None, "global", "Global", "Every session outside a separate inbox")


def home():
    return Path.home() / ".modelogue"


def saved():
    """Return the chosen scope, or None. A damaged file must not fall back to sharing."""
    path, known = home() / "settings.json", settings()
    if known is None or list(known) == ["keep_hours"]:  # Saving that one does not choose a scope.
        return None
    scope = known.get("scope")
    if scope not in MODES:
        raise ValueError(f"No valid scope in {path}. Run the scope command with {', '.join(MODES)}")
    return scope


def settings():
    """Return everything in the settings file, or None if there is none."""
    path = home() / "settings.json"
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise ValueError(f"Cannot read {path}: {error}") from error
    if not isinstance(known, dict):
        raise ValueError(f"Cannot read {path}: expected an object")
    return known


def save(scope):
    store("scope", scope)


def store(name, value):
    """Change one setting and keep the others. A damaged file is replaced."""
    home().mkdir(mode=0o700, exist_ok=True)
    path = home() / "settings.json"
    try:
        known = settings() or {}
    except ValueError:
        known = {}
    draft = path.with_name(f"settings.{os.getpid()}.tmp")
    draft.write_text(json.dumps({**known, name: value}, indent=2) + "\n", encoding="utf-8")
    os.replace(draft, path)


def repository(start):
    """Return the shared Git folder for a path. Worktrees lead to their main repository."""
    for folder in (start, *start.parents):
        git = folder / ".git"
        if git.is_dir():
            return folder, git
        if git.is_file():
            target = git.read_text(encoding="utf-8", errors="replace").partition("gitdir:")[2].strip()
            if not target:
                raise ValueError(f"Cannot read {git}")
            git = (folder / target).resolve()
            if not git.is_dir():
                raise ValueError(f"{folder / '.git'} points to a repository that moved or was deleted: {git}")
            common = git / "commondir"
            return folder, (git / common.read_text(encoding="utf-8").strip()).resolve() if common.is_file() else git
    return None


def remote(git):
    """Return a comparable origin address without credentials, or None if it cannot identify a repository."""
    try:
        text = (git / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = re.search(r'^\s*\[remote "origin"\]([^\[]*)', text, re.MULTILINE)
    url = section and re.search(r"^[ \t]*url[ \t]*=[ \t]*(.+?)[ \t\r]*$", section[1], re.MULTILINE)
    if not url:
        return None
    url = url[1].strip('"')
    if "://" in url:
        parts = urlsplit(url)
        scheme, host, path = parts.scheme.lower(), parts.hostname, parts.path
        user = parts.username if scheme == "ssh" else None
        if parts.query:
            return None  # It may select the repository, or hold a credential that must not be stored.
        try:
            port = parts.port if parts.port != PORTS.get(scheme) else None
        except ValueError:
            return None
    else:
        # The short SSH form. One letter before the colon is a Windows drive.
        short = re.fullmatch(r"(?:([^@/\\]+)@)?([^:/\\]{2,}):(.+)", url)
        if not short:
            return None
        user, host, path = short.groups()
        # Without a leading slash, the path starts in the user's home folder on an ordinary server.
        scheme, port = "ssh" if path.startswith("/") else "home", None
    name = path.strip("/")
    if not host or not name:
        return None
    host = host.lower()
    if host in SERVICES and not port:
        return f"{host}/{name.removesuffix('.git')}".lower()
    # Nothing is known about other servers, so two forms of an address may be two repositories. Even
    # "app" and "app.git" can both exist.
    if scheme == "home":
        return f"{user + '@' if user else ''}{host}:{name}"
    user = f"{user}@" if user and user != "git" else ""
    return f"{scheme}://{user}{host}{f':{port}' if port else ''}/{name}"


def registered():
    """List every separate inbox that was ever used."""
    places = []
    for about in sorted((home() / "inboxes").glob("*/place.json")):
        try:
            places.append(Place(about.parent, **json.loads(about.read_text(encoding="utf-8"))))
        except (ValueError, TypeError, OSError):
            continue
    return places


def marker(git):
    """Return the inbox ID kept inside a repository. It moves with the repository and disappears with it."""
    path = git / "modelogue"
    for _ in range(20):
        try:
            key = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        if key:
            break
        time.sleep(0.05)  # Another process is writing it.
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise ValueError(f"{path} does not hold a valid inbox ID. Delete it to start a new inbox")
    return key


def project_place(folder, git):
    """The ID decides. An origin address only connects a clone that has no ID yet."""
    key, address, places = marker(git), remote(git), registered()
    owner = next((item for item in places if address and item.origin == address), None)
    if key:
        known = next((item for item in places if item.folder.name == key), None)
        origin = known and known.origin or (address if not owner else None)
    elif owner:
        key, origin = owner.folder.name, address
    else:
        key = hashlib.sha256(address.encode()).hexdigest()[:32] if address else secrets.token_hex(16)
        origin = address
    root = git.parent if git.name == ".git" else folder
    name, detail = (re.split("[/:]", origin)[-1].removesuffix(".git"), origin) if origin else (root.name, str(root))
    return Place(home() / "inboxes" / key, "project", name, detail, origin, git)


def resolve(scope=None, start=None):
    """Find the inbox for a folder. Nothing is created."""
    scope = scope or saved() or "global"
    start = Path(start or ".").resolve()
    if not start.is_dir():
        raise ValueError(f"No such folder: {start}")
    if scope == "directory":
        key = hashlib.sha256(os.path.normcase(start).encode()).hexdigest()[:32]
        return Place(home() / "inboxes" / key, scope, start.name or str(start), str(start))
    found = repository(start) if scope == "project" else None
    return project_place(*found) if found else GLOBAL._replace(folder=home())


def prepare(chosen):
    """Create the inbox. Return its place, and True the first time a separate inbox is used."""
    if chosen.git:
        try:
            with (chosen.git / "modelogue").open("x", encoding="utf-8") as file:
                file.write(chosen.folder.name + "\n")
        except FileExistsError:
            # Another session may have been first since this place was resolved, so join its inbox.
            chosen = chosen._replace(folder=chosen.folder.with_name(marker(chosen.git)))
        except OSError as error:
            raise ValueError(f"Cannot save the inbox ID in {chosen.git}: {error}") from error
    new = not chosen.folder.exists()
    chosen.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if chosen.scope == "global":
        return chosen, False
    about = chosen.folder / "place.json"
    text = json.dumps(dict(scope=chosen.scope, name=chosen.name, detail=chosen.detail, origin=chosen.origin))
    if not about.exists() or about.read_text(encoding="utf-8") != text:
        draft = about.with_name(f"place.{os.getpid()}.tmp")
        draft.write_text(text, encoding="utf-8")
        os.replace(draft, about)
    return chosen, new


def parent_inbox(start):
    """Return the nearest folder above this one that has its own directory inbox."""
    for folder in Path(start or ".").resolve().parents:
        if (resolve("directory", folder).folder / "board.sqlite3").is_file():
            return folder
    return None


def everywhere():
    """List every inbox that holds a database."""
    places = [GLOBAL._replace(folder=home()), *registered()]
    return [item for item in places if (item.folder / "board.sqlite3").is_file()]
