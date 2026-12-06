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
- Archived (yes or no)

## Using the list

- Browse it on the web page.
- Archive a book when you finish it.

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

## Version 2

- Import the Goodreads export file (titles include the series name and number).
- Weekly check of a book database such as Hardcover for new books in those series.
- Post new releases to the reading channel, with a button to add them to the list.
