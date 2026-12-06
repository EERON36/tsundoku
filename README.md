# Tsundoku

*Tsundoku: buying books and letting them pile up unread.*

A small self-hosted "want to read" list. Post a book in a Discord channel and it's saved. Finished books are logged in Goodreads, so this app only collects books to read next.

## What it does

- Collects books you want to read.
- Later: tells you when a series you've read gets a new book.

## Adding books

1. Post the title and author in a Discord reading channel, for example `Dune Frank Herbert`.
2. Or type them into a simple web page.
3. The app looks the book up and replies with the cover and "Saved". React with ❌ to undo.

## Each entry

- Title
- Author
- Date added
- Cover
- Status: to read, reading or finished

## Using the list

- Browse it on the web page.
- Click **Reading** when you start a book and **Finished** when you're done. Both open the book on Goodreads in a new tab, so you can mark it there. Goodreads has no public API, so this can't be automatic.

## Where it runs

One Docker container. It starts on an always-on Docker host, then moves to a Proxmox container once it works.

## Tech

- Python, with a Discord library and a small built-in web page
- SQLite, a single database file that is easy to back up

## Version 1 (smallest useful build)

- Discord channel intake
- Book lookup and saving
- ❌ reaction to undo
- Web page to view, add and archive

## Setup

### 1. Make the Discord bot

1. In the Discord Developer Portal, create an application, then open **Bot** and copy the token.
2. On the same page, turn on **Message Content Intent**.
3. Under **OAuth2 > URL Generator**, tick `bot`, then the permissions View Channels, Send Messages, Embed Links, Add Reactions and Read Message History. Open the link and add the bot to your server.
4. Create a `#reading` channel. Turn on Developer Mode in Discord, right-click the channel and copy its ID.

### 2. Run it

```sh
git clone https://github.com/EERON36/tsundoku.git
cd tsundoku
cp .env.example .env   # paste the token and channel ID
docker compose up -d --build
```

The web page is on port 8095. The list is stored in `./data/tsundoku.db`, so back up that folder.

The web page has no login. Keep it on your home network.

### Homepage dashboard (optional)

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

### Tests

```sh
pip install -r requirements.txt
python -m unittest
```

## New books in your series

Once a week, Tsundoku checks Hardcover for every series where you've finished or are reading a book. Each book after your highest book number gets one post in the reading channel, saying it's out now or when it's coming. React ➕ on the post to add it to your list. Box sets, collections and half-number novellas are skipped.

To turn it on, make a free account at hardcover.app, copy your API key from Settings, then run `./setup.sh` again and paste it.
