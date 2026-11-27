# lise — one screen

The Gemini 4 Argon audit killed Field and Diff as standalone screens. Matrix is
the product. Their best mechanics now live inside one table.

**Final wordmark:** lowercase **lise**, Instrument Sans 500, tracking −2%, one
colour, no icon. The name is the mark. UI text: Switzer.

Open **[app.html](app.html)** or the decision sheet **[index.html](index.html)**.

## The decision

- **One screen, not three.** Field was a spatial answer to a table question;
  Diff was a page for four lines of text. The scientist compares doses, models
  and sample sizes, not node positions.
- **Table = inspector.** One row per claim; Enter opens the quote, offsets,
  token and retraction status in place. No right sidebar, no modal.
- **One accent, one action.** Signal orange belongs to the next experiment,
  not to the active tab, the token or the citecheck badge.
- **Quiet norm, loud anomaly.** Verified 14/14 is a small mono line. Red only
  when a paper is retracted or a quote fails citecheck.

## What is on screen

1. **Top bar** — lise, one ask/filter input, quiet Verified 14/14, Paper/Void.
2. **Hypothesis header** — H-14, SUPPORTED, 14 evidence, v1/v2/v3, confidence.
3. **Synthesis strip** — Contradiction / Missing bridge / Next experiment with
   the only CTA: Approve run.
4. **Claims table** — four columns: Claim & condition, Model, Source,
   Confidence. The left border encodes supports / refutes / neutral.
5. **Inline detail** — the verbatim quote, offsets, DOI, token, retraction,
   run. One quiet mono line, not a panel.
6. **Hover loupe** — the same quote on a closed row, without a click.
7. **Space** — v2 → v3 diff in the header and Δ vs v2 in the confidence column.
8. **Paper / Void** — two themes, not three.

## Removed

- Field graph, coordinate grid, confidence arcs, edge labels, ambient stream.
- Diff page, Blueprint theme, giant v3, versions rail, duplicate timeline.
- Left stats sidebar, confidence histogram, study mix, spend, artifacts, clock.
- Token, ID and chevron columns from the row; citecheck badges in three places.
- Sparkline, pulsing halos, live telemetry, decorative motion.

## Kept

- Table as inspector; quote, offsets and token one Enter away.
- Hover quote; Space diff; version switch; J/K, Enter, /.
- Contradiction and missing bridge at the top; one next experiment.
- Paper and Void; lowercase wordmark; four columns.

## Next

1. Test the five scientist jobs with three researchers: miss nothing,
   understand contradiction, verify provenance, compare versions, choose the
   next experiment.
2. Contrast pass at 4.5:1 and 11–12 px minimum; focus states; keyboard only.
3. Connect the real store, citecheck and run manifests; keep the wordmark as
   SVG outlines.

## Files

    ui/
      app.html      the single product screen
      index.html    the decision sheet
      app.png       screenshot used by the index
      index.png     screenshot of the decision sheet

The demos use synthetic but internally consistent data. Fonts live in
../typography/fonts/ and load relatively; open from the repository root or
serve the folder over HTTP.
