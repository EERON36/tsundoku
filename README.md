<p align="center">
  <img src="assets/avatar.png" width="96" alt="">
</p>

<h1 align="center">Tsundoku</h1>

<p align="center">
  <em>積ん読: buying books and letting them pile up unread.</em><br>
  A small, self-hosted want-to-read list. Post a book in Discord, and it's saved with its cover.
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-dark.png">
    <img src="docs/screenshot-light.png" alt="The Tsundoku page: a sidebar with To read, Finished and Did not finish, a search bar, a Reading now card, and a list of books with covers and Audiobook labels." width="900">
  </picture>
</p>

## What it does

- **Collects books from Discord.** Post `Dune Frank Herbert` in your reading channel. The bot finds the book, saves it and replies with the cover. React ❌ to undo.
- **Shows a clean web page.** One bar searches your books or adds a new one. Books move between To read, Reading, Finished and Did not finish.
- **Keeps Goodreads in charge.** Import your Goodreads library once. After that, the Reading and Finished buttons open the book on Goodreads, so you can mark it there too. Goodreads has no public API, so this part stays manual.
- **Tells you when a series continues.** Once a week, it checks every series you've read from. When the next book is announced or comes out, it posts in Discord. React ➕ to add it.
- **Marks audiobooks.** Books with an audiobook get a small label. Typing "audiobook" in the search bar shows only those.

## Quick start

You need Docker and a Discord bot (see below).

```sh
git clone https://github.com/EERON36/tsundoku.git
cd tsundoku
./setup.sh
```

`setup.sh` asks for the bot token, the channel and an optional Hardcover key. Then it starts the container. To change a setting later, run it again; press Enter to keep a value.

The page runs on port 8095. Everything is stored in `./data`, so that is the folder to back up.

The page has no login. Keep it on your home network.

## Make the Discord bot

1. In the [Discord Developer Portal](https://discord.com/developers/applications), create an application. Open **Bot** and copy the token.
2. On the same page, turn on **Message Content Intent**.
3. Under **OAuth2**, then **URL Generator**, tick `bot`. Then tick View Channels, Send Messages, Embed Links, Attach Files, Add Reactions and Read Message History. Open the link to add the bot to your server.
4. Make a reading channel. Turn on Developer Mode in Discord, right-click the channel and copy its ID.

## Series alerts (optional)

These use [Hardcover](https://hardcover.app), a free book database with an API.

1. Make a free account, then copy your API key from **Settings**, then **API**.
2. Run `./setup.sh` again and paste the key.

With a key, Tsundoku also fills in covers that Open Library doesn't have, which is common for Kindle and self-published books.

## Homepage dashboard (optional)

For [Homepage](https://gethomepage.dev), this widget shows the size of your pile:

```yaml
- Tsundoku:
    href: http://<host>:8095
    widget:
      type: customapi
      url: http://<host>:8095/api/books
      mappings:
        - field: count
          label: To read
        - field: latest
          label: Latest
        - field: reading
          label: Reading
```

## How it's built

- One Python file, [tsundoku.py](tsundoku.py): a [discord.py](https://discordpy.readthedocs.io) bot and an [aiohttp](https://docs.aiohttp.org) web page in the same process.
- SQLite for storage. Old databases are upgraded on startup.
- [Open Library](https://openlibrary.org/developers/api) for lookups and covers. It needs no key, and it tolerates typos by retrying with one word left out at a time.
- [Hardcover](https://docs.hardcover.app/api/getting-started/)'s GraphQL API for series and missing covers.
- Apple's free [iTunes Search API](https://performance-partners.apple.com/search-api) for audiobooks. It needs no key and checks the UK store, then the US one.
- Covers are shrunk to 300 px and served locally, so the page loads fast.
- Server-rendered HTML with a little plain JavaScript. There is no build step. It follows your system's light or dark mode.

Run the tests:

```sh
pip install -r requirements.txt
python -m unittest
```

## Made with Claude Code

This project was built by talking it through with [Claude Code](https://claude.com/claude-code): the plan, the code, the design, the tests and the deploys. The commits show how it grew, one pull request at a time.
