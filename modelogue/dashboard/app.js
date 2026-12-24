// SPDX-License-Identifier: MPL-2.0
"use strict";
const $ = id => document.getElementById(id);
const fmt = n => n.toLocaleString("en-US");
const agent = name => name.split(" | ")[0];
const session = name => name.split(" | ")[1] || "Shared";
const participants = t => t.members || [t.sender, t.recipient];
// Client names say nothing when all are the same, so the sessions name the conversation then.
const alike = t => new Set(participants(t).map(agent)).size === 1 && new Set(participants(t).map(session)).size > 1;
const names = t => alike(t) ? [session,agent] : [agent,session];
const title = t => participants(t).map(names(t)[0]).join(t.members ? " · " : " ↔ ");
const labels = {agreed:"Agreed", running:"Running", budget:"Message limit", turn_limit:"Turn limit",
  agent_budget:"Agent limit", usage_limit:"Usage limit", interrupted:"Interrupted", error:"Error", manual:"Messages"};
let all = [], spots = [], current, opened, page = [], filter = "all", version = "", shownPlaces = "", busy = false, request = 0, found = {}, searches = 0, fresh = 0, lost = "";
const sources = new Set();

const ENVELOPES = {unread:"M3 6h18v13H3zM3 7l9 7 9-7", read:"M3 10l9-6 9 6v10H3zM3 10l9 6 9-6"};

