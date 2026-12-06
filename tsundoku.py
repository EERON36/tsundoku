"""Tsundoku: a want-to-read list fed from a Discord channel, with a small web page."""
import asyncio
import csv
import html
import io
import os
import re
import sqlite3
import zlib
from urllib.parse import quote_plus
from contextlib import contextmanager

import aiohttp
import discord
from aiohttp import web

TOKEN = os.environ.get("DISCORD_TOKEN", "")
CHANNEL_ID = int(os.environ.get("READING_CHANNEL_ID") or 0)
DB_PATH = os.environ.get("DB_PATH", "tsundoku.db")
PORT = int(os.environ.get("PORT", "8080"))
UNDO = "❌"


# ---------- database ----------

@contextmanager
def db():
    """Connection that commits on success and always closes."""
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


COLUMNS = {  # added after version 1; old databases get them on startup
    "status": "TEXT NOT NULL DEFAULT 'to-read'",
    "goodreads_id": "INTEGER",
    "series": "TEXT",
    "series_no": "TEXT",
}


def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            cover TEXT,
            link TEXT,
            added TEXT NOT NULL DEFAULT (date('now')),
            msg_id INTEGER,
            reply_id INTEGER)""")
        cols = {r["name"] for r in con.execute("PRAGMA table_info(books)")}
        for name, kind in COLUMNS.items():
            if name not in cols:
                con.execute(f"ALTER TABLE books ADD COLUMN {name} {kind}")
        if "archived" in cols:  # move the old archived/reading flags into status
            reading = "WHEN reading = 1 THEN 'reading'" if "reading" in cols else ""
            con.execute(f"UPDATE books SET status = CASE WHEN archived = 1 THEN 'finished' "
                        f"{reading} ELSE 'to-read' END")
            for old in ("archived", "reading"):
                if old in cols:
                    con.execute(f"ALTER TABLE books DROP COLUMN {old}")


def add_book(book, msg_id=None):
    with db() as con:
        return con.execute(
            "INSERT INTO books (title, author, cover, link, msg_id) VALUES (?, ?, ?, ?, ?)",
            (book["title"], book["author"], book["cover"], book["link"], msg_id),
        ).lastrowid


def set_reply(book_id, reply_id):
    with db() as con:
        con.execute("UPDATE books SET reply_id = ? WHERE id = ?", (reply_id, book_id))


def remove_by_message(message_id):
    """Delete the book tied to a Discord message (the post or the bot's reply). Returns the row or None."""
    with db() as con:
        row = con.execute("SELECT * FROM books WHERE msg_id = ? OR reply_id = ?",
                          (message_id, message_id)).fetchone()
        if row:
            con.execute("DELETE FROM books WHERE id = ?", (row["id"],))
    if row and os.path.exists(cover_path(row["id"])):
        os.remove(cover_path(row["id"]))  # ids get reused, so a stale cover would show on the next book
    return row


STATUSES = ("reading", "to-read", "finished", "dnf")


def set_status(book_id, status):
    with db() as con:
        con.execute("UPDATE books SET status = ? WHERE id = ?", (status, book_id))
        return con.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()


def list_books(status):
    with db() as con:
        return con.execute("SELECT * FROM books WHERE status = ? ORDER BY added DESC, id DESC",
                           (status,)).fetchall()


def goodreads_url(b):
    if b["goodreads_id"]:
        return f"https://www.goodreads.com/book/show/{b['goodreads_id']}"
    # shortcut: a search for books added here, since Open Library rarely knows the Goodreads ID.
    return "https://www.goodreads.com/search?q=" + quote_plus(f"{b['title']} {b['author']}")


# ---------- Goodreads import ----------

SHELVES = {"read": "finished", "currently-reading": "reading", "to-read": "to-read",
           "did-not-finish": "dnf"}
SERIES = re.compile(r"\s*\(([^()]+?),?\s*#([\d.]+)\)\s*$")  # "Title (Series, #2)"


def parse_title(raw):
    """Split 'Title (Series, #2)' into ('Title', 'Series', '2')."""
    m = SERIES.search(raw)
    return (raw[:m.start()], m[1], m[2]) if m else (raw, None, None)


def import_goodreads(text):
    """Add or update books from a Goodreads export. Goodreads wins on status. Returns (added, updated)."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if rows and not {"Book Id", "Title", "Exclusive Shelf"} <= rows[0].keys():
        raise ValueError("This doesn't look like a Goodreads export.")
    added = updated = 0
    with db() as con:
        for r in rows:
            status = SHELVES.get(r["Exclusive Shelf"])
            if not status:
                continue
            title, series, series_no = parse_title(r["Title"].strip())
            author = " ".join(r["Author"].split())
            gid = int(r["Book Id"])
            isbn = r["ISBN13"].strip('="')
            cover = f"https://covers.openlibrary.org/b/isbn/{isbn}-M.jpg" if isbn else None
            date = r["Date Added"].replace("/", "-") or None
            old = (con.execute("SELECT id FROM books WHERE goodreads_id = ?", (gid,)).fetchone()
                   or con.execute("SELECT id FROM books WHERE goodreads_id IS NULL AND lower(title) = lower(?)",
                                  (title,)).fetchone())
            if old:
                con.execute("UPDATE books SET title = ?, author = ?, status = ?, goodreads_id = ?, series = ?, "
                            "series_no = ?, cover = COALESCE(cover, ?) WHERE id = ?",
                            (title, author, status, gid, series, series_no, cover, old["id"]))
                updated += 1
            else:
                con.execute("INSERT INTO books (title, author, status, goodreads_id, series, series_no, cover, added) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, date('now')))",
                            (title, author, status, gid, series, series_no, cover, date))
                added += 1
    return added, updated


# ---------- book lookup (Open Library, no key needed) ----------

def candidates(text):
    """The full text, then (for typos) the text with one word left out at a time."""
    words = text.split()
    yield text
    if 3 <= len(words) <= 8:
        for i in reversed(range(len(words))):  # drop author words before title words
            yield " ".join(words[:i] + words[i + 1:])


async def lookup(text):
    """Best match for loose 'title author' text. Falls back to the raw text if nothing is found."""
    book = {"title": text, "author": "", "cover": None, "link": None, "found": False}
    docs = []
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            for q in candidates(text):
                async with s.get("https://openlibrary.org/search.json",
                                 params={"q": q, "limit": 1,
                                         "fields": "title,author_name,cover_i,key"}) as r:
                    docs = (await r.json()).get("docs", [])
                if docs:
                    break
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return book
    if docs:
        d = docs[0]
        book["found"] = True
        book["title"] = d.get("title") or text
        book["author"] = ", ".join(d.get("author_name", [])[:2])
        if d.get("cover_i"):
            book["cover"] = f"https://covers.openlibrary.org/b/id/{d['cover_i']}-M.jpg"
        if d.get("key"):
            book["link"] = f"https://openlibrary.org{d['key']}"
    return book


# ---------- cover cache ----------
# Open Library covers take 2-3 s each (two redirects), so each one is downloaded once and served locally.

COVERS_DIR = os.path.join(os.path.dirname(DB_PATH) or ".", "covers")
cache_lock = asyncio.Lock()


def cover_path(book_id):
    return os.path.join(COVERS_DIR, f"{book_id}.jpg")


async def fetch_cover(session, book_id, url):
    """Download one cover. Returns the local path, or None if there is no real cover."""
    try:
        async with session.get(url) as r:
            data = await r.read() if r.status == 200 else b""
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None  # network trouble: try again next time
    if len(data) < 1000:  # Open Library sends a tiny blank image when it has no cover
        with db() as con:
            con.execute("UPDATE books SET cover = NULL WHERE id = ?", (book_id,))
        return None
    os.makedirs(COVERS_DIR, exist_ok=True)
    tmp = cover_path(book_id) + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, cover_path(book_id))
    return cover_path(book_id)


async def cache_covers():
    """Download every cover not cached yet, one at a time."""
    async with cache_lock:
        with db() as con:
            rows = con.execute("SELECT id, cover FROM books WHERE cover IS NOT NULL").fetchall()
        todo = [r for r in rows if not os.path.exists(cover_path(r["id"]))]
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            for r in todo:
                await fetch_cover(s, r["id"], r["cover"])


def start_caching():
    asyncio.get_running_loop().create_task(cache_covers())


# ---------- Discord bot ----------

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


@client.event
async def on_ready():
    print(f"Discord: logged in as {client.user}, watching channel {CHANNEL_ID}")


@client.event
async def on_message(msg):
    if msg.author.bot or msg.channel.id != CHANNEL_ID or not msg.content.strip():
        return
    async with msg.channel.typing():
        book = await lookup(msg.content.strip())
    book_id = add_book(book, msg.id)
    note = "Saved." if book["found"] else "Couldn't find it, so I saved it as you typed it."
    embed = discord.Embed(title=book["title"], url=book["link"],
                          description=f"{book['author']}\n\n{note} React {UNDO} to undo.")
    reply = await msg.reply(embed=embed, mention_author=False)  # reply now, add the cover when it arrives
    set_reply(book_id, reply.id)
    await reply.add_reaction(UNDO)
    if book["cover"]:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            path = await fetch_cover(s, book_id, book["cover"])
        if path:
            embed.set_thumbnail(url="attachment://cover.jpg")
            try:
                await reply.edit(embed=embed, attachments=[discord.File(path, "cover.jpg")])
            except discord.NotFound:
                pass  # the reply was undone while the cover downloaded


@client.event
async def on_raw_reaction_add(payload):
    if payload.user_id == client.user.id or str(payload.emoji) != UNDO:
        return
    row = remove_by_message(payload.message_id)
    if row and row["reply_id"]:
        channel = client.get_channel(payload.channel_id)
        await channel.get_partial_message(row["reply_id"]).edit(
            content=f"Removed: {row['title']}", embed=None)


# ---------- web page ----------

CSS = """
:root{color-scheme:light dark;--bg:#fbfbfd;--raised:#fff;--text:#1d1d1f;--muted:#5f5f66;--accent:#0066cc;
--on-accent:#fff;--tint:rgba(0,102,204,.1);--tint-hover:rgba(0,102,204,.17);--line:rgba(0,0,0,.1);
--shadow:0 6px 18px rgba(0,0,0,.13),0 1px 3px rgba(0,0,0,.08);--lift:0 16px 34px rgba(0,0,0,.2),0 2px 6px rgba(0,0,0,.08);
--ease:cubic-bezier(.16,1,.3,1)}
@media (prefers-color-scheme:dark){:root{--bg:#000;--raised:#1c1c1e;--text:#f5f5f7;--muted:#a1a1a6;--accent:#4da3ff;
--on-accent:#00172e;--tint:rgba(77,163,255,.16);--tint-hover:rgba(77,163,255,.26);--line:rgba(255,255,255,.14);
--shadow:0 6px 18px rgba(0,0,0,.55);--lift:0 16px 34px rgba(0,0,0,.7)}}
*{box-sizing:border-box}
html{font-size:17px;-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);line-height:1.45;-webkit-font-smoothing:antialiased;
font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif}
::selection{background:var(--accent);color:var(--on-accent)}
a{color:inherit;text-decoration:none}
a:hover{color:var(--accent);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:.2em}
:focus-visible{outline:3px solid var(--accent);outline-offset:3px;border-radius:8px}
main{max-width:1200px;margin:0 auto;padding:3.5rem 2.5rem 5rem}
header{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:1.75rem 3rem}
h1{font-size:2.75rem;line-height:1.05;letter-spacing:-.025em;margin:0}
.summary{color:var(--muted);margin:.6rem 0 0;font-size:1.05rem}
.add{display:flex;gap:.75rem;flex:1 1 24rem;max-width:34rem}
.add input{flex:1;min-width:0;font:inherit;min-height:3rem;padding:.7rem 1.1rem;border-radius:12px;
border:1px solid var(--line);background:var(--raised);color:var(--text)}
.add input::placeholder{color:var(--muted);opacity:1}
.note{color:var(--muted);font-size:.9rem;margin:1.5rem 0 0;max-width:44rem}
.btn{font:inherit;font-size:.9rem;font-weight:600;line-height:1.2;min-height:2.6rem;padding:.6rem 1.05rem;
border-radius:12px;border:0;cursor:pointer;background:var(--tint);color:var(--accent);
display:inline-flex;align-items:center;justify-content:center;transition:background-color .2s,transform .2s var(--ease)}
.btn:hover{background:var(--tint-hover);text-decoration:none;color:var(--accent)}
.btn:active{transform:scale(.97)}
.btn.primary{background:var(--accent);color:var(--on-accent)}
.btn.primary:hover{background:color-mix(in srgb,var(--accent) 86%,#000);color:var(--on-accent)}
.add .btn{min-height:3rem;font-size:1rem;padding:.6rem 1.4rem}
form{margin:0}
section{margin-top:3rem}
h2{font-size:1.75rem;line-height:1.2;letter-spacing:-.02em;margin:0 0 .75rem;display:flex;align-items:baseline;gap:.6rem}
.count{color:var(--muted);font-weight:500}
h3{margin:0;letter-spacing:-.01em}
.meta{color:var(--muted);margin:.2rem 0 0;font-size:.85rem}
.actions{display:flex;flex-wrap:wrap;gap:.6rem}
.cover{display:block;width:100%;height:auto;aspect-ratio:2/3;object-fit:cover;border-radius:8px;box-shadow:var(--shadow);background:var(--raised)}
.made{display:flex;flex-direction:column;justify-content:space-between;padding:.9rem;color:#fff;
background:linear-gradient(160deg,hsl(var(--h) 42% 34%),hsl(var(--h) 46% 24%));overflow:hidden}
.made b{font-size:1rem;line-height:1.2;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:5;-webkit-box-orient:vertical;overflow:hidden}
.made small{font-size:.7rem;opacity:.9}
.empty{color:var(--muted);font-size:1.05rem;margin:0}
.bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:1rem 2rem;margin-top:3rem;margin-bottom:1rem}
.tabs{display:flex;gap:.25rem;padding:.3rem;border-radius:14px;background:var(--tint);overflow-x:auto;max-width:100%}
[role="tab"]{font:inherit;font-size:.95rem;font-weight:600;white-space:nowrap;min-height:2.6rem;padding:.5rem 1.1rem;border:0;
border-radius:10px;background:transparent;color:var(--muted);cursor:pointer;display:flex;align-items:baseline;gap:.4rem;
transition:background-color .25s var(--ease),color .25s var(--ease)}
[role="tab"]:hover{color:var(--text)}
[role="tab"][aria-selected="true"]{background:var(--raised);color:var(--text);box-shadow:0 1px 4px rgba(0,0,0,.12)}
[role="tab"] .count{font-weight:500}
.find{flex:0 1 20rem}
.panel{margin-top:.5rem}
.panel-title{display:none}
.searching .panel-title{display:flex;margin-top:2rem}
.searching .tabs{opacity:.55}
.import{padding:1rem .5rem}
.find input{width:100%;font:inherit;min-height:3rem;padding:.7rem 1.1rem;border-radius:12px;border:1px solid var(--line);background:var(--raised);color:var(--text)}
.find input::placeholder{color:var(--muted);opacity:1}
.rows{list-style:none;padding:0;margin:0}
.row{display:grid;grid-template-columns:2.6rem 1fr auto;gap:1.25rem;align-items:center;padding:.75rem .5rem;border-radius:10px}
.row:hover{background:var(--tint)}
.row+.row{box-shadow:0 -1px 0 var(--line)}
.row .cover{border-radius:5px;box-shadow:none}
.row .made{padding:0}
.row .made *{display:none}
.row h3{font-size:1rem;line-height:1.3}
.import p{color:var(--muted);max-width:44rem;margin:0 0 1.25rem}
.import form{display:flex;flex-wrap:wrap;gap:1rem;align-items:center}
.import input{font:inherit;font-size:.9rem;color:var(--muted)}
.import input::file-selector-button{font:inherit;font-weight:600;min-height:2.6rem;padding:.6rem 1.05rem;margin-right:1rem;
border:0;border-radius:12px;background:var(--tint);color:var(--accent);cursor:pointer}
.message{max-width:40rem;margin:6rem auto 0}
.message p{font-size:1.25rem;margin:0 0 2rem}
@media (max-width:700px){
html{font-size:16px}
main{padding:2rem 1.25rem 4rem}
h1{font-size:2.2rem}
.add{flex-basis:100%}
section{margin-top:3rem}
.row{grid-template-columns:2.4rem 1fr;gap:1rem;padding:.75rem .25rem}
.row .actions{grid-column:2}
.panel{margin-top:.5rem}
.find{flex:1 1 100%}
.tabs{display:grid;grid-template-columns:1fr 1fr;width:100%}
[role="tab"]{justify-content:center}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""


def shell(title, body):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>')


TITLES = {"reading": "Reading now", "to-read": "To read", "finished": "Finished", "dnf": "Did not finish"}
BUTTONS = {"to-read": [("reading", "Start reading"), ("finished", "Finished")],
           "reading": [("finished", "Finished"), ("dnf", "Did not finish"), ("to-read", "Back to list")],
           "finished": [("to-read", "Restore")],
           "dnf": [("to-read", "Restore")]}


def buttons(b):
    out = []
    for i, (status, label) in enumerate(BUTTONS[b["status"]]):
        # Goodreads opens in a new tab; this tab reloads to show the move.
        extra = ' target="_blank" onsubmit="setTimeout(()=>location.reload(),300)"' if status != "to-read" else ""
        kind = "btn primary" if i == 0 and status != "to-read" else "btn"
        out.append(f'<form method="post" action="/books/{b["id"]}/{status}"{extra}>'
                   f'<button class="{kind}" aria-label="{html.escape(label)}: {html.escape(b["title"])}">'
                   f'{label}</button></form>')
    return f'<div class="actions">{"".join(out)}</div>'


def cover(b):
    e = html.escape
    src = f"/covers/{b['id']}.jpg" if os.path.exists(cover_path(b["id"])) else b["cover"]
    if src:
        return f'<img class="cover" src="{e(src)}" alt="" loading="lazy" width="400" height="600">'
    hue = zlib.crc32(b["title"].encode()) % 360  # same title, same colour, every time
    return (f'<div class="cover made" style="--h:{hue}" aria-hidden="true">'
            f'<b>{e(b["title"])}</b><small>{e(b["author"])}</small></div>')


def heading(b):
    e = html.escape
    link = b["link"] or (goodreads_url(b) if b["goodreads_id"] else None)
    title = f'<a href="{e(link)}">{e(b["title"])}</a>' if link else e(b["title"])
    series = f' · {e(b["series"])} #{e(b["series_no"])}' if b["series"] else ""
    return f'<h3>{title}</h3><p class="meta">{e(b["author"])}{series}</p>'


def row(b):
    return f'<li class="row">{cover(b)}<div>{heading(b)}</div>{buttons(b)}</li>'


# Tabs switch the lists (the chosen tab survives reloads via the URL hash). Typing in Find a book
# searches every list at once, showing each list that has matches under its own heading.
PAGE_SCRIPT = """<script>
const tabs = [...document.querySelectorAll('[role="tab"]')];
const find = document.getElementById("find");
let current = "to-read";
function show(id) {
  current = id;
  for (const t of tabs) {
    const on = t.dataset.tab === id;
    t.setAttribute("aria-selected", on);
    t.tabIndex = on ? 0 : -1;
    document.getElementById("panel-" + t.dataset.tab).hidden = !on;
  }
}
tabs.forEach((t, i) => {
  t.addEventListener("click", () => {
    find.value = ""; search();
    show(t.dataset.tab); history.replaceState(null, "", "#" + t.dataset.tab);
  });
  t.addEventListener("keydown", e => {
    const step = {ArrowRight: 1, ArrowLeft: -1}[e.key];
    if (step) { const next = tabs[(i + step + tabs.length) % tabs.length]; next.focus(); next.click(); }
  });
});
function search() {
  const q = find.value.trim().toLowerCase();
  document.body.classList.toggle("searching", !!q);
  for (const r of document.querySelectorAll(".row")) r.hidden = !r.children[1].textContent.toLowerCase().includes(q);
  if (!q) return show(current);
  for (const p of document.querySelectorAll(".panel")) {
    p.hidden = p.id === "panel-import" || ![...p.querySelectorAll(".row")].some(r => !r.hidden);
  }
}
find.addEventListener("input", search);
const start = location.hash.slice(1);
show(tabs.some(t => t.dataset.tab === start) ? start : "to-read");
</script>"""


def count_heading(status, rows):
    return f'{TITLES[status]} <span class="count">{len(rows)}</span>'


def panel(key, label, body):
    return (f'<section class="panel" id="panel-{key}" role="tabpanel" aria-labelledby="tab-{key}">'
            f'<h2 class="panel-title">{label}</h2>{body}</section>')


async def index(_):
    lists = {s: list_books(s) for s in STATUSES}
    parts = [
        '<header><div><h1>Tsundoku</h1>'
        f'<p class="summary">{len(lists["to-read"])} to read · {len(lists["reading"])} reading · '
        f'{len(lists["finished"])} finished</p></div>'
        '<form class="add" method="post" action="/add">'
        '<input name="q" required placeholder="Title and author" aria-label="Add a book: title and author">'
        '<button class="btn primary">Add</button></form></header>'
        '<p class="note">Start reading, Finished and Did not finish also open the book on Goodreads '
        'in a new tab, so you can mark it there.</p>'
    ]
    if lists["reading"]:
        parts.append(f'<section class="now"><h2>{count_heading("reading", lists["reading"])}</h2>'
                     f'<ul class="rows">{"".join(map(row, lists["reading"]))}</ul></section>')

    def rows_or(status, empty):
        rows = lists[status]
        return f'<ul class="rows">{"".join(map(row, rows))}</ul>' if rows else f'<p class="empty">{empty}</p>'

    tab_list = [("to-read", count_heading("to-read", lists["to-read"]),
                 rows_or("to-read", "Nothing waiting. Post a book in Discord or add one above.")),
                ("finished", count_heading("finished", lists["finished"]),
                 rows_or("finished", "No finished books yet.")),
                ("dnf", count_heading("dnf", lists["dnf"]),
                 rows_or("dnf", "No books set aside.")),
                ("import", "Import",
                 '<div class="import"><p>On Goodreads, open My Books, then Import and export, then Export '
                 'Library. Choose that file here. Goodreads wins: books already in your list take its shelf.</p>'
                 '<form method="post" action="/import" enctype="multipart/form-data">'
                 '<input type="file" name="file" accept=".csv" required aria-label="Goodreads export file">'
                 '<button class="btn primary">Import</button></form></div>')]
    tabs = "".join(f'<button type="button" role="tab" id="tab-{k}" data-tab="{k}" aria-controls="panel-{k}">'
                   f'{label}</button>' for k, label, _ in tab_list)
    parts.append('<div class="bar"><div class="tabs" role="tablist" aria-label="Lists">' + tabs + '</div>'
                 '<div class="find"><input type="search" id="find" placeholder="Find a book" '
                 'aria-label="Find a book" autocomplete="off"></div></div>')
    parts.append("".join(panel(k, label, body) for k, label, body in tab_list))
    parts.append(PAGE_SCRIPT)
    return web.Response(content_type="text/html", text=shell("Tsundoku", "".join(parts)))


async def add(request):
    text = (await request.post()).get("q", "").strip()
    if text:
        add_book(await lookup(text[:200]))
        start_caching()
    raise web.HTTPSeeOther("/")


async def change_status(request):
    status = request.match_info["status"]
    row_ = set_status(int(request.match_info["id"]), status)
    raise web.HTTPSeeOther(goodreads_url(row_) if row_ and status != "to-read" else "/")


async def import_page(request):
    f = (await request.post()).get("file")
    try:
        if not hasattr(f, "file"):
            raise ValueError("No file was chosen.")
        added, updated = import_goodreads(f.file.read().decode("utf-8-sig"))
        title, msg = "Import done", (f"Imported {added} new books and updated {updated}. "
                                     "Covers will load over the next few minutes.")
        start_caching()
    except (ValueError, KeyError, UnicodeDecodeError) as err:
        title, msg = "Import failed", f"Import failed: {err}"
    return web.Response(content_type="text/html", text=shell(f"Tsundoku: {title}", (
        f'<div class="message"><h1>{title}</h1><p class="summary">{html.escape(msg)}</p><br>'
        '<a class="btn primary" href="/">Back to your list</a></div>')))


async def api_books(_):
    """JSON for the Homepage dashboard's custom API widget."""
    todo, reading = list_books("to-read"), list_books("reading")
    return web.json_response({"count": len(todo),
                              "latest": todo[0]["title"] if todo else None,
                              "reading": reading[0]["title"] if reading else None,
                              "books": [dict(b) for b in todo]})


def make_app():
    # shortcut: no login, so keep it on the home network only; add auth before exposing it.
    app = web.Application(client_max_size=20 * 1024**2)  # big Goodreads exports
    app.add_routes([web.get("/", index), web.post("/add", add),
                    web.post(r"/books/{id:\d+}/{status:to-read|reading|finished|dnf}", change_status),
                    web.post("/import", import_page),
                    web.get("/api/books", api_books)])
    os.makedirs(COVERS_DIR, exist_ok=True)
    app.router.add_static("/covers", COVERS_DIR)
    return app


async def main():
    init_db()
    runner = web.AppRunner(make_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    print(f"Web page on port {PORT}")
    start_caching()
    if TOKEN:
        discord.utils.setup_logging()  # show connection errors in docker logs
        await client.start(TOKEN)
    else:
        print("No DISCORD_TOKEN set, running the web page only.")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
