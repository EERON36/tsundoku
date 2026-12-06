# Design

Pinned by the owner: Apple's design philosophy (calm, content first, clear hierarchy, generous space), with larger text and controls for low vision. Desktop first, good on mobile.

## World
- The covers are the interface. Like a bookshop table, the page is mostly books; chrome stays quiet.
- Signature move: every book has a cover. Books without one get a typeset cover in a deep colour picked from the title, so the shelf never shows a gap.

## Type
- The platform's own UI face (SF Pro on Apple devices, Segoe UI on Windows): the Apple way, and the clearest face on each device.
- Base 20px. Large title 2.75rem bold, section titles 1.75rem semibold, tracking -0.02em on headings only.

## Colour
- Light: ground #fbfbfd, text #1d1d1f, secondary #5f5f66, accent #0066cc.
- Dark (follows the system): ground #000, raised #1c1c1e, text #f5f5f7, secondary #a1a1a6, accent #4da3ff.
- Accent marks actions only. Status is said in words, never colour alone.

## Components
- Buttons: at least 48px tall, 12px radius. Primary is filled accent; secondary is accent text on a light accent tint.
- Covers: 2:3, 8px radius, soft offset shadow; lift slightly on hover (the one motion).
- Finished and Did not finish fold away under a disclosure row with a drawn chevron.
- Focus: 3px accent ring with offset on every control.

## Layout
- Content width up to 1200px. Reading now: large horizontal cards. To read: a cover grid, about 5 across on desktop, 2 on a phone.
