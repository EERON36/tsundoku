# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
One person, the owner of a homelab, collecting books they want to read. They have low vision and read with a screen magnifier or zoomed browser, so large text and large, clearly labelled controls matter more than density.

## Product Purpose
Tsundoku keeps one "want to read" list. Books arrive from a Discord channel post or the web page, get a cover and author from Open Library, and move through to read, reading, finished or did not finish. Success: adding a book takes one post, and picking the next book is a glance.

## Positioning
Goodreads stays the record of what was read. Tsundoku is the fast inbox and shelf in front of it: Discord intake, a self-hosted page, and buttons that hand off to the right Goodreads page at the moment a status changes.

## Operating Context
- Runs in one Docker container on a home server; the page is reached on the home network and linked from a Homepage dashboard.
- Used on a desktop browser first, sometimes on a phone.
- Goodreads has no public API, so status changes there are made by hand in the tab Tsundoku opens.

## Capabilities and Constraints
- Server-rendered HTML from a single Python file; no front-end framework or build step.
- No login: home network only.
- Covers come from Open Library and are cached locally; many imported books have no cover.
- Goodreads export import; series name and number parsed from titles.

## Accessibility & Inclusion
- Large base text and large tap targets for a low-vision user.
- Visible keyboard focus, strong contrast in light and dark modes.
- Never rely on colour or position alone to carry meaning.
