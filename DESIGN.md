# DESIGN.md - Ledgerline visual system

The current UI reads as generic AI-generated SaaS. It is being replaced entirely.
This file is the contract for every screen, including the ones added in later
phases (login, scenario selector, role-aware navigation). Re-read it before
touching any UI code.

Functionality is frozen. Routes, API calls, state logic and test selectors
(`data-testid`, ids, roles) do not change: this is a visual and copy overhaul.

## Concept

**Ledger paper meets bold street poster.** Accounting ledger, receipt, rubber
stamp, tally marks, tape labels. Flat, high contrast, confident, slightly
playful. Nothing about it should look like a template.

## Tokens

Every colour lives in one file, `frontend/src/design/tokens.css`, as CSS
variables. No hex value appears anywhere else in the UI source.

| Token | Value | Use |
| --- | --- | --- |
| `--ink` | `#111111` | text, borders, heavy panels |
| `--paper` | `#FFFDF5` | page background |
| `--white` | `#FFFFFF` | cards |
| `--yellow` | `#FFD60A` | brand, primary buttons, highlights |
| `--yellow-soft` | `#FFF0A6` | zebra rows, quiet highlight |
| `--orange` | `#FF6B1A` | accents, the ruled margin line |
| `--orange-deep` | `#C2410C` | orange as **text** on light |
| `--mint` | `#2EC4A0` | credit, success, chain valid |
| `--sky` | `#5CC8FF` | info, links, live |
| `--crimson` | `#D7263D` | errors, debit, chain broken |

Proportion to aim for: 60% paper/white, 20% ink, 12% yellow, 6% orange, 2%
mint/sky. Full-ink panels with yellow text are welcome for contrast (audit
screen). No dark-mode theme.

## Colour semantics

Credit = mint. Debit = crimson. Hold = yellow. Captured = ink. Voided = hatched
grey. Expired = striped orange. Colour never carries meaning alone: always pair
it with a label, a sign, or an icon shape.

## Typography

No Inter, no Roboto, no default system-ui, no Space Grotesk. Headings use a
characterful grotesque (Bricolage Grotesque or Archivo); every number, hash and
id uses a mono (IBM Plex Mono or DM Mono). Self-host via `@fontsource` when it
installs, else Google Fonts, else a deliberate fallback stack. Tabular numerals,
amounts right-aligned, balances large and bold. Hashes render as first 8 + last
4 characters in mono.

## Shape and components

- Borders 2-3px ink; corners 0-4px; **hard** offset shadows (`4px 4px 0 var(--ink)`), never blurred.
- Buttons: yellow fill, ink border, hard shadow; pressed state translates 2px and shrinks the shadow. Secondary white fill. Danger crimson fill with white text.
- Status badges are slightly rotated stamps (-2deg), uppercase mono.
- Page background: faint ledger ruling, thin orange margin line at the left, subtle enough that text stays readable.
- Tables ruled like ledger paper, zebra in `--yellow-soft`, sticky ink header with yellow text.
- Race Lab counters use tally marks.

## Screen direction

- **Deck (accounts):** index cards with tab labels, balance huge in mono, held amount as a yellow strip underneath.
- **Transfer Lab:** result printed like a receipt: dashed edges, mono, total line, idempotency key and request id at the bottom.
- **Race Lab:** parallel requests as horizontal lanes with a start line; the winner gets a POSTED stamp, the rest REJECTED or REPLAYED. Scenario selector is a row of chunky toggle tabs.
- **Audit:** chain as bold linked blocks on an ink panel, hashes in yellow mono, links in orange, a large mint CHAIN VALID or crimson CHAIN BROKEN stamp.
- **Login:** ledger book cover / punch-in card. Role-aware navigation shows only what the role may use.

## Motion

Stamp-in on status change (~120ms, tiny rotation), button press. Nothing else.
No fade-in-everything, no bounce, no parallax. Honour `prefers-reduced-motion`.

## Copy and icons

Ledger language: "Post transfer", "Void hold", "Balance carried forward",
"Replayed (same key)". No "Welcome back!", no "Get started". No emoji as icons:
simple geometric inline SVG or text glyphs.

## Banned

- Purple, indigo, violet anywhere; gradient fills or gradient text; glassmorphism or `backdrop-filter`; neon glows; dark-navy plus cyan.
- Uniform rounded-2xl soft-shadow cards; centered hero plus three feature cards; the generic sidebar plus row of KPI cards dashboard.
- Placeholder or lorem copy, stock illustrations, emoji decoration.

## Accessibility and responsive

Body text contrast >= 4.5:1. Text on yellow or orange is always ink, never white.
Orange text on light uses `--orange-deep`. Visible keyboard focus ring (3px ink
outline, yellow offset). Every input has a label. Must work at 375, 768 and 1280
with no horizontal page scroll (tables may scroll inside their own container).

## Verification (not optional)

1. Screenshots of every screen at 375, 768 and 1280, reviewed against this file.
2. Grep the UI source for `gradient`, `backdrop-filter`, `blur(`, purple/indigo/violet hex ranges, and any hex outside the tokens file. Fix every hit.
3. Squint test: if a screenshot could belong to any random AI template, it is not done.
4. Full test suite plus the UI build. README screenshots and the explainer PDF get updated to the new look.

## Order of work

1. `DESIGN.md` (this file), committed on its own.
2. Design system: tokens file plus base components (button, card, stamp, table, ruling, field), committed on its own.
3. Restyle the four existing screens.
4. Build the new screens (login, scenario selector) directly in the system.

Each step is its own commit so the old UI stays recoverable through git.
