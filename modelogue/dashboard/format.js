// SPDX-License-Identifier: MPL-2.0
// Show the common parts of Markdown. Messages are untrusted, so everything is added as text or as one of
// the few elements below. No HTML from a message is ever parsed.
"use strict";
const FORMAT_LIMIT = 100000;

function safeLink(address) {
  try {
    const url = new URL(address);
    return ["http:","https:"].includes(url.protocol) && !url.username && !url.password ? url : null;
  } catch { return null; }
}
function link(label, address) {
  const url = safeLink(address);
  if (!url) return document.createTextNode(label === address ? label : "["+label+"]("+address+")");
  const a = el("a","",label);
  a.href = url.href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.title = url.href;
  if (label === address) return a;
  // Always show where a named link leads.
  const both = el("span");
  both.append(a," ("+url.host+")");
  return both;
}
function inline(node, text) {
  const pattern = /(`{1,3})([^`]+)\1|\*\*([^*\n]+)\*\*|\[([^\[\]\n]{1,300})\]\((https?:\/\/[^\s()]{1,2000})\)|https?:\/\/[^\s<>"'`]{1,2000}/g;
  let from = 0, hit;
  while ((hit = pattern.exec(text))) {
    node.append(text.slice(from,hit.index));
    from = pattern.lastIndex;
    if (hit[1]) node.append(el("code","",hit[2]));
    else if (hit[3]) node.append(el("strong","",hit[3]));
    else if (hit[4]) node.append(link(hit[4],hit[5]));
    else {
      // Punctuation after an address usually belongs to the sentence.
      const address = hit[0].replace(/[.,;:!?)\]*]+$/,"");
      from = hit.index+address.length;
      pattern.lastIndex = from;
      node.append(link(address,address));
    }
  }
  node.append(text.slice(from));
  return node;
}
function copyButton(text, label="Copy", cls="copy") {
  const b = el("button",cls,label);
  b.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      b.textContent = "Copied";
    } catch { b.textContent = "Not copied"; }
    setTimeout(() => { b.textContent = label; },1500);
  };
  return b;
}
const cells = line => line.trim().replace(/^\||\|$/g,"").split("|").map(cell => cell.trim());

function format(text) {
  const box = el("div","text");
  if (text.length > FORMAT_LIMIT) {
    box.append(el("p","",text));
    return box;
  }
  const lines = text.replace(/\r\n?/g,"\n").split("\n");
  // Two neighboring parts of a pattern that both match spaces take minutes on a long run of them.
  // So lines are trimmed first where spaces do not matter, and the s flag lets the last part match anything.
  const item = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/s;
  const fence = line => /^(`{3,}|~{3,})\s*([\w+#.-]*)$/.exec(line.trim());
  const table = at => lines[at].includes("|") && /^\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?$/.test((lines[at+1] || "").trim());
  const special = line => !line.trim() || item.test(line) || fence(line) || /^#{1,6}\s/.test(line) || /^\s*>/.test(line);
  let at = 0;
  while (at < lines.length) {
    const line = lines[at];
    let match;
    if (!line.trim()) at++;
    else if ((match = fence(line))) {
      const code = [];
      for (at++; at < lines.length && !(lines[at].trim().startsWith(match[1]) && !lines[at].trim().replace(/^[`~]+/,"")); at++) code.push(lines[at]);
      at++;
      const block = el("div","block"), pre = el("pre");
      pre.append(el("code","",code.join("\n")));
      const bar = row(el("small","",match[2] || "Code"),copyButton(code.join("\n")));
      bar.classList.add("spread");
      block.append(bar,pre);
      box.append(block);
    } else if ((match = /^(#{1,6})\s+(.*)$/s.exec(line))) {
      box.append(inline(el("p","title"),match[2]));
      at++;
    } else if (item.test(line)) {
      const list = el("ul");
      while (at < lines.length && (match = item.exec(lines[at]))) {
        const entry = el("li"), words = [match[3]];
        const depth = Math.min(4,Math.floor(match[1].replace(/\t/g,"  ").length/2));
        // An indented line without its own mark continues the entry.
        for (at++; at < lines.length && /^\s{2,}\S/.test(lines[at]) && !special(lines[at]); at++) words.push(lines[at].trim());
        entry.dataset.mark = /\d/.test(match[2]) ? match[2] : "•";
        entry.style.marginLeft = depth*18+"px";
        list.append(inline(entry,words.join("\n")));
      }
      box.append(list);
    } else if (/^\s*>/.test(line)) {
      const quote = [];
      for (; at < lines.length && /^\s*>/.test(lines[at]); at++) quote.push(lines[at].replace(/^\s*>\s?/,""));
      box.append(inline(el("blockquote"),quote.join("\n")));
    } else if (table(at)) {
      const grid = el("table"), wrap = el("div","wide");
      const add = (values, tag) => {
        const tr = el("tr");
        for (const value of values) tr.append(inline(el(tag),value));
        grid.append(tr);
      };
      add(cells(line),"th");
      for (at += 2; at < lines.length && lines[at].includes("|"); at++) add(cells(lines[at]),"td");
      wrap.append(grid);
      box.append(wrap);
    } else {
      const words = [line];
      for (at++; at < lines.length && !special(lines[at]) && !table(at); at++) words.push(lines[at]);
      box.append(inline(el("p"),words.join("\n")));
    }
  }
  return box;
}
