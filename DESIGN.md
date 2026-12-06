# Design

Pinned by the owner: Apple's design philosophy (calm, clear hierarchy, quiet chrome), as a compact, easy-to-scan list. Desktop first, good on mobile. The owner has low vision but found 20px text and big covers too much: keep text moderate and controls clear.

## World
- A tidy list, like a well-kept reading log. Many books visible at once; nothing decorative.
- Every section uses the same row: small cover, bold title, author and series below, actions on the right.
- Books without a cover get a small colour tile picked from the title, so rows stay aligned.

## Type
- The platform's own UI face (SF Pro on Apple devices, Segoe UI on Windows).
- Base 17px (16px on phones). Large title 2.75rem bold, section titles 1.75rem semibold, tracking -0.02em on headings only.

## Colour
- Light: ground #fbfbfd, text #1d1d1f, secondary #5f5f66, accent #0066cc.
- Dark (follows the system): ground #000, raised #1c1c1e, text #f5f5f7, secondary #a1a1a6, accent #4da3ff.
- Accent marks actions only; rows get a faint accent tint on hover. Status is said in words, never colour alone.

## Components
- Buttons: about 44px tall, 12px radius. Primary is filled accent; secondary is accent text on a light accent tint.
- Tabs, as an Apple-style segmented control: To read, Finished, Did not finish, Import. The chosen tab stays after a reload. Two by two on phones.
- Find a book: sits beside the tabs and searches every list at once, showing each list with matches under its own heading.
- Focus: 3px accent ring with offset on every control.

## Layout
- Content width up to 1200px. Reading now stays on top; the tabs and Find a book sit below it.
- On phones the actions drop below the title, still left-aligned with it.
