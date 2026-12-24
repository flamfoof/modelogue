# SPDX-License-Identifier: MPL-2.0
"""Check how the dashboard shows message text. Runs its formatter in Node.js with a small stand-in for the page."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "modelogue/dashboard/format.js"
PAGE = r"""
const escape = text => text.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
class Text { constructor(text) { this.text = text; } toString() { return escape(this.text); } }
class Element {
  constructor(tag) { Object.assign(this,{tag, children:[], style:{}, dataset:{}, classList:{add() {}}}); }
  append(...nodes) { this.children.push(...nodes.map(n => typeof n === "string" ? new Text(n) : n)); }
  toString() {
    return `<${this.tag}${this.href ? ` href="${this.href}"` : ""}>${this.children.join("")}</${this.tag}>`;
  }
}
globalThis.document = {createTextNode: text => new Text(text)};
globalThis.el = (tag, cls, text) => { const e = new Element(tag); if (text != null) e.append(String(text)); return e; };
globalThis.row = (...nodes) => { const e = new Element("div"); e.append(...nodes); return e; };
const fs = require("fs"), input = JSON.parse(fs.readFileSync(0,"utf8"));
const format = new Function(fs.readFileSync(process.argv[1],"utf8")+"; return format;")();
process.stdout.write(JSON.stringify(input.map(text => {
  const start = performance.now(), html = String(format(text));
  return [html, performance.now()-start];
})));
"""


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class FormatTest(unittest.TestCase):
    def run_format(self, *texts):
        result = subprocess.run([shutil.which("node"), "-e", PAGE, str(SCRIPT)], input=json.dumps(texts),
                                capture_output=True, encoding="utf-8", timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def check(self, text, expected):
        self.assertEqual(self.run_format(text)[0][0], f"<div>{expected}</div>")

    def test_html_stays_text(self):
        self.check("<img src=x onerror=alert(1)>", "<p>&lt;img src=x onerror=alert(1)&gt;</p>")

    def test_only_plain_web_links(self):
        self.check("[ok](https://a.example/x) [bad](javascript:alert(1)) https://u:p@c.example",
                   '<p><span><a href="https://a.example/x">ok</a> (a.example)</span> [bad](javascript:alert(1)) '
                   "https://u:p@c.example</p>")

    def test_blocks(self):
        self.check("# T\n- one\n  more\n  - two\n3. three\n\n> q\ntext\nline",
                   "<p>T</p><ul><li>one\nmore</li><li>two</li><li>three</li></ul>"
                   "<blockquote>q</blockquote><p>text\nline</p>")

    def test_code_keeps_its_text(self):
        self.check("  ```js  \n<i>\n\n# no\n```\nafter",
                   "<div><div><small>js</small><button>Copy</button></div><pre><code>&lt;i&gt;\n\n# no</code></pre></div>"
                   "<p>after</p>")

    def test_table_directly_below_text(self):
        table = ("<div><table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td><code>2</code></td></tr></table></div>")
        self.check("|a|b|\n| :-- | --: |  \n|1|`2`|\nend", table + "<p>end</p>")
        self.check("Results:\n|a|b|\n|--|--|\n|1|`2`|", "<p>Results:</p>" + table)

    def test_no_message_can_freeze_the_page(self):
        gap = " " * 99_000
        hostile = [f"```{gap}!", f"|\n{gap}x", f"|\n-{gap}x", f"|\n|{gap}x", f"{gap}x", f"- {gap}x\u2028y", f"# {gap}x\u2028y",
                   "`" * 90_000, "[" * 90_000, "*" * 90_000, "> " * 40_000, "|" * 90_000, "-|" * 40_000 + "\n" + "-|" * 9_000,
                   "https://" * 10_000, ("https://" + "." * 1_990 + "a ") * 45, "- \n" * 30_000, "|\n" * 45_000,
                   "[a](https://" * 8_000, "**a" * 30_000, "`" * 45_000 + " " * 45_000 + "!"]
        for text, (_, took) in zip(hostile, self.run_format(*hostile)):
            self.assertLess(took, 1_000, f"{text[:12]!r}... of {len(text)} characters")


if __name__ == "__main__":
    unittest.main()
