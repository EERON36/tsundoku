"""Tsundoku: a want-to-read list fed from a Discord channel, with a small web page."""
import asyncio
import csv
import datetime
import html
import io
import os
import re
import sqlite3
import time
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
        con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("""CREATE TABLE IF NOT EXISTS alerts (
            series TEXT NOT NULL, position INTEGER NOT NULL, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
            released INTEGER NOT NULL DEFAULT 0, msg_id INTEGER, added INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (series, position))""")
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
    global series_task_started
    print(f"Discord: logged in as {client.user}, watching channel {CHANNEL_ID}")
    if HARDCOVER_TOKEN and not series_task_started:  # on_ready also fires after reconnects
        series_task_started = True
        asyncio.get_running_loop().create_task(weekly_series_check())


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
    if payload.user_id == client.user.id:
        return
    if str(payload.emoji) == ADD:
        return await add_from_alert(payload)
    if str(payload.emoji) != UNDO:
        return
    row = remove_by_message(payload.message_id)
    if row and row["reply_id"]:
        channel = client.get_channel(payload.channel_id)
        await channel.get_partial_message(row["reply_id"]).edit(
            content=f"Removed: {row['title']}", embed=None)


# ---------- weekly series check (Hardcover) ----------
# Once a week, for each series with a finished or current book, ask Hardcover for books past the highest
# number on the list and post the next one to the reading channel once (and again when an announced one is out).

HARDCOVER_TOKEN = os.environ.get("HARDCOVER_TOKEN", "").strip().removeprefix("Bearer ").strip()
ADD = "➕"
WEEK = 7 * 24 * 3600
SKIP_WORDS = ("box set", "boxed set", "boxset", "collection", "omnibus", "books 1", "deluxe", "bundle", "trilogy set")
SERIES_QUERY = """query ($name: String!) {
  series(where: {name: {_eq: $name}}, limit: 5) {
    name
    author { name }
    book_series(where: {position: {_is_null: false}, compilation: {_eq: false}}, order_by: {position: asc}) {
      position
      featured
      book { title release_date slug }
    }
  }
}"""
series_task_started = False


def series_to_check():
    """[(series, author, highest number on the list, titles on the list)] for series you have read from."""
    groups = {}
    with db() as con:
        for b in con.execute("SELECT series, series_no, author, title, status FROM books WHERE series IS NOT NULL"):
            g = groups.setdefault(b["series"], {"author": b["author"], "top": 0.0, "titles": set(), "read": False})
            try:
                g["top"] = max(g["top"], float(b["series_no"]))
            except (TypeError, ValueError):
                pass
            g["titles"].add(b["title"].lower())
            g["read"] |= b["status"] in ("finished", "reading")
    return [(name, g["author"], g["top"], g["titles"]) for name, g in sorted(groups.items()) if g["read"]]


def surname(name):
    return (name or "").split()[-1].lower() if (name or "").split() else ""


def pick_series(candidates, author):
    """The Hardcover series by the same author (series names are not unique)."""
    same = [c for c in candidates if surname((c.get("author") or {}).get("name")) == surname(author)]
    return same[0] if same else (candidates[0] if len(candidates) == 1 else None)


def next_book(found, top, titles, today):
    """The next whole-numbered book after `top` that isn't on the list, or None until it has a release date.
    Hardcover lists every edition and translation at a number; its main one is marked featured."""
    best = None
    for bs in found.get("book_series") or []:
        book = bs.get("book") or {}
        title = (book.get("title") or "").strip()
        try:
            pos = float(bs["position"])
        except (TypeError, ValueError):
            continue
        if pos <= top or pos != int(pos) or not title or title.lower() in titles:
            continue
        if any(w in title.lower() for w in SKIP_WORDS):
            continue
        rank = (pos, not bs.get("featured"), not book.get("release_date"))
        if best is None or rank < best[0]:
            best = (rank, {"position": int(pos), "title": title, "date": book.get("release_date"),
                           "slug": book.get("slug")})
    if not best or not best[1]["date"]:
        return None
    return {**best[1], "released": best[1]["date"] <= today}


async def hardcover_series(session, name):
    async with session.post("https://api.hardcover.app/v1/graphql",
                            json={"query": SERIES_QUERY, "variables": {"name": name}},
                            headers={"authorization": f"Bearer {HARDCOVER_TOKEN}"}) as r:
        data = await r.json()
    if "errors" in data or "data" not in data:
        raise RuntimeError(f"Hardcover: {data.get('errors') or data}")
    return data["data"]["series"]


