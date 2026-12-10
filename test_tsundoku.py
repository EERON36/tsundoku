import datetime
"""Run with: python -m unittest"""
import io
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
import tsundoku as t  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from PIL import Image  # noqa: E402

FAKE = {"title": "Dune <script>", "author": "Frank Herbert", "cover": None, "link": None}


async def fake_lookup(text):
    return dict(FAKE)


class TsundokuTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if os.path.exists(t.DB_PATH):
            os.remove(t.DB_PATH)
        t.init_db()
        self.web = TestClient(TestServer(t.make_app()))
        await self.web.start_server()

    async def asyncTearDown(self):
        await self.web.close()

    async def test_add_archive_restore(self):
        with patch.object(t, "lookup", fake_lookup):
            await self.web.post("/add", data={"q": "dune herbert"})
        page = await (await self.web.get("/")).text()
        self.assertIn('To read <span class="count">1</span>', page)
        self.assertIn("Dune &lt;script&gt;", page)  # escaped
        self.assertNotIn("Dune <script>", page)

        book_id = t.list_books("to-read")[0]["id"]
        for status in ("reading", "finished"):
            r = await self.web.post(f"/books/{book_id}/{status}", allow_redirects=False)
            self.assertTrue(r.headers["Location"].startswith("https://www.goodreads.com/search?q=Dune"))
            self.assertEqual([b["id"] for b in t.list_books(status)], [book_id])
            self.assertEqual(t.list_books("to-read"), [])
        self.assertIn('Finished <span class="count">1</span>', await (await self.web.get("/")).text())

        r = await self.web.post(f"/books/{book_id}/to-read", allow_redirects=False)
        self.assertEqual(r.headers["Location"], "/")
        self.assertEqual(len(t.list_books("to-read")), 1)
        self.assertEqual((await self.web.post(f"/books/{book_id}/bogus")).status, 404)

    async def test_upgrade_from_older_databases(self):
        base = ("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL "
                "DEFAULT '', cover TEXT, link TEXT, added TEXT NOT NULL DEFAULT (date('now')), "
                "archived INTEGER NOT NULL DEFAULT 0, msg_id INTEGER, reply_id INTEGER")
        for extra, rows in [("", [("Old", 0, None), ("Done", 1, None)]),
                            (", reading INTEGER NOT NULL DEFAULT 0", [("Now", 0, 1), ("Done", 1, 0)])]:
            os.remove(t.DB_PATH)
            with t.db() as con:
                con.execute(base + extra + ")")
                for title, archived, reading in rows:
                    if extra:
                        con.execute("INSERT INTO books (title, archived, reading) VALUES (?, ?, ?)",
                                    (title, archived, reading))
                    else:
                        con.execute("INSERT INTO books (title, archived) VALUES (?, ?)", (title, archived))
            t.init_db()
            t.init_db()  # running twice must be safe
            self.assertEqual([b["title"] for b in t.list_books("finished")], ["Done"])
            first = "Now" if extra else "Old"
            self.assertEqual([b["title"] for b in t.list_books("reading" if extra else "to-read")], [first])

    async def test_goodreads_import(self):
        t.add_book({"title": "Empire of silence", "author": "", "cover": "keep.jpg", "link": None})
        csv_text = (
            "Book Id,Title,Author,ISBN13,Date Added,Exclusive Shelf\n"
            '36454667,"Empire of Silence (The Sun Eater, #1)",Christopher Ruocchio,"=""9780756413026""",2025/10/24,to-read\n'
            '237735252,Kiosk Kingdom (Discount Dan\'s Backroom Bargains #3),James A.  Hunter,"=""""",2026/08/08,read\n'
            "35747076,Accelerate,Nicole Forsgren,,2026/10/15,did-not-finish\n"
            "1,Some Book,Someone,,2026/01/01,some-custom-shelf\n"
        )
        self.assertEqual(t.import_goodreads(csv_text), (2, 1))
        self.assertEqual(t.import_goodreads(csv_text), (0, 3))  # re-import adds no duplicates

        empire = t.list_books("to-read")[0]
        self.assertEqual((empire["title"], empire["series"], empire["series_no"], empire["cover"]),
                         ("Empire of Silence", "The Sun Eater", "1", "keep.jpg"))
        kiosk = t.list_books("finished")[0]
        self.assertEqual((kiosk["series"], kiosk["series_no"], kiosk["author"], kiosk["added"], kiosk["cover"]),
                         ("Discount Dan's Backroom Bargains", "3", "James A. Hunter", "2026-08-08", None))
        self.assertEqual(t.goodreads_url(kiosk), "https://www.goodreads.com/book/show/237735252")
        self.assertEqual(t.list_books("dnf")[0]["title"], "Accelerate")

        page = await (await self.web.get("/")).text()
        self.assertIn('Did not finish <span class="count">1</span>', page)
        self.assertIn("The Sun Eater #1", page)

    async def test_import_upload(self):
        csv_text = "Book Id,Title,Author,ISBN13,Date Added,Exclusive Shelf\n5,Dune,Frank Herbert,,2025/01/01,read\n"
        r = await self.web.post("/import", data={"file": io.BytesIO(csv_text.encode())})
        self.assertIn("Imported 1 new books", await r.text())
        r = await self.web.post("/import", data={"file": io.BytesIO(b"name,age\nx,1\n")})
        self.assertIn("Import failed", await r.text())
        self.assertEqual(t.parse_title("Quiet: The Power (Penguin Great Ideas)"),
                         ("Quiet: The Power (Penguin Great Ideas)", None, None))

    async def test_cover_cache(self):
        class FakeResponse:
            def __init__(self, data): self.status, self.data = 200, data
            async def read(self): return self.data
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass

        big = io.BytesIO()
        Image.effect_noise((1600, 2400), 60).save(big, "JPEG")  # like Hardcover's full-size pictures

        class FakeSession:
            def get(self, url): return FakeResponse(big.getvalue() if "real" in url else b"GIF89a")

        real = t.add_book({**FAKE, "cover": "https://example.test/real.jpg"}, msg_id=10)
        blank = t.add_book({**FAKE, "cover": "https://example.test/blank.jpg"})
        self.assertEqual(await t.fetch_cover(FakeSession(), real, "https://example.test/real.jpg"),
                         t.cover_path(real))
        self.assertIsNone(await t.fetch_cover(FakeSession(), blank, "https://example.test/blank.jpg"))

        page = await (await self.web.get("/")).text()
        self.assertIn(f'src="/covers/{real}.jpg"', page)
        async with self.web.get(f"/covers/{real}.jpg") as r:
            self.assertEqual(Image.open(io.BytesIO(await r.read())).size, (200, 300))  # shrunk, same shape
        with t.db() as con:  # a blank cover is forgotten, so it isn't fetched again
            self.assertIsNone(con.execute("SELECT cover FROM books WHERE id = ?", (blank,)).fetchone()[0])

        t.remove_by_message(10)  # undo deletes the cached cover too
        self.assertFalse(os.path.exists(t.cover_path(real)))

    async def test_series_check(self):
        def book(title, series, no, status):
            with t.db() as con:
                con.execute("INSERT INTO books (title, author, series, series_no, status) VALUES (?, ?, ?, ?, ?)",
                            (title, "Pierce Brown", series, no, status))
        book("Red Rising", "Red Rising Saga", "1", "finished")
        book("Light Bringer", "Red Rising Saga", "6", "finished")
        book("Unsouled", "Cradle", "1", "to-read")  # never read from: not checked
        book("Empire", "Sun Eater", "1", "finished")  # next book has no date yet: not posted

        hardcover = {"Red Rising Saga": [
            {"author": {"name": "Someone Else"}, "book_series": [{"position": 7, "book": {"title": "Wrong"}}]},
            {"author": {"name": "Pierce Brown"}, "book_series": [
                {"position": 6, "book": {"title": "Light Bringer", "release_date": "2023-07-25"}},
                {"position": 6.5, "book": {"title": "A Novella", "release_date": "2025-01-01"}},
                {"position": 7, "book": {"title": "Красный бог", "release_date": "2027-03-02"}},
                {"position": 7, "featured": True, "book": {"title": "Red God", "release_date": "2027-03-02"}},
                {"position": 8, "featured": True, "book": {"title": "Book 8", "release_date": "2028-01-01"}},
            ]}],
            "Cradle": [{"author": {"name": "Will Wight"}, "book_series": [  # never read from: not asked
                {"position": 2, "featured": True, "book": {"title": "Soulsmith", "release_date": "2016-01-01"}}]}],
            "Sun Eater": [{"author": {"name": "Pierce Brown"}, "book_series": [
                {"position": 2, "featured": True, "book": {"title": "Untitled", "release_date": None}},
            ]}]}
        asked, posts = [], []

        async def fetch(name):
            asked.append(name)
            return hardcover.get(name, [])

        async def post(series, author, b):
            posts.append((series, b["position"], b["title"], b["released"]))
            return 1000 + len(posts)

        self.assertEqual(await t.check_series(fetch, post, today="2026-12-06"), 1)
        self.assertEqual(asked, ["Red Rising Saga", "Sun Eater"])
        self.assertEqual(posts, [("Red Rising Saga", 7, "Red God", False)])

        self.assertEqual(await t.check_series(fetch, post, today="2026-12-13"), 0)  # no repeat
        self.assertEqual(await t.check_series(fetch, post, today="2027-03-02"), 1)  # out now: one more post
        self.assertEqual(posts[-1], ("Red Rising Saga", 7, "Red God", True))
        self.assertEqual(await t.check_series(fetch, post, today="2027-03-09"), 0)

    async def test_hardcover_covers_and_audiobooks(self):
        hits = [{"document": {"author_names": ["Der-shing Helmer"], "image": {"url": "wrong.jpg"}, "has_audiobook": False}},
                {"document": {"author_names": ["J.M. Clarke"], "image": {"url": "mof2.jpg"}, "has_audiobook": True}}]
        self.assertEqual(t.pick_hit(hits, "J. M. Clarke"), ("mof2.jpg", True))
        self.assertIsNone(t.pick_hit(hits, "Someone Else"))

        bare = t.add_book({**FAKE, "title": "Mark of the Fool 2"})
        kept = t.add_book({**FAKE, "cover": "https://example.test/own.jpg"})
        asked = []

        async def find(title, author):
            asked.append(title)
            return ("https://example.test/hc.jpg", True) if title == "Mark of the Fool 2" else None
        await t.enrich(find)
        await t.enrich(find)  # each book is asked about once
        self.assertEqual(len(asked), 2)
        with t.db() as con:
            got = {r["id"]: (r["cover"], r["audiobook"]) for r in con.execute("SELECT * FROM books")}
        self.assertEqual(got[bare], ("https://example.test/hc.jpg", 1))
        self.assertEqual(got[kept], ("https://example.test/own.jpg", 0))  # an existing cover is kept
        self.assertIn('Mark of the Fool 2 <span class="tag">Audiobook</span>', await (await self.web.get("/")).text())

    def test_audiobook_match(self):
        hit = lambda name, artist: {"collectionName": name, "artistName": artist}
        self.assertTrue(t.audiobook_match(hit("James: A Novel (Unabridged)", "Percival Everett"), "James", "Percival L. Everett"))
        self.assertTrue(t.audiobook_match(hit("Shogun", "James Clavell"), "Shōgun", "James Clavell"))
        self.assertTrue(t.audiobook_match(hit("Algorithms to Live By", "Brian Christian"),
                                          "Algorithms to Live By", "Brian Christian, Tom Griffiths"))
        self.assertFalse(t.audiobook_match(hit("Summary of James Clear's Atomic Habits", "Swift Reads"), "Atomic Habits", "James Clear"))
        self.assertFalse(t.audiobook_match(hit("Barren", "Peter V. Brett"), "The Painted Man", "Peter V. Brett"))
        self.assertTrue(t.audiobook_match(hit("Extreme Ownership", "Jocko Willink & Leif Babin"),
                                          "Extreme Ownership: How U.S. Navy SEALs Lead and Win", "Jocko Willink"))
        self.assertTrue(t.audiobook_match(hit("Assassin\u2019s Apprentice", "Robin Hobb"), "Assassin's Apprentice", "Robin Hobb"))

    async def test_api(self):
        t.add_book(FAKE)
        data = await (await self.web.get("/api/books")).json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["latest"], FAKE["title"])

    async def test_discord_commands_and_year(self):
        for title in ("Mark of the Fool 2", "Mark of the Fool 3", "Dune"):
            t.add_book({"title": title, "author": "A", "cover": None, "link": None})
        t.set_status(t.find_book("fool 2")["id"], "finished")
        self.assertEqual(t.find_book("fool 2")["title"], "Mark of the Fool 2")
        self.assertIsNone(t.find_book("fool 4"))  # never the wrong number
        self.assertEqual(t.find_book("mark of the fool")["title"], "Mark of the Fool 3")  # unread beats finished
        self.assertEqual(t.find_book("dnue")["title"], "Dune")  # typo

        self.assertIn("Started: **Mark of the Fool 3**", await t.command("!start fool 3"))
        self.assertIn("Finished: **Mark of the Fool 3**\nMark it on Goodreads", await t.command("!finish fool 3"))
        self.assertIn("Couldn't find", await t.command("!dnf nothing like it"))
        self.assertIn("!finish book", await t.command("!huh"))
        year = datetime.date.today().year
        self.assertEqual(await t.command("!year"), f"You finished 2 books in {year}.")
        self.assertIn(f"You finished 2 books in {year}.", await (await self.web.get("/")).text())
        with patch.object(t, "lookup", fake_lookup), patch.object(t, "start_caching", lambda: None):
            self.assertIn("Started:", await t.command("!start a brand new book"))  # added when missing
        self.assertEqual(len(t.list_books("reading")), 1)

    async def test_undo_by_post_or_reply(self):
        a = t.add_book(FAKE, msg_id=111)
        t.set_reply(a, 222)
        t.add_book(FAKE, msg_id=333)
        self.assertEqual(t.remove_by_message(222)["id"], a)  # reaction on the bot's reply
        self.assertIsNotNone(t.remove_by_message(333))       # reaction on the user's post
        self.assertIsNone(t.remove_by_message(999))
        self.assertEqual(t.list_books("to-read"), [])


