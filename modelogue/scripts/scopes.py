# SPDX-License-Identifier: MPL-2.0
"""Choose which sessions share an inbox: one folder, one Git project, or the whole account.

Each scope has its own database, so a query cannot reach mail from another one.
This keeps mail apart. It does not protect it from other programs under the same account.
"""
import hashlib
import json
import os
import re
from collections import namedtuple
from pathlib import Path
from urllib.parse import urlsplit


MODES = {"project": "sessions working in the same Git repository", "directory": "sessions started in the same folder",
         "global": "every session on this computer"}
# These hosts ignore letter case in repository paths. Others may hold two that differ only in case.
CASELESS = ("github.com", "gitlab.com", "bitbucket.org")
PORTS = {"ssh": 22, "https": 443, "http": 80, "git": 9418}
Place = namedtuple("Place", "folder scope name detail")


def home():
    return Path.home() / ".modelogue"


def saved():
    """Return the chosen scope, or None. A damaged file must not fall back to sharing."""
    path = home() / "settings.json"
    try:
        scope = json.loads(path.read_text(encoding="utf-8")).get("scope")
    except FileNotFoundError:
        return None
    except (ValueError, AttributeError) as error:
        raise ValueError(f"Cannot read {path}: {error}") from error
    if scope not in MODES:
        raise ValueError(f"No valid scope in {path}. Run the scope command with {', '.join(MODES)}")
    return scope


def save(scope):
    home().mkdir(mode=0o700, exist_ok=True)
    path = home() / "settings.json"
    draft = path.with_name(f"settings.{os.getpid()}.tmp")
    draft.write_text(json.dumps({"scope": scope}, indent=2) + "\n", encoding="utf-8")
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
            common = git / "commondir"
            return folder, (git / common.read_text(encoding="utf-8").strip()).resolve() if common.is_file() else git
    return None


def remote(git):
    """Return host/owner/name for the origin remote, without credentials. None if it is not an address."""
    try:
        text = (git / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = re.search(r'^\s*\[remote "origin"\]([^\[]*)', text, re.MULTILINE)
    url = section and re.search(r"^\s*url\s*=\s*(\S+)", section[1], re.MULTILINE)
    if not url:
        return None
    url = url[1].strip('"')
    if "://" in url:
        parts = urlsplit(url)
        host, path = parts.hostname, parts.path
        try:
            if host and parts.port and parts.port != PORTS.get(parts.scheme.lower()):
                host += f":{parts.port}"
        except ValueError:
            return None
    else:
        # The short SSH form. One letter before the colon is a Windows drive.
        short = re.fullmatch(r"(?:[^@/\\]+@)?([^:/\\]{2,}):(.+)", url)
        host, path = short.groups() if short else (None, "")
    path = path.strip("/").removesuffix(".git").strip("/")
    if not host or not path:
        return None
    host = host.lower()
    return f"{host}/{path.lower() if host in CASELESS else path}"


def place(scope, identity, name, detail):
    slug = re.sub(r"[^\w.-]+", "-", name).strip("-.")[:40] or "inbox"
    key = hashlib.sha256(f"{scope}\0{identity}".encode()).hexdigest()[:16]
    return Place(home() / "inboxes" / f"{slug}-{key}", scope, slug, detail)


def resolve(scope=None, start=None):
    """Find the inbox for a folder. Nothing is created."""
    scope = scope or saved() or "global"
    start = Path(start or ".").resolve()
    if not start.is_dir():
        raise ValueError(f"No such folder: {start}")
    if scope == "directory":
        return place(scope, os.path.normcase(start), start.name, str(start))
    found = repository(start) if scope == "project" else None
    if not found:
        return Place(home(), "global", "Global", "Every session outside a separate inbox")
    folder, git = found
    # The first inbox wins, so adding a remote later does not hide its mail.
    local = place(scope, os.path.normcase(git), (git.parent if git.name == ".git" else folder).name, str(folder))
    address = remote(git)
    if address and not local.folder.exists():
        return place(scope, address, address.rsplit("/", 1)[1], address)
    return local


def prepare(chosen):
    """Create the inbox folder. Return True the first time a separate inbox is used."""
    new = not chosen.folder.exists()
    chosen.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    about = chosen.folder / "place.json"
    if chosen.scope != "global" and not about.exists():
        about.write_text(json.dumps(dict(scope=chosen.scope, name=chosen.name, detail=chosen.detail)), encoding="utf-8")
    return new and chosen.scope != "global"


def everywhere():
    """List every inbox that holds a database."""
    places = [Place(home(), "global", "Global", "Every session outside a separate inbox")]
    for about in sorted((home() / "inboxes").glob("*/place.json")):
        try:
            places.append(Place(about.parent, **json.loads(about.read_text(encoding="utf-8"))))
        except (ValueError, TypeError, OSError):
            continue
    return [item for item in places if (item.folder / "board.sqlite3").is_file()]
