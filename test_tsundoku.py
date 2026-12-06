"""Run with: python -m unittest"""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
import tsundoku as t  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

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
        self.assertIn("To read (1)", page)
        self.assertIn("Dune &lt;script&gt;", page)  # escaped
        self.assertNotIn("<script>", page)

        book_id = t.list_books(False)[0]["id"]
        await self.web.post(f"/books/{book_id}/archive")
        self.assertEqual(len(t.list_books(False)), 0)
        self.assertEqual(len(t.list_books(True)), 1)
        await self.web.post(f"/books/{book_id}/archive")
        self.assertEqual(len(t.list_books(False)), 1)

    async def test_api(self):
        t.add_book(FAKE)
        data = await (await self.web.get("/api/books")).json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["latest"], FAKE["title"])

    async def test_undo_by_post_or_reply(self):
        a = t.add_book(FAKE, msg_id=111)
        t.set_reply(a, 222)
        t.add_book(FAKE, msg_id=333)
        self.assertEqual(t.remove_by_message(222)["id"], a)  # reaction on the bot's reply
        self.assertIsNotNone(t.remove_by_message(333))       # reaction on the user's post
        self.assertIsNone(t.remove_by_message(999))
        self.assertEqual(t.list_books(False), [])


class CandidatesTest(unittest.TestCase):
    def test_leave_one_out(self):
        self.assertEqual(list(t.candidates("dune herbet")), ["dune herbet"])  # too short to drop words
        c = list(t.candidates("dune frank herbet"))
        self.assertEqual(c[0], "dune frank herbet")
        self.assertIn("dune frank", c)
        self.assertEqual(len(c), 4)


if __name__ == "__main__":
    unittest.main()
