"""Tsundoku: a want-to-read list fed from a Discord channel, with a small web page."""
import asyncio
import csv
import html
import io
import os
import re
import sqlite3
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

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Tsundoku</title>
<style>
body{{font:18px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem}}
li{{display:flex;gap:1rem;align-items:center;margin:.75rem 0}}
ul{{list-style:none;padding:0}} img{{width:48px;border-radius:4px}}
.t{{flex:1}} small{{color:#555}} input,button{{font:inherit;padding:.4rem .7rem}}
input[name=q]{{width:60%}} summary{{font-size:1.3rem;font-weight:bold;margin:1rem 0}}
</style></head><body>
<h1>Tsundoku</h1>
<form method="post" action="/add"><label for="q">Add a book (title and author)</label><br>
<input id="q" name="q" required autofocus> <button>Add</button></form>
<p><small>Reading, Finished and Did not finish also open the book on Goodreads in a new tab,
so you can mark it there.</small></p>
{sections}
<details><summary>Import from Goodreads</summary>
<form method="post" action="/import" enctype="multipart/form-data">
<p>On Goodreads, go to My Books, then Import and export, then Export Library. Choose that file here.
Goodreads wins: books already here get its shelf.</p>
<input type="file" name="file" accept=".csv" required aria-label="Goodreads export file">
<button>Import</button></form></details>
</body></html>"""

TITLES = {"reading": "Reading now", "to-read": "To read", "finished": "Finished", "dnf": "Did not finish"}
BUTTONS = {"to-read": [("reading", "Reading"), ("finished", "Finished")],
           "reading": [("finished", "Finished"), ("dnf", "Did not finish"), ("to-read", "Back to list")],
           "finished": [("to-read", "Restore")],
           "dnf": [("to-read", "Restore")]}


def button(b, status, label):
    # Goodreads opens in a new tab; this tab reloads to show the move.
    extra = ' target="_blank" onsubmit="setTimeout(()=>location.reload(),300)"' if status != "to-read" else ""
    return (f'<form method="post" action="/books/{b["id"]}/{status}"{extra}>'
            f'<button>{label}</button></form>')


def book_li(b):
    e = html.escape
    title = e(b["title"])
    link = b["link"] or (goodreads_url(b) if b["goodreads_id"] else None)
    if link:
        title = f'<a href="{e(link)}">{title}</a>'
    src = f"/covers/{b['id']}.jpg" if os.path.exists(cover_path(b["id"])) else b["cover"]
    cover = f'<img src="{e(src)}" alt="" loading="lazy">' if src else ""
    series = f' · {e(b["series"])} #{e(b["series_no"])}' if b["series"] else ""
    buttons = "".join(button(b, s, label) for s, label in BUTTONS[b["status"]])
    return (f'<li>{cover}<span class="t">{title}<br><small>{e(b["author"])}{series} · added '
            f'{e(b["added"])}</small></span>{buttons}</li>')


def section(status, rows):
    heading = f"{TITLES[status]} ({len(rows)})"
    items = f'<ul>{"".join(map(book_li, rows))}</ul>'
    if status == "reading":
        return f"<h2>{heading}</h2>{items}" if rows else ""
    if status == "to-read":
        return f"<h2>{heading}</h2>{items}"
    return f"<details><summary>{heading}</summary>{items}</details>"


async def index(_):
    sections = "".join(section(s, list_books(s)) for s in STATUSES)
    return web.Response(content_type="text/html", text=PAGE.format(sections=sections))


async def add(request):
    text = (await request.post()).get("q", "").strip()
    if text:
        add_book(await lookup(text[:200]))
        start_caching()
    raise web.HTTPSeeOther("/")


async def change_status(request):
    status = request.match_info["status"]
    row = set_status(int(request.match_info["id"]), status)
    raise web.HTTPSeeOther(goodreads_url(row) if row and status != "to-read" else "/")


async def import_page(request):
    f = (await request.post()).get("file")
    try:
        if not hasattr(f, "file"):
            raise ValueError("No file was chosen.")
        added, updated = import_goodreads(f.file.read().decode("utf-8-sig"))
        msg = f"Imported {added} new books and updated {updated}. Covers will load over the next few minutes."
        start_caching()
    except (ValueError, KeyError, UnicodeDecodeError) as err:
        msg = f"Import failed: {err}"
    return web.Response(content_type="text/html", text=(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Tsundoku import</title>'
        f'<body style="font:18px system-ui;margin:2rem"><p>{html.escape(msg)}</p>'
        f'<p><a href="/">Back to the list</a></p></body></html>'))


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
