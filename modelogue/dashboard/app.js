// SPDX-License-Identifier: MPL-2.0
"use strict";
const $ = id => document.getElementById(id);
const fmt = n => n.toLocaleString("en-US");
const agent = name => name.split(" | ")[0];
const session = name => name.split(" | ")[1] || "Shared";
const participants = t => t.members || [t.sender, t.recipient];
const title = t => participants(t).map(agent).join(t.members ? " · " : " ↔ ");
const labels = {agreed:"Agreed", running:"Running", budget:"Message limit", turn_limit:"Turn limit",
  agent_budget:"Agent limit", usage_limit:"Usage limit", interrupted:"Interrupted", error:"Error", manual:"Messages"};
let all = [], current, page = [], filter = "all", version = "", busy = false, request = 0;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}
function row(...nodes) {
  const r = el("div","row");
  r.append(...nodes);
  return r;
}
function badge(t) {
  const status = t.report?.stop || "manual";
  return el("span","pill "+status,labels[status] || status);
}
function list() {
  const query = $("search").value.toLowerCase().trim();
  const visible = all.filter(t => (filter === "all" || filter === "runs" && t.report ||
    filter === "active" && t.report?.stop === "running") &&
    (participants(t).join(" ")+" #"+t.id).toLowerCase().includes(query));
  $("total").textContent = visible.length;
  $("list").replaceChildren();
  if (!visible.length) $("list").append(el("p","empty","No matching conversations"));
  for (const t of visible) {
    const b = el("button","thread");
    b.setAttribute("aria-current", t.id === current?.id);
    b.title = participants(t).join(" / ");
    const line = row(el("strong","",title(t)));
    const detail = row(el("span","","#"+t.id+" · "+t.count+" msg"));
    detail.classList.add("meta");
    if (t.report) detail.append(badge(t));
    b.append(line,el("small","",participants(t).map(session).join(" / ")),detail);
    b.onclick = () => selectThread(t);
    $("list").append(b);
  }
}
function metric(label,n,max) {
  const wrap = el("div","metric");
  const r = row(el("span","",label),el("strong","",fmt(n)+(max ? " / "+fmt(max) : "")));
  r.classList.add("spread");
  const track = el("div","track"), fill = el("div");
  fill.style.width = Math.min(100,n/max*100)+"%";
  track.append(fill);
  wrap.append(r,track);
  return wrap;
}
function stats(report) {
  const usage = el("div","card"), limits = el("div","card");
  usage.append(el("h2","","Token usage"));
  $("stats").replaceChildren(usage);
  if (!report) {
    usage.append(el("p","note","No usage report for this thread. New autonomous conversations record usage per turn."));
    const info = el("div","card");
    info.append(el("h2","","Participants"),...participants(current).map(name => el("p","note",name)));
    $("stats").append(info);
    return;
  }
  const total = report.usage_tokens;
  const ring = el("div","ring"), center = el("div");
  center.append(el("strong","",fmt(total)),el("small","","Provider tokens"));
  ring.append(center);
  usage.append(ring);
  const segments = [];
  let angle = 0;
  for (const [key,label,color] of [["input","Fresh input","#5145df"],["cache_read","Cache read","#16a79d"],
      ["cache_write","Cache write","#f2a343"],["output","Output","#ad7dea"]]) {
    const n = report.turns.reduce((sum,t) => sum+(t.usage?.[key] || 0),0);
    const end = angle + 360*n/(total || 1);
    segments.push(color+" "+angle+"deg "+end+"deg");
    angle = end;
    const dot = el("i");
    dot.style.background = color;
    const item = row(dot, el("span","",label), el("strong","",fmt(n)));
    item.classList.add("legend");
    usage.append(item);
  }
  ring.style.background = total ? "conic-gradient("+segments.join(",")+")" : "#edeef5";
  usage.append(el("p","note",report.usage_complete ?
    "Cache reads reuse earlier input. Provider rates vary." : "Partial usage. A turn did not report its token count."));
  limits.append(el("h2","","Run limits"),metric("Turns",report.turns.length,report.turn_limit),
    metric("Message tokens",report.tokens,report.budget));
  if (report.usage_limit) limits.append(metric("Provider tokens",total,report.usage_limit));
  if (report.agent_budget) {
    for (const [name,n] of Object.entries(report.speaker_tokens)) limits.append(metric(name,n,report.agent_budget));
  }
  limits.append(el("p","note",fmt(report.budget-report.tokens)+" message tokens remaining"));
  $("stats").append(limits);
}
function draw() {
  const t = current;
  $("heading").replaceChildren(row(el("span","eyebrow","Conversation #"+t.id),badge(t)),
    el("h1","",title(t)),el("p","sub",participants(t).join("  /  ")));
  $("messages").replaceChildren();
  for (const msg of page) {
    const article = el("article"), body = el("div");
    const who = agent(msg.sender), type = who.toLowerCase();
    const stamp = new Date(msg.sent_utc.replace(" ","T")+"Z");
    const time = el("time","",stamp.toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"}));
    time.title = stamp.toLocaleString();
    const turn = t.report?.turns.find(x=>x.message_id===msg.id);
    const meta = ["#"+msg.id];
    if (msg.reply_to) meta.push("Reply to #"+msg.reply_to);
    if (turn?.usage_tokens != null) meta.push(fmt(turn.usage_tokens)+" tokens");
    if (turn?.requested) {
      meta.push("Requested "+(turn.requested.model || "client default"),
        "Effort "+(turn.requested.effort || "client default"),
        turn.reported_models?.length ? "Reported "+turn.reported_models.join(", ") : "Model unreported");
    }
    if (!t.members && !msg.handled_by) meta.push("Pending");
    body.append(row(el("b","",who),el("small","",session(msg.sender)),time),
      el("p","",msg.body),el("div","meta",meta.join("  ·  ")));
    article.append(el("div","avatar "+(type==="codex" || type==="claude" ? type : ""),who.slice(0,2).toUpperCase()),body);
    $("messages").append(article);
  }
  $("older").hidden = page.length >= t.count;
  $("shown").textContent = page.length+" of "+t.count+" messages";
  stats(t.report);
}
async function get(route) {
  const place = $("place").value;
  const response = await fetch(route+(place ? (route.includes("?") ? "&" : "?")+"place="+encodeURIComponent(place) : ""));
  if (!response.ok) throw Error("Board unavailable");
  if (response.status !== 204) return response.json();
}
function online(ok) {
  $("connection").textContent = ok ? "Live" : "Disconnected";
  $("connection").className = ok ? "live" : "";
}
async function selectThread(t, older=false) {
  const id = ++request;
  try {
    const next = await get("messages?root="+t.id+(older ? "&before="+page[0].id : ""));
    if (id !== request) return;
    const scroll = $("scroll"), offset = scroll.scrollHeight - scroll.scrollTop;
    current = t;
    page = older ? next.concat(page) : next;
    list();
    draw();
    scroll.scrollTop = older ? scroll.scrollHeight-offset : 0;
    online(true);
  } catch { online(false); version = ""; }
}
async function refresh(force=false) {
  if (busy) return;
  busy = true;
  const place = $("place").value;
  try {
    const data = await get("threads?since="+(force ? "" : encodeURIComponent(version)));
    if (place !== $("place").value) return;
    online(true);
    if (!data) return;
    all = data.threads;
    version = data.version;
    const t = all.find(t => t.id === current?.id) || all.find(t => t.report?.stop === "running") || all[0];
    if (!t) {
      list();
      $("messages").replaceChildren(el("p","empty","Send a message to start a conversation."));
    } else if (current?.id !== t.id || current.last_id !== t.last_id || force) {
      await selectThread(t);
    } else {
      current = t;
      list();
      draw();
    }
  } catch { online(false); }
  finally {
    busy = false;
    if (place !== $("place").value) refresh(true);
  }
}
$("inboxes").onclick = async () => {
  const boxes = $("boxes");
  boxes.textContent = "Loading…";
  $("directory").showModal();
  try {
    const items = await get("inboxes");
    boxes.textContent = items.length ? "" : "No inboxes yet. Send a message first.";
    for (const box of items) {
      const line = row(el("strong","",box.address),el("span","version",box.state));
      line.classList.add("spread");
      boxes.append(line,el("small","",fmt(box.pending)+" pending · "+fmt(box.body_bytes)+
        " body bytes · "+(box.last_message_utc ? box.last_message_utc+" UTC" : "No messages")));
    }
  } catch { boxes.textContent = "Inboxes unavailable. Check the dashboard server version."; }
};
async function places() {
  try {
    const items = await get("places"), select = $("place"), chosen = select.value;
    select.replaceChildren(...items.map(item => {
      const shared = items.filter(other => other.name === item.name).length > 1;
      const option = el("option","",(shared ? item.detail : item.name)+(item.scope === "global" ? "" : " · "+item.scope));
      option.value = item.id;
      option.title = item.detail;
      option.selected = chosen ? item.id === chosen : item.open;
      return option;
    }));
    select.hidden = items.length < 2;
  } catch { online(false); }
}
$("place").onchange = () => {
  request++;
  // Clear at once, so a slow or failed request never shows one inbox under another's name.
  current = undefined;
  all = [];
  page = [];
  version = "";
  list();
  for (const id of ["heading","stats","messages","shown"]) $(id).replaceChildren();
  $("older").hidden = true;
  refresh(true);
};
$("search").oninput = list;
$("filters").onclick = e => {
  if (!e.target.dataset.filter) return;
  filter = e.target.dataset.filter;
  for (const b of $("filters").children) b.setAttribute("aria-pressed",b===e.target);
  list();
};
$("older").onclick = () => selectThread(current,true);
$("refresh").onclick = () => places().then(() => refresh(true));
places().then(() => refresh());
setInterval(() => { if (!document.hidden) refresh(); },3000);
