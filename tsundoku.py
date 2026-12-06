"""Tsundoku: a want-to-read list fed from a Discord channel, with a small web page."""
import asyncio
import html
import os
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


def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            cover TEXT,
            link TEXT,
            added TEXT NOT NULL DEFAULT (date('now')),
            archived INTEGER NOT NULL DEFAULT 0,
            msg_id INTEGER,
            reply_id INTEGER,
            reading INTEGER NOT NULL DEFAULT 0)""")
        cols = {r["name"] for r in con.execute("PRAGMA table_info(books)")}
        if "reading" not in cols:  # databases made before the Reading state existed
            con.execute("ALTER TABLE books ADD COLUMN reading INTEGER NOT NULL DEFAULT 0")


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
        return row


STATES = {"to-read": (0, 0), "reading": (1, 0), "finished": (0, 1)}  # (reading, archived)


def set_status(book_id, status):
    reading, archived = STATES[status]
    with db() as con:
        con.execute("UPDATE books SET reading = ?, archived = ? WHERE id = ?",
                    (reading, archived, book_id))
        return con.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()


def list_books(status):
    reading, archived = STATES[status]
    with db() as con:
        return con.execute("SELECT * FROM books WHERE reading = ? AND archived = ? ORDER BY id DESC",
                           (reading, archived)).fetchall()


def goodreads_url(b):
    # shortcut: a Goodreads search, since Open Library rarely knows the Goodreads book ID.
    return "https://www.goodreads.com/search?q=" + quote_plus(f"{b['title']} {b['author']}")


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
    book = await lookup(msg.content.strip())
    book_id = add_book(book, msg.id)
    note = "Saved." if book["found"] else "Couldn't find it, so I saved it as you typed it."
    embed = discord.Embed(title=book["title"], url=book["link"],
                          description=f"{book['author']}\n\n{note} React {UNDO} to undo.")
    if book["cover"]:
        embed.set_thumbnail(url=book["cover"])
    reply = await msg.reply(embed=embed, mention_author=False)
    set_reply(book_id, reply.id)
    await reply.add_reaction(UNDO)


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
input[name=q]{{width:60%}}
</style></head><body>
<h1>Tsundoku</h1>
<form method="post" action="/add"><label for="q">Add a book (title and author)</label><br>
<input id="q" name="q" required autofocus> <button>Add</button></form>
<p><small>Reading and Finished also open the book on Goodreads in a new tab, so you can mark it there.</small></p>
{reading}<h2>To read ({count})</h2><ul>{todo}</ul>
<details><summary>Finished ({acount})</summary><ul>{done}</ul></details>
</body></html>"""


BUTTONS = {"to-read": [("reading", "Reading"), ("finished", "Finished")],
           "reading": [("finished", "Finished"), ("to-read", "Back to list")],
           "finished": [("to-read", "Restore")]}


def button(b, status, label):
    # Goodreads opens in a new tab; this tab reloads to show the move.
    extra = ' target="_blank" onsubmit="setTimeout(()=>location.reload(),300)"' if status != "to-read" else ""
    return (f'<form method="post" action="/books/{b["id"]}/{status}"{extra}>'
            f'<button>{label}</button></form>')


def book_li(b, state):
    e = html.escape
    title = e(b["title"])
    if b["link"]:
        title = f'<a href="{e(b["link"])}">{title}</a>'
    cover = f'<img src="{e(b["cover"])}" alt="">' if b["cover"] else ""
    buttons = "".join(button(b, s, label) for s, label in BUTTONS[state])
    return (f'<li>{cover}<span class="t">{title}<br><small>{e(b["author"])} · added {e(b["added"])}'
            f'</small></span>{buttons}</li>')


async def index(_):
    lists = {s: list_books(s) for s in STATES}
    items = {s: "".join(book_li(b, s) for b in rows) for s, rows in lists.items()}
    reading = f'<h2>Reading now</h2><ul>{items["reading"]}</ul>' if lists["reading"] else ""
    return web.Response(content_type="text/html", text=PAGE.format(
        reading=reading, count=len(lists["to-read"]), acount=len(lists["finished"]),
        todo=items["to-read"], done=items["finished"]))


async def add(request):
    text = (await request.post()).get("q", "").strip()
    if text:
        add_book(await lookup(text[:200]))
    raise web.HTTPSeeOther("/")


async def change_status(request):
    status = request.match_info["status"]
    row = set_status(int(request.match_info["id"]), status)
    raise web.HTTPSeeOther(goodreads_url(row) if row and status != "to-read" else "/")


async def api_books(_):
    """JSON for the Homepage dashboard's custom API widget."""
    todo, reading = list_books("to-read"), list_books("reading")
    return web.json_response({"count": len(todo),
                              "latest": todo[0]["title"] if todo else None,
                              "reading": reading[0]["title"] if reading else None,
                              "books": [dict(b) for b in todo]})


def make_app():
    # shortcut: no login, so keep it on the home network only; add auth before exposing it.
    app = web.Application()
    app.add_routes([web.get("/", index), web.post("/add", add),
                    web.post(r"/books/{id:\d+}/{status:to-read|reading|finished}", change_status),
                    web.get("/api/books", api_books)])
    return app


async def main():
    init_db()
    runner = web.AppRunner(make_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    print(f"Web page on port {PORT}")
    if TOKEN:
        discord.utils.setup_logging()  # show connection errors in docker logs
        await client.start(TOKEN)
    else:
        print("No DISCORD_TOKEN set, running the web page only.")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