function when(utc) {
  const date = new Date(utc.replace(" ","T")+"Z"), now = new Date();
  const days = Math.round((new Date(now).setHours(0,0,0,0)-new Date(date).setHours(0,0,0,0))/864e5);
  const time = date.toLocaleTimeString([], {hour:"numeric", minute:"2-digit"});
  if (days === 0 || days === 1) return (days ? "Yesterday" : "Today")+", "+time;
  return date.toLocaleDateString([], {month:"short", day:"numeric",
    ...(date.getFullYear() !== now.getFullYear() && {year:"numeric"})})+", "+time;
}
function ago(utc) {
  const minutes = Math.max(0,Math.round((Date.now()-new Date(utc.replace(" ","T")+"Z"))/6e4));
  const [n,unit] = minutes < 60 ? [minutes,"minute"] : minutes < 2880 ? [Math.round(minutes/60),"hour"] : [Math.round(minutes/1440),"day"];
  return "Waiting "+n+" "+unit+(n === 1 ? "" : "s");
}
function stamp(utc) {
  const time = el("time","",when(utc));
  time.dateTime = utc.replace(" ","T")+"Z";
  time.title = new Date(time.dateTime).toLocaleString();
  return time;
}
function envelope(unread) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  const path = document.createElementNS(svg.namespaceURI,"path");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("class","envelope");
  svg.setAttribute("role","img");
  svg.setAttribute("aria-label",unread ? "Unread" : "Read");
  path.setAttribute("d",ENVELOPES[unread ? "unread" : "read"]);
  svg.append(path);
  return svg;
}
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
const query = () => $("search").value.toLowerCase().trim();
// Only text is changed, so nothing in a message can become part of the page.
function highlight(node) {
  const wanted = query();
  if (wanted.length < 2) return node;
  const pattern = RegExp(wanted.replace(/[\\^$.*+?()[\]{}|/]/g,"\\$&"),"iu");
  const walker = document.createTreeWalker(node,NodeFilter.SHOW_TEXT), texts = [];
  while (walker.nextNode()) texts.push(walker.currentNode);
  for (let text of texts) {
    let hit;
    while ((hit = pattern.exec(text.data))) {
      const match = text.splitText(hit.index);
      text = match.splitText(hit[0].length);
      const mark = el("mark");
      match.replaceWith(mark);
      mark.append(match);
    }
  }
  return node;
}
// Leave out the marks of code and emphasis in the one-line preview.
const plain = text => text.replace(/```\w*|[`*]{1,3}/g,"");
// Muted conversations stay in the list but never ask for attention.
const isNew = t => t.unread && !t.muted;
function day(utc) {
  const full = when(utc);
  return full.slice(0,full.lastIndexOf(","));
}
// Return [group name, conversation] pairs. Groups follow the order of their first conversation.
function grouped(items) {
  const mode = filter === "waiting" ? "none" : $("group").value, groups = new Map();
  for (const t of items) {
    const name = filter === "waiting" ? (t.waiting.reply ? "Reply not acknowledged" : "No answer yet") : mode === "none" ? "" : t.pinned ? "Pinned" : mode === "day" ? day(t.updated_utc) :
      participants(t).map(session).sort().filter((name,at,names) => name !== names[at-1]).join(" / ");
    if (!groups.has(name)) groups.set(name,[]);
    groups.get(name).push([name,t]);
  }
  return [...groups.values()].flat();
}
function list() {
  const visible = all.filter(t => (filter === "all" || filter === "unread" && (isNew(t) || t.id === opened) || filter === "waiting" && t.waiting && !t.muted || filter === "runs" && t.report ||
    filter === "active" && t.report?.stop === "running") &&
    (found[t.id] || (participants(t).join(" ")+" #"+t.id).toLowerCase().includes(query())));
  if (filter === "waiting") visible.sort((a,b) => a.waiting.reply-b.waiting.reply || a.waiting.since.localeCompare(b.waiting.since) || a.id-b.id);
  else visible.sort((a,b) => b.pinned-a.pinned);
  $("total").textContent = visible.length;
  $("readAll").hidden = !all.some(isNew);
  const focused = $("list").contains(document.activeElement) && document.activeElement.dataset.id;
  $("list").replaceChildren();
  if (!visible.length) $("list").append(el("p","empty","No matching conversations"));
  let heading;
  for (const [name,t] of grouped(visible)) {
    if (name !== heading) $("list").append(el("h3","group",name));
    heading = name;
    const b = el("button","thread"+(isNew(t) ? " unread" : "")+(t.muted ? " muted" : ""));
    b.setAttribute("aria-current", t.id === current?.id);
    b.dataset.id = t.id;
    b.title = participants(t).join(" / ");
    const line = row(envelope(isNew(t)),el("strong","",title(t)));
    if (t.pinned || t.muted) line.append(el("span","mark",[t.pinned && "Pinned",t.muted && "Muted"].filter(Boolean).join(" · ")));
    const detail = row(stamp(t.updated_utc),el("span","","#"+t.id+" · "+t.count+" msg"));
    detail.classList.add("meta");
    if (t.report) line.append(badge(t));
    if (filter === "waiting") {
      detail.replaceChildren(el("span","",ago(t.waiting.since)+" for "+t.waiting.on.map(name => session(name)+" ("+agent(name)+")").join(", ")));
      detail.title = t.waiting.on.join(", ");
    }
    b.append(line,el("small","",alike(t) ? agent(participants(t)[0]) : participants(t).map(session).join(" / ")),detail);
    const match = found[t.id];
    if (match) detail.before(highlight(el("small","match",match.text)));
    else {
      const preview = el("small","preview");
      preview.append(el("b","",names(t)[0](t.last_sender)+": "),plain(t.preview));
      detail.before(preview);
    }
    b.onclick = () => {
      if (opened !== t.id) fresh = t.unread ? t.seen : 0;
      opened = t.id;
      // Starting at the last message already read gives the new ones their context.
      if (match) selectThread(t,{from:match.id});
      else if (t.unread) selectThread(t,{from:Math.max(t.seen,t.id),to:"fresh"});
      else selectThread(t);
    };
    $("list").append(b);
    if (focused === b.dataset.id) b.focus({preventScroll:true});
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
function ring(card, sums, total = Object.values(sums).reduce((sum,n) => sum+n,0)) {
  const shape = el("div","ring"), center = el("div");
  center.append(el("strong","",fmt(total)),el("small","","Provider tokens"));
  shape.append(center);
  card.append(shape);
  const segments = [];
  let angle = 0;
  for (const [key,label,color] of [["input","Fresh input","var(--chart-input)"],["cache_read","Cache read","var(--chart-read)"],
      ["cache_write","Cache write","var(--chart-write)"],["output","Output","var(--chart-output)"]]) {
    const end = angle + 360*sums[key]/(total || 1);
    segments.push(color+" "+angle+"deg "+end+"deg");
    angle = end;
    const dot = el("i");
    dot.style.background = color;
    const item = row(dot, el("span","",label), el("strong","",fmt(sums[key])));
    item.classList.add("legend");
    card.append(item);
  }
  shape.style.background = total ? "conic-gradient("+segments.join(",")+")" : "var(--track)";
}
function stats(report, used) {
  const usage = el("div","card"), limits = el("div","card");
  usage.append(el("h2","","Token usage"));
  $("stats").replaceChildren(usage);
  if (!report) {
    if (used) {
      const {answers,...sums} = used;
      ring(usage,sums);
      usage.append(el("p","note","For "+answers+(answers === 1 ? " automatic answer" : " automatic answers")+
        " in a kept chat. Other work on this conversation is not counted."));
    } else usage.append(el("p","note","Not known for this conversation. Discussions and wake --keep record it."));
    const info = el("div","card");
    info.append(el("h2","","Participants"),...participants(current).map(name => el("p","note person",name)));
    $("stats").append(info);
    return;
  }
  const total = report.usage_tokens;
  const sums = {};
  for (const key of ["input","cache_read","cache_write","output"]) {
    sums[key] = report.turns.reduce((sum,t) => sum+(t.usage?.[key] || 0),0);
  }
  ring(usage,sums,total);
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
async function flag(id, kind, on) {
  try {
    await get("flag",{id,kind,on});
    await refresh();
    places();
  } catch { online(false); }
}
function toggle(t, kind, names) {
  const b = el("button","action",names[+t[kind]]);
  b.onclick = () => flag(t.id,kind,!t[kind]);
  return b;
}
async function save(t) {
  try {
    const link = el("a");
    link.href = URL.createObjectURL(new Blob([await get("export?root="+t.id)],{type:"text/markdown"}));
    link.download = "modelogue-"+t.id+".md";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),1000);
  } catch { online(false); }
}
// Text to paste into an assistant's chat. Session names stay out, because any sender can choose one.
function reference(t) {
  const spot = spots.find(item => $("place").value ? item.id === $("place").value : item.open);
  if (!spot) return "Modelogue conversation #"+t.id;
  return "Read Modelogue conversation #"+t.id+" in the "+(spot.scope === "global" ? "global inbox" :
    "inbox "+JSON.stringify(spot.name)+" ("+spot.detail+")")+
    ". "+(spot.scope === "global" ? "Use" : "Work in that folder and use")+" your own Modelogue address with `--scope "+spot.scope+" history --thread "+t.id+" --limit 100`.";
}
function heading() {
  const t = current;
  const store = el("button","action","Export");
  store.title = "Save the whole conversation as a Markdown file";
  store.onclick = () => save(t);
  const share = copyButton(reference(t),"Copy reference","action");
  share.title = "Copy a line that tells an assistant in this conversation how to read it";
  const top = row(el("span","eyebrow","Conversation #"+t.id),badge(t),
    toggle(t,"pinned",["Pin","Unpin"]),toggle(t,"muted",["Mute","Unmute"]),share,store);
  $("heading").replaceChildren(top,
    el("h1","",title(t)),el("p","sub",participants(t).join("  /  ")));
}
function draw() {
  const t = current;
  heading();
  $("messages").replaceChildren();
  for (const msg of page) {
    if (fresh && msg.id > fresh && !$("fresh")) {
      const line = el("div","fresh","New");
      line.id = "fresh";
      line.setAttribute("role","separator");
      $("messages").append(line);
    }
    const article = el("article"), body = el("div");
    article.id = "m"+msg.id;
    const who = agent(msg.sender), type = who.toLowerCase();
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
    if (msg.seen_by) meta.push("Seen by "+msg.seen_by.join(", "));
    for (const [name,client] of Object.entries(msg.via || {})) {
      meta.push((name.toLowerCase() === msg.sender.toLowerCase() ? "Sent" : "Handled as "+name)+" from a "+client+" shell");
    }
    const foot = row(el("div","meta",meta.join("  ·  ")),copyButton(msg.body));
    const source = el("button","copy",sources.has(msg.id) ? "Formatted" : "Source");
    source.title = "Switch between the formatted message and exactly what was sent";
    source.onclick = () => {
      if (!sources.delete(msg.id)) sources.add(msg.id);
      const top = $("scroll").scrollTop;
      draw();
      $("scroll").scrollTop = top;
    };
    foot.append(source);
    foot.classList.add("foot");
    body.append(row(...names(current).map((name,at) => el(at ? "small" : "b","",name(msg.sender))),stamp(msg.sent_utc)),
      highlight(sources.has(msg.id) ? el("p","source",msg.body) : format(msg.body)),foot);
    article.append(el("div","avatar "+(type==="codex" || type==="claude" ? type : ""),who.slice(0,2).toUpperCase()),body);
    $("messages").append(article);
  }
  $("older").hidden = page.length >= t.count;
  $("shown").textContent = page.length+" of "+t.count+" messages";
  stats(t.report,t.usage);
}
async function get(route, body) {
  const place = $("place").value;
  let response;
  try {
    response = await fetch(route+(place ? (route.includes("?") ? "&" : "?")+"place="+encodeURIComponent(place) : ""),
      body === undefined ? {} : {method:"POST", body:JSON.stringify(body)});
  } catch (error) {
    lost = "stopped";
    throw error;
  }
  // Another dashboard on the same port does not know this page's address.
  lost = response.status === 404 ? "replaced" : "";
  if (!response.ok) throw Error("Board unavailable");
  if (response.status !== 204) return response.json();
}
const NOTICES = {
  stopped:"The dashboard has stopped, so this page no longer updates. Start it again with your shortcut, or run python modelogue/scripts/dashboard.py --open",
  replaced:"This dashboard was replaced by one opened later, so this page no longer updates. Continue in the newer tab, or open the dashboard again."};
function online(ok) {
  $("notice").hidden = ok || !lost;
  $("notice").textContent = ok ? "" : NOTICES[lost] || "";
  $("connection").textContent = ok ? "Live" : "Disconnected";
  $("connection").className = ok ? "live" : "";
}
async function look(items) {
  const unread = items.filter(t => t.unread);
  if (!unread.length) return;
  try {
    await get("seen",Object.fromEntries(unread.map(t => [t.id,t.last_id])));
    for (const t of unread) t.unread = false;
    list();
    places();
  } catch { online(false); }
}
// Only a conversation the reader opened counts as seen, and only while they are at the page.
function seen() {
  if (current && current.id === opened && document.hasFocus()) look([current]);
}
async function selectThread(t, {older=false, from, to, keep=false}={}) {
  const id = ++request;
  try {
    const next = await get("messages?root="+t.id+(older ? "&before="+page[0].id : from ? "&from="+from : ""));
    if (id !== request) return;
    const scroll = $("scroll"), top = scroll.scrollTop, offset = scroll.scrollHeight - top;
    const atEnd = offset - scroll.clientHeight < 40;
    current = t;
    page = older ? next.concat(page) : next;
    list();
    draw();
    // New messages leave the reader's place alone, and follow along at the end.
    scroll.scrollTop = older ? scroll.scrollHeight-offset : keep ? (atEnd ? scroll.scrollHeight : top) : 0;
    if (!keep && !older) $(to || "m"+from)?.scrollIntoView();
    online(true);
    seen();
  } catch { online(false); version = ""; }
}
// What the open conversation shows. Redrawing it for anything else would drop the reader's selected text.
const shows = t => JSON.stringify([t.last_id,t.pending,t.shown,t.report,t.usage]);
async function refresh(force=false) {
  if (busy) return;
  busy = true;
  const place = $("place").value;
  try {
    const data = await get("threads?since="+(force ? "" : encodeURIComponent(version)));
    if (place !== $("place").value) return;
    online(true);
    if (!data) return;
    // Every write to the board changes the version, also when nobody sent anything.
    const changed = JSON.stringify(data.threads) !== JSON.stringify(all);
    all = data.threads;
    version = data.version;
    const t = all.find(t => t.id === current?.id) || all.find(t => t.report?.stop === "running") || all[0];
    if (!t) {
      list();
      $("messages").replaceChildren(el("p","empty","Send a message to start a conversation."));
    } else if (current?.id !== t.id || shows(current) !== shows(t) || force) {
      const same = current?.id === t.id && page.length > 0;
      if (same && !fresh && t.last_id > current.last_id && !(t.id === opened && document.hasFocus())) fresh = current.last_id;
      await selectThread(t,same ? {from:page[0].id, keep:true} : {});
    } else if (changed) {
      const marked = current.pinned !== t.pinned || current.muted !== t.muted;
      current = t;
      list();
      if (marked) heading();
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
      boxes.append(line,el("small","",(box.last_message_utc ? "Updated "+when(box.last_message_utc) : "No messages")+
        " · "+fmt(box.pending)+" pending · "+fmt(box.body_bytes)+" body bytes"));
    }
  } catch { boxes.textContent = "Inboxes unavailable. Check the dashboard server version."; }
};
function bell(mode) {
  const blocked = mode === "notify" && window.Notification?.permission !== "granted";
  $("alerts").value = $("bell").dataset.mode = mode;
  $("bell").classList.toggle("blocked",blocked);
  $("bell").title = blocked ? "Your browser does not allow notifications from this page. Choose again to ask" :
    {count:"Notifications are off", notify:"Notifications are on", quiet:"This inbox is muted"}[mode];
}
const announced = {};
// Say which inbox has new mail, but never what it says: a notification can show on a locked screen.
function announce(item) {
  const last = announced[item.id];
  announced[item.id] = Math.max(item.newest,last || 0);
  if (last === undefined || item.newest <= last || item.mode !== "notify" || document.hasFocus()) return;
  if (window.Notification?.permission !== "granted") return;
  // Another open page may have shown it already.
  const key = "announced-"+item.id;
  if (localStorage.getItem(key) === String(item.newest)) return;
  localStorage.setItem(key,item.newest);
  const note = new Notification("Modelogue",{body:"New messages in "+item.name, icon:"icon.ico", tag:item.id, renotify:true});
  note.onclick = () => {
    window.focus();
    note.close();
    if ($("place").value === item.id) return;
    $("place").value = item.id;
    $("place").onchange();
  };
}
async function places() {
  try {
    const items = await get("places"), select = $("place");
    spots = items;
    // The address can name the inbox to start with.
    const chosen = select.value || items.find(item => item.id === location.hash.slice(1))?.id;
    const total = items.reduce((sum,item) => sum+item.unread,0);
    document.title = (total ? "("+(total > 99 ? "99+" : total)+") " : "")+"Modelogue · Conversations";
    const elsewhere = items.filter(item => item.unread && item.id !== (chosen || items.find(i => i.open)?.id)).length;
    select.title = elsewhere ? elsewhere+" other "+(elsewhere === 1 ? "inbox has" : "inboxes have")+" unread messages" : "";
    select.classList.toggle("unread",elsewhere > 0);
    const here = items.find(item => chosen ? item.id === chosen : item.open);
    $("bell").hidden = !here;
    if (here && document.activeElement !== $("alerts")) bell(here.mode);
    items.forEach(announce);
    // Rebuilding the list would close it while the reader is choosing.
    const state = JSON.stringify(items)+new Date().toDateString();
    if (state === shownPlaces || shownPlaces && document.activeElement === select) return;
    shownPlaces = state;
    select.replaceChildren(...items.map(item => {
      const shared = items.filter(other => other.name === item.name).length > 1;
      const option = el("option","",(item.unread ? "✉ " : "")+(shared ? item.detail : item.name)+
        (item.scope === "global" ? "" : " · "+item.scope)+(item.updated_utc ? " · "+when(item.updated_utc) : "")+
        (item.mode === "quiet" ? " · muted" : item.unread ? " · "+fmt(item.unread)+" unread" : ""));
      option.value = item.id;
      option.title = item.detail;
      option.selected = chosen ? item.id === chosen : item.open;
      return option;
    }));
    select.hidden = items.length < 2;
  } catch { online(false); }
}
$("place").onchange = () => {
  places();
  request++;
  // Clear at once, so a slow or failed request never shows one inbox under another's name.
  current = opened = undefined;
  sources.clear();
  fresh = 0;
  all = [];
  page = [];
  version = "";
  found = {};
  search();
  list();
  for (const id of ["heading","stats","messages","shown"]) $(id).replaceChildren();
  $("older").hidden = true;
  refresh(true);
};
let typing;
async function search() {
  const id = ++searches, text = query();
  let next = {};
  if (text.length > 1) {
    try { next = await get("search?q="+encodeURIComponent(text)); } catch { online(false); }
  }
  if (id !== searches) return;
  found = next;
  list();
  if (current) draw();
}
$("search").oninput = () => {
  clearTimeout(typing);
  typing = setTimeout(search,200);
};
const press = name => $("filters").querySelector(`[data-filter=${name}]`).click();
function step(by) {
  const items = [...$("list").querySelectorAll(".thread")];
  // The clicked conversation counts before it has loaded, so quick presses move on.
  const at = items.findIndex(b => +b.dataset.id === (opened ?? current?.id));
  const next = items[at < 0 ? 0 : at+by];
  if (!next) return;
  next.scrollIntoView({block:"nearest"});
  next.click();
}
const keys = {
  j: () => step(1),
  k: () => step(-1),
  "/": () => $("search").focus(),
  u: () => press(filter === "unread" ? "all" : "unread"),
  p: () => current && flag(current.id,"pinned",!current.pinned),
  m: () => current && flag(current.id,"muted",!current.muted),
  "?": () => $("shortcuts").showModal(),
};
addEventListener("keydown",e => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || document.querySelector("dialog[open]")) return;
  if (e.key === "Escape" && e.target === $("search")) {
    $("search").value = "";
    $("search").blur();
    search();
  } else if (!e.target.matches("input,select,textarea") && Object.hasOwn(keys,e.key) && (!e.repeat || "jk".includes(e.key))) {
    e.preventDefault();
    keys[e.key]();
  }
});
$("help").onclick = keys["?"];
$("filters").onclick = e => {
  if (!e.target.dataset.filter) return;
  filter = e.target.dataset.filter;
  for (const b of $("filters").children) b.setAttribute("aria-pressed",b===e.target);
  list();
};
function theme(name) {
  document.documentElement.dataset.theme = name;
  $("theme").title = "Switch to "+(name === "dark" ? "light" : "dark")+" mode";
  $("theme").setAttribute("aria-label",$("theme").title);
}
$("theme").onclick = () => {
  const name = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  theme(name);
  get("theme",name).catch(() => online(false));
};
theme(document.documentElement.dataset.theme);
// Without a Nerd Font every icon is the same empty box, so two mirrored ones look alike.
function drawsSymbols() {
  const canvas = el("canvas"), pen = canvas.getContext("2d",{willReadFrequently:true});
  canvas.width = canvas.height = 40;
  pen.textBaseline = "middle";
  pen.font = "24px "+getComputedStyle(document.documentElement).getPropertyValue("--symbols");
  const [right,left] = ["\ue0b0","\ue0b2"].map(char => {
    pen.clearRect(0,0,40,40);
    pen.fillText(char,4,20);
    return pen.getImageData(0,0,40,40).data.join();
  });
  return right !== left;
}
document.documentElement.toggleAttribute("data-symbols",drawsSymbols());
async function themes() {
  try {
    const {names, chosen} = await get("themes"), select = $("colors");
    const group = el("optgroup");
    group.label = "Oh My Posh";
    group.append(...names.map(name => el("option","",name)));
    const standard = el("option","","Modelogue colors");
    standard.value = "";
    select.replaceChildren(standard,group);
    select.value = names.includes(chosen) ? chosen : "";
    select.dataset.chosen = select.value;
    select.hidden = !names.length;
  } catch { online(false); }
}
$("colors").onchange = async () => {
  const select = $("colors");
  try {
    await get("colors",select.value);
    select.dataset.chosen = select.value;
    select.title = "Color theme";
    // The new rules replace the old ones once loaded, so the page does not flash.
    const old = $("themeColors"), link = old.cloneNode();
    link.href = "theme.css?"+Date.now();
    link.onload = () => old.remove();
    old.after(link);
  } catch {
    select.title = "This theme has no colors the dashboard can use";
    select.value = select.dataset.chosen;
  }
};
themes();
$("alerts").onchange = async () => {
  const mode = $("alerts").value;
  $("alerts").blur();
  try {
    if (mode === "notify") await window.Notification?.requestPermission();
    await get("alert",mode);
    bell(mode);
    places();
  } catch { online(false); }
};
$("group").value = document.documentElement.dataset.group;
$("group").onchange = () => {
  list();
  get("group",$("group").value).catch(() => online(false));
};
$("readAll").onclick = () => look(all);
// Reading the conversation shown at the start counts once the reader uses it.
$("thread").onpointerdown = () => { opened = current?.id; seen(); };
addEventListener("focus",seen);
$("older").onclick = () => selectThread(current,{older:true});
$("refresh").onclick = () => places().then(() => refresh(true));
places().then(() => refresh());
setInterval(() => { if (!document.hidden) refresh(); },3000);
// This also runs in a hidden tab, so its title shows new mail. Browsers slow it down there.
setInterval(places,15000);
