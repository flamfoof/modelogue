# SPDX-License-Identifier: MPL-2.0
"""Check how Oh My Posh themes become dashboard colors."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent / "modelogue/scripts"))
import posh


def theme(*segments, **extra):
    return {"blocks": [{"type": "prompt", "segments": list(segments)}], **extra}


SAMPLE = theme({"type": "session", "background": "#6272a4", "foreground": "#f8f8f2"},
               {"type": "path", "background": "p:purple", "foreground": "#282a36"},
               {"type": "git", "background": "lightGreen", "foreground_templates": ["{{ if .Behind }}#ff5555{{ end }}"]},
               palette={"purple": "p:main", "main": "#bd93f9"})
READABLE = {"text": ("page", "panel", "selected", "chip"), "prose": ("panel",),
            "muted": ("page", "panel", "inset", "hover", "chip", "selected"),
            "blue": ("panel", "page", "selected", "soft", "hover", "chip"),
            **{role: ("panel", role + "-bg") for role in posh.ROLES}}


class PoshTest(unittest.TestCase):
    def readable(self, colors, name=""):
        for front, behind in READABLE.items():
            for back in behind:
                self.assertGreaterEqual(posh.contrast(colors[front], colors[back]), 4.45, f"{name} {front} on {back}")

    def test_colors_are_mapped_by_meaning(self):
        dark = posh.variables(SAMPLE, True)
        self.assertEqual(dark["blue"], "#bd93f9")  # The path segment, through two palette names.
        self.assertEqual(dark["chart-input"], "#bd93f9")
        for role, wanted in (("red", 0), ("green", 1 / 3)):  # From a template and from a color name.
            hue = posh.hls(dark[role])[0]
            self.assertLess(min(abs(hue - wanted), 1 - abs(hue - wanted)), 0.09, role)
        page = posh.hls(dark["page"])
        self.assertAlmostEqual(page[0], posh.hls("#282a36")[0], delta=0.05)
        self.assertLess(page[1], 0.15)
        self.assertGreater(posh.hls(posh.variables(SAMPLE, False)["page"])[1], 0.9)

    def test_text_stays_readable(self):
        samples = [SAMPLE, theme({"type": "path", "foreground": "#000000"}), theme({"type": "path", "foreground": "#ffffff"}),
                   theme({"type": "path", "foreground": "#ffff00", "background": "#0000ff"}),
                   theme({"type": "path", "foreground": "#777"})]
        for number, sample in enumerate(samples):
            for dark in (True, False):
                self.readable(posh.variables(sample, dark), f"{number} {dark}")

    def test_only_colors_reach_the_stylesheet(self):
        css = posh.stylesheet(theme({"type": "path", "foreground": "#aabbcc", "background": "red;}body{display:none"}))
        self.assertRegex(css, r"\A(:root\[data-theme=(dark|light)\]\{(--[a-z-]+:#[0-9a-f]{6};?)+\}\n){2}\Z")

    def test_symbols_are_mapped_by_segment(self):
        sample = theme({"type": "path", "foreground": "#aabbcc", "style": "powerline", "powerline_symbol": "\ue0b0",
                        "template": "\ue0b1 {{ .Path }}", "options": {"folder_icon": "\ue5fe "}},
                       {"type": "time", "template": "<#ffffff>\uf017</> {{ if .X }}\uf073{{ end }}"},
                       {"type": "status", "template": "\U000f0159 {{ .Code }}"},
                       {"type": "session", "template": "{{ .UserName }} \u2500"})
        # Separators, box drawing and anything inside a template are not icons.
        self.assertEqual(posh.symbols(sample), {"folder": "\ue5fe", "time": "\uf017", "error": "\U000f0159"})
        css = posh.stylesheet(sample)
        self.assertIn(r'time::before{content:"\f017 "', css)
        self.assertIn(r'content:"\f0159 "', css)
        self.assertIn("clip-path", css)
        self.assertNotIn("clip-path", posh.stylesheet(SAMPLE))
        self.assertTrue(css.isascii())
        self.assertTrue(all(line.startswith(":root[data-") for line in css.splitlines()))

    def test_unusable_themes_are_refused(self):
        loop = theme({"type": "path", "foreground": "p:a"}, palette={"a": "p:b", "b": "p:a"})
        for sample in ({}, loop, theme({"type": "path", "foreground": "transparent"})):
            with self.assertRaises(ValueError):
                posh.stylesheet(sample)

    def test_themes_are_found(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            own, installed = root / ".modelogue/themes", root / "installed"
            own.mkdir(parents=True)
            installed.mkdir()
            (own / "mine.omp.toml").write_text('[palette]\nmain = "#112233"\n', encoding="utf-8")
            (own / "shared.omp.json").write_text(json.dumps(SAMPLE), encoding="utf-8")
            (installed / "shared.omp.json").write_text("{}", encoding="utf-8")
            (installed / "readme.txt").write_text("", encoding="utf-8")
            (installed / "list.json").write_text("[]", encoding="utf-8")
            with (mock.patch.object(Path, "home", return_value=root),
                  mock.patch.dict(os.environ, POSH_THEMES_PATH=str(installed), POSH_THEME="https://example.com/x.json")):
                found = posh.available()
            self.assertEqual(set(found), {"mine", "shared", "list"} if posh.tomllib else {"shared", "list"})
            self.assertEqual(found["shared"].parent, own)
            if posh.tomllib:
                self.assertEqual(posh.read(found["mine"]), {"palette": {"main": "#112233"}})
            with self.assertRaises(ValueError):
                posh.read(found["list"])

    def test_installed_themes(self):
        """Check every theme on this computer. Elsewhere this does nothing."""
        for name, path in posh.available().items():
            try:
                sample = posh.read(path)
                both = [posh.variables(sample, dark) for dark in (True, False)]
            except ValueError as error:
                print(f"{name}: {error}", file=sys.stderr)
                continue
            for colors in both:
                self.readable(colors, name)


if __name__ == "__main__":
    unittest.main()
