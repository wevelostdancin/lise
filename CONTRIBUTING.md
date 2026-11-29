# Contributing to Lise

Thanks for taking the time to contribute.  Lise is a small, deliberately
conservative project: a change is welcome when it keeps the provenance rules
intact and comes with the test that proves it.

## Development

```bash
uv sync --extra dev
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest tests/ -q
```

There are no runtime dependencies and there will not be: the package is
standard library plus SQLite.  New third-party dependencies are out of scope.

## The one rule that is not negotiable

**Provenance is never weakened for a metric.**  A claim needs a paper, a
locator, `quote_offsets` and a verbatim quote; a paper needs an identifier; an
evidence edge needs a relation and a justification; a retraction is three-valued;
an unknown licence is refused.  A pull request that relaxes one of these to make
a number look better will be declined, however good the number.

## Commits

Conventional Commits in English, one logical change per commit:

```
feat(resolve): call an explained disagreement a conditional divergence
fix(novelty): do not cluster a claim without an intervention
docs: record the corpus-wide conflict scan
```

Changing a public signature or a documented invariant is a separate decision:
update `CONTRACT.md` in the same commit as the behaviour, with the reason and
the measured number.

## Pull requests

1. Open an issue first for anything larger than a bug fix.
2. Add tests: a rule without a test is a comment.
3. Keep the diff small and focused; do not reformat unrelated code.
4. Paste the output of the four checks above in the description.
5. If the change alters a measurement, say which number moved and why.

## Reporting bugs

Use the issue template.  A good report contains: the version (`lise --version`),
the command, the expected and the actual behaviour, and — when the corpus is
involved — the smallest fixture that reproduces it.  Never paste private
manuscripts or API keys.

## Security

Do not open a public issue for a vulnerability.  See [SECURITY.md](SECURITY.md).
