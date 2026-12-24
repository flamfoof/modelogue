# SPDX-License-Identifier: MPL-2.0
"""Turn the colors of an Oh My Posh theme into colors for the dashboard.

A prompt theme colors segments and rarely says what the page behind them looks like. The path segment
supplies the accent, the closest green, red, yellow and so on supply the matching states, and the
darkest color tints the background. Lightness changes where text would be hard to read."""
import colorsys
import json
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path

try:
    import tomllib
except ImportError:
    tomllib = None  # Python 3.10 can still use JSON themes.

HEX = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
NAMED = dict(black="#0c0c0c", red="#c50f1f", green="#13a10e", yellow="#c19c00", blue="#0037da", magenta="#881798",
             cyan="#3a96dd", white="#cccccc", darkGray="#767676", lightRed="#e74856", lightGreen="#16c60c",
             lightYellow="#f9f1a5", lightBlue="#3b78ff", lightMagenta="#b4009e", lightCyan="#61d6d6",
             lightWhite="#f2f2f2")
# The dashboard's own colors, used where a theme has nothing close. The number is the hue to look for.
ROLES = {"green": ("#5fd3ae", 140), "red": ("#ff9b94", 0), "amber": ("#f2bd72", 42), "claude": ("#ff9d73", 20),
         "codex": ("#5fd6c2", 178)}
CHART = {"chart-read": ("#16a79d", 178), "chart-write": ("#f2a343", 42), "chart-output": ("#ad7dea", 300)}
ACCENT = "#aca4ff"
# Which segments supply an icon, and where the dashboard shows it.
ICONS = {"folder": (("path",), "#folder"), "time": (("time",), "time"),
         "people": (("session", "os", "shell"), "#stats .person"),
         "running": (("executiontime",), ".pill.running"), "error": (("status", "exit"), ".pill.error")}
ARROW = ".pill{border-radius:0;padding:4px 17px;clip-path:polygon(" \
        "0 0,calc(100% - 9px) 0,100% 50%,calc(100% - 9px) 100%,0 100%,9px 50%)}"
LIMIT = 1_000_000


def rgb(color):
    digits = color[1:]
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    return tuple(int(digits[at:at + 2], 16) / 255 for at in (0, 2, 4))


def text(channels):
    return "#" + "".join(f"{round(channel * 255):02x}" for channel in channels)


def hls(color):
    return colorsys.rgb_to_hls(*rgb(color))


def shade(hue, lightness, saturation):
    return text(colorsys.hls_to_rgb(hue, lightness, saturation))


def mix(color, other, share):
    return text(a + (b - a) * share for a, b in zip(rgb(color), rgb(other)))


def contrast(color, other):
    def luminance(value):
        parts = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in rgb(value)]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    low, high = sorted((luminance(color), luminance(other)))
    return (high + 0.05) / (low + 0.05)


def distance(color, other):
    return sum((a - b) ** 2 for a, b in zip(rgb(color), rgb(other))) ** 0.5


def available():
    """Return theme names and files: the user's own folder first, then those installed with Oh My Posh."""
    found = {}
    active = os.environ.get("POSH_THEME", "")
    files = [Path(active)] if active and "://" not in active else []
    folders = [Path.home() / ".modelogue/themes"]
    if os.environ.get("POSH_THEMES_PATH"):
        folders.append(Path(os.environ["POSH_THEMES_PATH"]))
    for folder in folders:
        try:
            files += sorted(folder.iterdir(), key=lambda path: path.name.lower())
        except OSError:
            continue
    kinds = {".json", ".toml"} if tomllib else {".json"}
    try:
        import yaml  # noqa: F401
        kinds |= {".yaml", ".yml"}
    except ImportError:
        pass  # Only a few themes use YAML, and Modelogue has no required dependencies.
    for path in files:
        if path.suffix.lower() in kinds and path.is_file():
            found.setdefault(path.stem.removesuffix(".omp"), path)
    return found


def read(path):
    if path.stat().st_size > LIMIT:
        raise ValueError("Theme file is too large")
    source = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".toml":
        theme = tomllib.loads(source)
    elif path.suffix.lower() == ".json":
        theme = json.loads(source)
    else:
        import yaml
        try:
            theme = yaml.safe_load(source)
        except yaml.YAMLError as error:
            raise ValueError(str(error)) from error
    if not isinstance(theme, dict):
        raise ValueError("Not an Oh My Posh theme")
    return theme


def colors(theme):
    """Return every color in the theme with how often it appears, and the accent."""
    palette = theme.get("palette") if isinstance(theme.get("palette"), dict) else {}

    def resolve(value):
        for _ in range(10):  # Palette entries can point at each other.
            if not isinstance(value, str):
                return None
            if not value.startswith("p:"):
                break
            value = palette.get(value[2:])
        if not isinstance(value, str):
            return None
        return value[:7].lower() if HEX.fullmatch(value) else NAMED.get(value)

    pool, accents = Counter(), []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "path":
                accents.extend(filter(None, (resolve(node.get("background")), resolve(node.get("foreground")))))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            whole = resolve(node)
            # Templates and styled text hold colors inside longer strings.
            pool.update([whole] if whole else [match[:7].lower() for match in HEX.findall(node)])

    walk(theme)
    if not pool:
        raise ValueError("The theme has no fixed colors")

    def vivid(color):
        _, lightness, saturation = hls(color)
        return saturation > 0.2 and 0.15 < lightness < 0.93

    accent = next(filter(vivid, accents), None) or next((c for c, _ in pool.most_common() if vivid(c)), None)
    return pool, accent