async def check_series(fetch, post, today=None):
    """Find new series books and post the ones not announced yet. Returns how many were posted."""
    today = today or datetime.date.today().isoformat()
    posted = 0
    for name, author, top, titles in series_to_check():
        found = pick_series(await fetch(name), author)
        book = next_book(found, top, titles, today) if found else None
        if not book:
            continue
        with db() as con:
            old = con.execute("SELECT released FROM alerts WHERE series = ? AND position = ?",
                              (name, book["position"])).fetchone()
        if old and (old["released"] or not book["released"]):
            continue  # already told you, and nothing changed
        msg_id = await post(name, author, book)
        with db() as con:
            con.execute("INSERT OR REPLACE INTO alerts (series, position, title, author, released, msg_id) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (name, book["position"], book["title"], author, int(book["released"]), msg_id))
        posted += 1
    return posted


async def post_alert(series, author, book):
    d = datetime.date.fromisoformat(book["date"])
    when = "Out now." if book["released"] else f"Coming {d.day} {d:%B %Y}."
    url = f"https://hardcover.app/books/{book['slug']}" if book["slug"] else None
    embed = discord.Embed(title=book["title"], url=url,
                          description=f"New in {series}, book {book['position']}, by {author}.\n{when}\n\n"
                                      f"React {ADD} to add it to your list.")
    msg = await client.get_channel(CHANNEL_ID).send(embed=embed)
    await msg.add_reaction(ADD)
    return msg.id


async def add_from_alert(payload):
    with db() as con:
        alert = con.execute("SELECT * FROM alerts WHERE msg_id = ? AND added = 0", (payload.message_id,)).fetchone()
        if not alert:
            return
        con.execute("UPDATE alerts SET added = 1 WHERE msg_id = ?", (payload.message_id,))
    add_book(await lookup(f"{alert['title']} {alert['author']}"))
    start_caching()
    await client.get_channel(payload.channel_id).get_partial_message(payload.message_id).reply(
        f"Added {alert['title']} to your list.", mention_author=False)


async def weekly_series_check():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async def fetch(name):
            await asyncio.sleep(1.1)  # Hardcover allows about 60 requests a minute
            return await hardcover_series(s, name)

        while True:
            with db() as con:
                last = con.execute("SELECT value FROM meta WHERE key = 'series_checked'").fetchone()
            if time.time() - float(last["value"] if last else 0) >= WEEK:
                try:
                    print(f"Series check: posted {await check_series(fetch, post_alert)} new books")
                    with db() as con:
                        con.execute("INSERT OR REPLACE INTO meta VALUES ('series_checked', ?)", (str(time.time()),))
                except Exception as err:  # keep the bot alive; try again in an hour
                    print(f"Series check failed: {err}")
            await asyncio.sleep(3600)


# ---------- web page ----------

CSS = """
:root{color-scheme:light dark;--bg:#f4f3ef;--raised:#fff;--text:#1d1d1f;--muted:#6b6b70;--accent:#0066cc;--on-accent:#fff;
--tint:rgba(0,102,204,.09);--tint-hover:rgba(0,102,204,.16);--fill:rgba(118,118,128,.12);--hover:rgba(0,0,0,.035);
--line:rgba(0,0,0,.08);--sheet:0 1px 2px rgba(0,0,0,.04),0 14px 36px rgba(31,27,20,.07);
--glow:radial-gradient(1100px 620px at 8% -12%,rgba(0,102,204,.10),transparent 62%),
radial-gradient(900px 560px at 100% -4%,rgba(214,140,60,.12),transparent 60%);
--serif:"New York","Iowan Old Style","Charter","Cambria","Georgia",ui-serif,serif;--ease:cubic-bezier(.16,1,.3,1)}
@media (prefers-color-scheme:dark){:root{--bg:#0b0b0d;--raised:#18181b;--text:#f5f5f7;--muted:#a1a1a6;--accent:#5aa9ff;
--on-accent:#00172e;--tint:rgba(90,169,255,.14);--tint-hover:rgba(90,169,255,.24);--fill:rgba(118,118,128,.24);
--hover:rgba(255,255,255,.05);--line:rgba(255,255,255,.08);--sheet:0 1px 0 rgba(255,255,255,.04) inset,0 18px 40px rgba(0,0,0,.5);
--glow:radial-gradient(1100px 620px at 8% -12%,rgba(64,120,255,.20),transparent 62%),
radial-gradient(900px 560px at 100% -4%,rgba(214,140,60,.13),transparent 60%)}}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{font-size:17px;-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;background:var(--glow),var(--bg);background-attachment:fixed;color:var(--text);
line-height:1.45;-webkit-font-smoothing:antialiased;
font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif}
::selection{background:var(--accent);color:var(--on-accent)}
a{color:inherit;text-decoration:none}
a:hover{color:var(--accent)}
:focus-visible{outline:3px solid var(--accent);outline-offset:3px;border-radius:8px}
main{max-width:880px;margin:0 auto;padding:5rem 2rem 6rem}
h1{font-family:var(--serif);font-size:3.25rem;font-weight:600;line-height:1;letter-spacing:-.02em;margin:0}
.summary{color:var(--muted);margin:.75rem 0 0;font-size:1.1rem}
.omni{position:relative;margin-top:2rem}
.omni input{width:100%;font:inherit;font-size:1.05rem;min-height:3.5rem;padding:.8rem 9rem .8rem 3.1rem;border-radius:16px;
border:0;background:var(--raised) no-repeat 1.1rem 50%/1.15rem;color:var(--text);box-shadow:var(--sheet);
background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%238e8e93' stroke-width='2.2' stroke-linecap='round'%3E%3Ccircle cx='10.5' cy='10.5' r='6.5'/%3E%3Cpath d='m20 20-4.6-4.6'/%3E%3C/svg%3E");
-webkit-appearance:none;appearance:none;transition:box-shadow .25s var(--ease)}
.omni input::placeholder{color:var(--muted);opacity:1}
.omni input::-webkit-search-cancel-button{display:none}
.omni input:focus{outline:none;box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 45%,transparent),var(--sheet)}
.omni .btn{position:absolute;right:.45rem;top:50%;transform:translateY(-50%);max-width:16rem;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap;display:block}
.omni .btn:active{transform:translateY(-50%) scale(.97)}
.btn{font:inherit;font-size:.9rem;font-weight:600;line-height:1.2;min-height:2.6rem;padding:.65rem 1.1rem;
border-radius:12px;border:0;cursor:pointer;background:var(--tint);color:var(--accent);
display:inline-flex;align-items:center;justify-content:center;transition:background-color .2s,transform .2s var(--ease)}
.btn:hover{background:var(--tint-hover);color:var(--accent)}
.btn:active{transform:scale(.97)}
.btn.primary{background:var(--accent);color:var(--on-accent)}
.btn.primary:hover{background:color-mix(in srgb,var(--accent) 86%,#000);color:var(--on-accent)}
form{margin:0}
section{margin-top:3.25rem}
h2{font-size:1.3rem;line-height:1.2;letter-spacing:-.015em;margin:0 0 .9rem .25rem;display:flex;align-items:baseline;gap:.5rem}
.count{color:var(--muted);font-weight:500}
h3{margin:0;font-size:1rem;line-height:1.3;letter-spacing:-.01em}
.meta{color:var(--muted);margin:.15rem 0 0;font-size:.85rem}
.actions{display:flex;flex-wrap:wrap;gap:.5rem;justify-content:flex-end}
.sheet{background:var(--raised);border-radius:18px;box-shadow:var(--sheet)}
.rows{list-style:none;margin:0;padding:.4rem}
.row{position:relative;display:grid;grid-template-columns:2.5rem 1fr auto;gap:1.1rem;align-items:center;
padding:.75rem .85rem;border-radius:12px;transition:background-color .2s}
.row:hover{background:var(--hover)}
.row+.row::before{content:"";position:absolute;top:0;left:4.45rem;right:.85rem;height:1px;background:var(--line)}
.row:hover::before,.row:hover+.row::before{opacity:0}
.cover{display:block;width:100%;height:auto;aspect-ratio:2/3;object-fit:cover;border-radius:4px;
box-shadow:0 1px 2px rgba(0,0,0,.18),0 3px 8px rgba(0,0,0,.12);background:var(--fill)}
.made{background:linear-gradient(160deg,hsl(var(--h) 42% 40%),hsl(var(--h) 46% 26%))}
.made *{display:none}
.empty{color:var(--muted);text-align:center;padding:2.5rem 1.5rem;margin:0}
.bar{margin-top:3.25rem;margin-bottom:1rem}
.tabs{display:inline-flex;gap:.2rem;padding:.25rem;border-radius:13px;background:var(--fill);max-width:100%}
[role="tab"]{font:inherit;font-size:.92rem;font-weight:600;white-space:nowrap;min-height:2.5rem;padding:.45rem 1.05rem;border:0;
border-radius:10px;background:transparent;color:var(--muted);cursor:pointer;display:flex;align-items:baseline;
justify-content:center;gap:.4rem;transition:background-color .25s var(--ease),color .25s var(--ease),box-shadow .25s var(--ease)}
[role="tab"]:hover{color:var(--text)}
[role="tab"][aria-selected="true"]{background:var(--raised);color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,.12),0 1px 1px rgba(0,0,0,.04)}
[role="tab"] .count{font-weight:500}
.panel{margin-top:0}
.panel-title{display:none}
.searching .panel-title{display:flex;margin-top:2.25rem}
.searching .bar{display:none}
.import{padding:1.75rem 1.75rem 2rem}
.import p{color:var(--muted);margin:0 0 1.25rem;max-width:40rem}
.import form{display:flex;flex-wrap:wrap;gap:1rem;align-items:center}
.import input{font:inherit;font-size:.9rem;color:var(--muted)}
.import input::file-selector-button{font:inherit;font-weight:600;min-height:2.6rem;padding:.6rem 1.05rem;margin-right:1rem;
border:0;border-radius:12px;background:var(--tint);color:var(--accent);cursor:pointer}
.message{margin-top:4rem}
.message .btn{margin-top:2rem}
@media (hover:hover) and (pointer:fine){
.panel .row .actions{opacity:0;transition:opacity .2s var(--ease)}
.panel .row:hover .actions,.panel .row:focus-within .actions{opacity:1}
}
@media (max-width:700px){
html{font-size:16px}
main{padding:2.75rem 1rem 4rem}
h1{font-size:2.6rem}
.omni input{padding-right:1.1rem}
.omni .btn{position:static;transform:none;margin-top:.6rem;width:100%;max-width:none}
.omni .btn:active{transform:scale(.98)}
.row{grid-template-columns:2.4rem 1fr;gap:.9rem;padding:.75rem .6rem}
.row+.row::before{left:3.9rem}
.row .actions{grid-column:2;justify-content:flex-start}
.tabs{display:grid;grid-template-columns:1fr 1fr;width:100%}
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


# Tabs switch the lists (the chosen tab survives reloads via the URL hash). The one top bar searches every
# list as you type; its Add button adds what you typed. Enter only adds when nothing matches, so a search
# can't add a book by accident.
PAGE_SCRIPT = """<script>
const tabs = [...document.querySelectorAll('[role="tab"]')];
const find = document.getElementById("find");
const addBtn = document.getElementById("add");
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
let matches = 0;
function search() {
  const text = find.value.trim(), q = text.toLowerCase();
  document.body.classList.toggle("searching", !!q);
  addBtn.hidden = !q;
  addBtn.textContent = q ? "Add “" + text + "”" : "Add";
  matches = 0;
  for (const r of document.querySelectorAll(".row")) {
    r.hidden = !r.children[1].textContent.toLowerCase().includes(q);
    if (q && !r.hidden) matches++;
  }
  if (!q) {
    for (const n of document.querySelectorAll(".now")) n.hidden = false;
    return show(current);
  }
  for (const p of document.querySelectorAll(".panel, .now")) {
    p.hidden = p.id === "panel-import" || ![...p.querySelectorAll(".row")].some(r => !r.hidden);
  }
}
find.addEventListener("input", search);
find.addEventListener("keydown", e => {
  if (e.key === "Escape") { find.value = ""; search(); }
  if (e.key === "Enter" && matches) e.preventDefault();
});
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
        '<header><h1>Tsundoku</h1>'
        '<form class="omni" method="post" action="/add" role="search">'
        '<input id="find" name="q" type="search" required autocomplete="off" placeholder="Search or add a book" '
        'aria-label="Search your books, or type a title and author to add one">'
        '<button class="btn primary" id="add" hidden>Add</button></form></header>'
    ]
    if lists["reading"]:
        parts.append('<section class="now"><h2>Reading now</h2>'
                     f'<ul class="rows sheet">{"".join(map(row, lists["reading"]))}</ul></section>')

    def rows_or(status, empty):
        rows = lists[status]
        return (f'<ul class="rows sheet">{"".join(map(row, rows))}</ul>' if rows
                else f'<p class="empty sheet">{empty}</p>')

    tab_list = [("to-read", count_heading("to-read", lists["to-read"]),
                 rows_or("to-read", "Nothing waiting. Post a book in Discord or add one above.")),
                ("finished", count_heading("finished", lists["finished"]),
                 rows_or("finished", "No finished books yet.")),
                ("dnf", count_heading("dnf", lists["dnf"]),
                 rows_or("dnf", "No books set aside.")),
                ("import", "Import",
                 '<div class="import sheet"><p>On Goodreads, open My Books, then Import and export, then Export '
                 'Library. Choose that file here. Goodreads wins: books already in your list take its shelf.</p>'
                 '<form method="post" action="/import" enctype="multipart/form-data">'
                 '<input type="file" name="file" accept=".csv" required aria-label="Goodreads export file">'
                 '<button class="btn primary">Import</button></form></div>')]
    tabs = "".join(f'<button type="button" role="tab" id="tab-{k}" data-tab="{k}" aria-controls="panel-{k}">'
                   f'{label}</button>' for k, label, _ in tab_list)
    parts.append(f'<div class="bar"><div class="tabs" role="tablist" aria-label="Lists">{tabs}</div></div>')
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