class CandidatesTest(unittest.TestCase):
    def test_leave_one_out(self):
        self.assertEqual(list(t.candidates("dune herbet")), ["dune herbet"])  # too short to drop words
        c = list(t.candidates("dune frank herbet"))
        self.assertEqual(c[0], "dune frank herbet")
        self.assertIn("dune frank", c)
        self.assertEqual(len(c), 4)

    def test_looks_like(self):
        self.assertTrue(t.looks_like("Project Hail Mary", "projct hail mary andy weir"))  # typo still matches
        self.assertTrue(t.looks_like("Mistborn: The Final Empire", "mistborn brandon sanderson"))
        self.assertTrue(t.looks_like("Blood over Bright Haven", "Blood Over Bright Haven M. L. Wang"))
        self.assertFalse(t.looks_like("Fool Moon", "Mark of the Fool 3"))
        self.assertFalse(t.looks_like("Mark of the Fool", "Mark of the Fool 3"))
        self.assertTrue(t.looks_like("Mark of the Fool 3", "Mark of the Fool 3"))
        self.assertFalse(t.looks_like("The Conspirators Hierarchy", "Mark of the Fool 3 J.M. Clarke"))

    def test_initials_get_spaces(self):
        self.assertEqual(next(t.candidates("Blood Over Bright Haven M.L. Wang")), "Blood Over Bright Haven M. L. Wang")
        self.assertEqual(next(t.candidates("The Hobbit J.R.R. Tolkien")), "The Hobbit J. R. R. Tolkien")
        self.assertEqual(next(t.candidates("Mr. Penumbra's Bookstore")), "Mr. Penumbra's Bookstore")  # not initials


if __name__ == "__main__":
    unittest.main()
