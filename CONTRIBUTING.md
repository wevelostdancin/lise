# Contributing to Lise

Thanks for taking the time to contribute. Lise is a small, deliberately
conservative project: a change is welcome when it keeps the provenance rules
intact and comes with the test that proves it.

## Development

```bash
git clone https://github.com/wevelostdancin/lise.git
cd lise
UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev
git config core.hooksPath .githooks      # pre-commit = make fast, pre-push = make check

make fast     # inner loop: ruff, format, mypy, pytest, secrets
make check    # the gate: exactly what CI runs (~2 minutes)
make fix      # explicit ruff/format autofix
```

The frontend is checked from `packages/lise-web/frontend/` (`npm ci` once, then
`make frontend` for `tsc`, the production build, the WCAG contrast check and
Playwright E2E in mock and real modes).

The Python side has no runtime dependencies and will not get any: the core is
standard library plus SQLite. New third-party runtime dependencies are out of
scope; development and security tooling is allowed.

## The one rule that is not negotiable

**Provenance is never weakened for a metric.** A claim needs a paper, a locator,
`quote_offsets` and a verbatim quote; a paper needs an identifier; an evidence
edge needs a relation and a justification; a retraction is three-valued; an
unknown licence is refused. A pull request that relaxes one of these to make a
number look better will be declined, however good the number.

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

1. Open an issue first for anything larger than a bug fix (the issue templates
   ask for the smallest reproduction).
2. Add tests: a rule without a test is a comment. A test that passes with the
   rule removed does not count.
3. Keep the diff small and focused; do not reformat unrelated code.
4. Make sure `make check` is green and paste its last lines in the description.
5. If the change alters a measurement, say which number moved and why.

The maintainer reviews every pull request; the required status checks on
`main` are `check`, `frontend` and `package`, the branch must be up to date, and
force-pushes are disabled.

## Security

Do not open a public issue for a vulnerability — use the private advisory flow
in [SECURITY.md](SECURITY.md). Never paste API keys, private manuscripts or
unpublished full texts into an issue, a pull request or a test fixture.

## Licensing of contributions

Contributions are accepted under Apache-2.0, the project licence. By opening a
pull request you confirm you have the right to submit the code under it.
