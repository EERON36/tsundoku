# Design

Pinned by the owner: Apple's design philosophy, as clutter-free and premium as possible, in the spirit of Things 3, Apple Books and Linear. A compact, easy-to-scan list. Desktop first; it still works on a phone. Regular text sizes, so anyone can use it, with clear controls.

## World
- One quiet surface: a serif wordmark, one search bar, then the lists on soft rounded sheets.
- Every list uses the same row: small book-like cover, bold title, author and series below, actions on the right.
- Books without a cover get a small colour tile picked from the title, so rows stay aligned.
- No explanatory copy on the page; the controls name their own actions.

## Type
- Wordmark: a book serif (New York on Apple devices, Iowan Old Style, Charter, Cambria or Georgia elsewhere), 3.25rem semibold.
- Everything else: the platform's UI face (SF Pro, Segoe UI). Base 15px; every size is in rem, so this one number scales the page.

## Colour and surface
- Light: warm paper ground #f4f3ef with two soft glows (blue top left, amber top right); white sheets; text #1d1d1f; secondary #6b6b70; accent #0066cc.
- Dark (follows the system): ground #0b0b0d with deeper glows; sheets #18181b; text #f5f5f7; secondary #a1a1a6; accent #5aa9ff.
- Sheets: 18px radius, soft shadow only. Inset hairline dividers between rows, like iOS lists.
- Accent marks actions only. Status is said in words, never colour alone.

## Components
- Search or add: one bar with a drawn magnifier. It filters every list as you type; an "Add" button holding the typed text appears when there is text. Enter only adds when nothing matches; Escape clears.
- Tabs: an Apple-style segmented control for To read, Finished, Did not finish and Import. The chosen tab survives a reload. Two by two on phones.
- Row actions: always visible in Reading now and on touch screens; on desktop lists they appear when you point at or tab into a row.
- Buttons: about 39px tall, 12px radius. Primary is filled accent; secondary is accent text on a light accent tint.
- Focus: 3px accent ring on every control.

## Layout
- One centred column up to 880px. Wordmark, search bar, Reading now, tabs, the chosen list.
- On phones the Add button drops under the bar at full width, and row actions drop below the title.
