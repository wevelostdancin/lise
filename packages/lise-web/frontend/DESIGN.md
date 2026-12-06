# lise research workbench — design record

## Subject and direction

A provenance workbench, not a marketing dashboard. The audience is a scientist
who must compare studies and audit the exact sentence behind a conclusion.
The primary job is to see where evidence agrees, where it breaks, and what to
test next. The screen is an instrument panel: ruled surfaces, measurement
annotations, and one loud moment (the verified quote span).

## Tokens (paper / void)

- Paper: `--bg #F4F1E8`, `--surface #FBF8F0`, `--ink #141310`,
  `--muted #5B564C`, `--line #D8D1C2`, signal `--accent #E8490F`.
- Void: `--bg #0A0C10`, `--surface #11151B`, `--ink #F2EFE6`,
  `--muted #A7AEB8`, `--line #232A33`, signal `--accent #7DB7FF`.
- Verdicts carry text words as well as colour: support green, refute red,
  neutral grey. Colour is never the only channel.
- Signal orange is reserved for the run action and the verified quote span.

## Type

Instrument Sans (vendored OFL 1.1, `src/assets/fonts`) for the lowercase
wordmark and headings. Body uses Switzer when locally installed, otherwise a
documented system fallback stack — the Fontshare font's redistribution terms
are not bundled. Monospace for offsets, tokens, counts and statuses.

## Layout

```
┌──────────────────────────────────────────────────────────────┐
│ lise            run state            paper | void             │  top bar
├──────────────────────┬───────────────────────────────────────┤
│ question form        │ tabs: matrix | wet lab | falsifier |  │
── PRISMA              │       PRISMA                           │
│ wave telemetry       │                                       │
│ spend / rejections   │  workspace: grouped evidence rows,     │
│ run history          │  context cards, records, funnel        │
└──────────────────────┴───────────────────────────────────────┘
```

Left rail is 340 px and scrolls independently; workspace takes the remainder.
Below 1100 px the rail stacks above the workspace (single column, no horizontal
scroll). All pointer targets are at least 44 × 44 px.

## What was rejected and why

- The one-screen mock in `ui/app.html` is a proposal, not this product: it has
  no run orchestration, no wet lab or PRISMA tab. Only its brand rules were kept.
- Generic dashboard palette from the design-system lookup was rejected: the
  brief pins the established paper/void lise identity.
- No card grid, no gradient washes, no decorative motion. Structure is drawn
  with hairline rules and a small measurement grid because the content is rows
  of evidence, not marketing features.

## Provenance rules

The client never decides a verdict, evidence tier, offset or conflict. It calls
the contract endpoints and renders the server's payload: only the two real
verdicts (`contradiction`, `conditional_divergence`) are named, and the proof
chain is shown as a checklist of axis values and canonicalised CURIEs. The
drawer uses only `claim.quote_offsets` to request an excerpt, checks
`excerpt.quote === claim.quote`, and slices `context_text` with
`excerpt.start - excerpt.context_start`. Failure shows "Провенанс недоступен" —
never a fabricated highlight.

The left rail uses a labelled three-step wave tracker instead of decorative
bars; PRISMA counts stay in a separate, explicitly labelled funnel. All copy is
Russian, with scientific identifiers left intact. Meta text is at least 12 px;
the contrast gate checks both themes and the font-size floor.