def segments(theme):
    blocks = theme.get("blocks")
    for block in blocks if isinstance(blocks, list) else []:
        items = block.get("segments") if isinstance(block, dict) else None
        yield from (item for item in items or [] if isinstance(item, dict)) if isinstance(items, list) else ()


def icon(value):
    """Return the first icon in a template, or None. Powerline separators and box drawing are not icons."""
    if not isinstance(value, str):
        return None
    for char in re.sub(r"\{\{.*?\}\}|</?[^<>]*>", "", value, flags=re.DOTALL):
        code = ord(char)
        private = 0xE000 <= code <= 0xF8FF or 0xF0000 <= code <= 0x10FFFD
        if (private or unicodedata.category(char) == "So") and not (
                0xE0B0 <= code <= 0xE0D7 or 0x2500 <= code <= 0x257F or 0x2800 <= code <= 0x28FF):
            return char
    return None


def symbols(theme):
    """Return the theme's icon for each place in the dashboard that has a matching segment."""
    found = {}
    for name, (kinds, _) in ICONS.items():
        for kind in kinds:
            for item in segments(theme):
                if item.get("type") != kind or name in found:
                    continue
                options = item.get("options") or item.get("properties")
                own = icon(options.get("folder_icon")) if kind == "path" and isinstance(options, dict) else None
                char = own or icon(item.get("template"))
                if char:
                    found[name] = char
    return found


def pointed(theme):
    """Tell whether the path segment ends in a Powerline arrow."""
    path = next((item for item in segments(theme) if item.get("type") == "path"), {})
    return any("\ue0b0" in str(path.get(key) or "") for key in ("powerline_symbol", "trailing_diamond"))


def nearest(pool, hue, default, taken=()):
    """Return the theme's color closest to a hue, or the default if none has that hue."""
    best = None
    for color in pool:
        own, lightness, saturation = hls(color)
        gap = abs((own * 360 - hue + 180) % 360 - 180)
        if saturation > 0.25 and 0.2 < lightness < 0.93 and gap <= 28 and all(distance(color, t) > 0.2 for t in taken):
            best = min(best or (gap, color), (gap, color))
    return best[1] if best else default


def variables(theme, dark):
    """Return the dashboard's CSS variables for a theme."""
    pool, accent = colors(theme)
    grounds = [c for c, _ in pool.most_common() if 0.03 < hls(c)[1] < 0.3]
    hue, _, saturation = hls(grounds[0] if grounds else accent or ACCENT)
    tint = min(saturation, 0.32) if grounds or accent else 0
    steps = (dict(page=.085, panel=.13, inset=.1, hover=.17, chip=.2, track=.23, line=.24) if dark else
             dict(page=.965, panel=1, inset=.95, hover=.97, chip=.93, track=.92, line=.89))
    found = {name: shade(hue, lightness, tint) for name, lightness in steps.items()}
    panel = found["panel"]

    def fit(color, share, *behind):
        """Return a readable version of a color and its own soft background."""
        own, lightness, strength = hls(color)
        while True:
            soft = mix(panel, color, share)
            if all(contrast(color, other) >= 4.5 for other in (panel, found["page"], soft, *behind)):
                return color, soft
            lightness += 0.01 if dark else -0.01
            if not 0 <= lightness <= 1:
                return ("#ffffff" if dark else "#000000"), soft
            color = shade(own, lightness, strength)

    blue, selected = fit(accent or ACCENT, 0.16, found["hover"], found["chip"])
    found.update(blue=blue, selected=selected, soft=mix(panel, blue, 0.16), focus=blue)
    found["selected-line"] = mix(panel, blue, 0.4)
    for role, (default, wanted) in ROLES.items():
        found[role], found[role + "-bg"] = fit(nearest(pool, wanted, default), 0.14)
    found["glow"] = found["green-bg"]
    found["text"] = shade(hue, 0.93 if dark else 0.13, min(tint, 0.2))
    found["prose"] = shade(hue, 0.85 if dark else 0.25, min(tint, 0.2))
    found["muted"], _ = fit(shade(hue, 0.67 if dark else 0.42, min(tint, 0.15)), 0,
                            found["chip"], found["hover"], selected)
    used = [accent or ACCENT]
    found["chart-input"] = used[0]
    for role, (default, wanted) in CHART.items():
        found[role] = nearest(pool, wanted, default, used)
        used.append(found[role])
    return found


def stylesheet(theme):
    """Return rules for both modes, so switching between them needs no request.

    The page sets data-symbols only when it can draw Nerd Font icons."""
    rules = [":root[data-theme=" + mode + "]{" + ";".join(
        f"--{name}:{value}" for name, value in variables(theme, mode == "dark").items()) + "}"
        for mode in ("dark", "light")]
    for name, char in symbols(theme).items():
        # The space ends the escape. The empty text after the slash keeps icons away from screen readers.
        content = f'"\\{ord(char):x} "'
        rules.append(f":root[data-symbols] {ICONS[name][1]}::before{{content:{content};content:{content} / \"\";"
                     "font-family:var(--symbols);width:auto;height:auto;background:none;margin-right:.45em}")
    if "folder" in symbols(theme):
        rules.append(":root[data-symbols] #folder{display:inline}")
    if pointed(theme):
        rules.append(":root[data-theme] " + ARROW)
    return "\n".join(rules) + "\n"
