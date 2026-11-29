## What and why

<!-- One paragraph. Link the issue if there is one. -->

## Invariants

- [ ] Provenance is not weakened (quote, offsets, identifiers, licence, retraction).
- [ ] `CONTRACT.md` is updated in this commit if a public signature or an
      invariant changed, with the reason.
- [ ] No new runtime dependency.

## Verification

```
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest tests/ -q
```

<!-- Paste the last line of each command. -->

## Measurement

<!-- If a number moved, say which number, from what to what, and why. -->
