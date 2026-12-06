# Design

Pinned by the owner: Apple's design philosophy, as clutter-free and premium as possible, in the spirit of Things 3, Apple Books and Linear. A compact, easy-to-scan list. Desktop first; it still works on a phone. Small, desktop-app text sizes, so anyone can use it, with clear controls.

## World
- A quiet desktop app: a sidebar with the serif wordmark and the lists, and a main column with one search bar, Reading now on a raised sheet, then the chosen list as a flat, hairline-divided list.
- Every list uses the same row: small book-like cover, bold title with an Audiobook label when one exists, author and series below, actions on the right.
- Books without a cover get a small colour tile picked from the title, so rows stay aligned.
- No explanatory copy on the page; the controls name their own actions.

## Type
- Wordmark: a book serif (New York on Apple devices, Iowan Old Style, Charter, Cambria or Georgia elsewhere), 1.85rem semibold.
- Everything else: the platform's UI face (SF Pro, Segoe UI). Base 13px, like a desktop app; every size is in rem, so this one number scales the page.

## Colour and surface
- Light: off-white ground #fafaf8; white sheet for Reading now; text #1d1d1f; secondary #6e6e73; accent #0066cc.
- Dark (follows the system): ground #0f0f11; sheet #1a1a1d; text #f2f2f4; secondary #9a9aa0; accent #5aa9ff.
- Sheets: 12px radius, soft shadow only. Inset hairline dividers between rows, like iOS lists.
- Accent marks actions only. Status is said in words, never colour alone.

## Components
- Search or add: one bar with a drawn magnifier. It filters every list as you type; an "Add" button holding the typed text appears when there is text. Enter only adds when nothing matches; Escape clears.
- Lists: a vertical sidebar list (To read, Finished, Did not finish, then Import set apart) with counts on the right, like a Mac sidebar. Arrow keys move between them; the chosen one survives a reload.
- Row actions: always visible in Reading now and on touch screens; on desktop lists they appear when you point at or tab into a row.
- Buttons: about 26px tall, 7px radius. Primary is filled accent; secondary is accent text on a light accent tint.
- Focus: 2px accent ring on every control.

## Layout
- Up to 1100px wide: a 13rem sticky sidebar and the main column. Below 760px the sidebar stacks on top.
