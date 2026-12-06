# Security policy

## Supported versions

| version | supported |
| --- | --- |
| 0.18.x (current `main`) | yes |
| older releases | best effort, no guarantees |

Only the latest release receives security fixes.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting:
**Security → Report a vulnerability** in this repository. Do not open a public
issue, and do not include live API keys, private manuscripts or full texts that
are not already public.

You can expect an acknowledgement within 7 days and an assessment with a
severity and a fix plan shortly after. Fixes for high-severity issues are
released as a patch version, and disclosure is coordinated with you; we aim for
90 days between the report and public disclosure, sooner when a fix is out.

## In scope

- citation and offset verification bypasses (a quote accepted that is not in the
  artifact, or offsets that do not match the quote);
- run-manifest integrity bypasses (a tampered manifest that still serves a
  matrix, an export or a "completed" status);
- licence-gate bypasses (a non-commercial or unknown-licence text admitted, or
  shipped inside a pack);
- SQL injection, path traversal, or unsafe XML parsing in ingestion;
- SSRF through source adapters, redirects or artifact URLs;
- credential leakage through logs, caches, run manifests, packs or the web API;
- prompt-injection consequences that break a stated invariant (for example, a
  crafted paper that makes the extractor write a claim without a verified
  quote).

## Out of scope

- the quality of a model's extraction or judgement (that is a measurement, not a
  vulnerability — report it as a bug with the numbers);
- denial of service through intentionally huge public inputs, unless it bypasses
  a documented limit;
- issues that require a modified local database or a patched interpreter;
- the absence of multi-user authentication: lise is a local-first server that
  binds to loopback only by design. Exposing it to a network is the operator's
  decision and is outside the supported deployment.

## How the project hardens itself

Local gate (`make check`, the same script CI runs):

- `bandit` over `src/` and `packages/` at medium severity and above (0 findings
  required);
- `pip-audit` over the resolved environment (0 known vulnerabilities required;
  `SKIP_NETWORK=1` skips only this step, explicitly);
- `detect-secrets` against the committed `.secrets.baseline` for every changed
  file;
- the offline provenance gates: `bench/audit`, `--offline-verify` and
  `--replay-receipts --assert-baseline`.

Continuous integration:

- [CodeQL](.github/workflows/codeql.yml) on pull requests and weekly;
- [Dependency review](.github/workflows/dependency-review.yml) blocking new
  high-severity or licence-incompatible dependencies in a pull request;
- [OpenSSF Scorecard](.github/workflows/scorecard.yml) weekly;
- Dependabot for `uv.lock`, npm and GitHub Actions;
- every Action is pinned by commit SHA, and jobs start from
  `permissions: contents: read` with `persist-credentials: false`.

## Secrets

- The model API key is read from the environment (`LISE_LLM_API_KEY` by
  default) and is never written to the database, a run manifest, a pack, a log
  line or the Docker image.
- Local `.env` files are gitignored; `.env.example` contains placeholders only.
- `LISE_LLM_API_KEY` is a **repository secret** (Actions secrets and variables)
  used only by the nightly [live-smoke workflow](.github/workflows/live-smoke.yml).
  Forks and pull requests skip that job; when the secret is absent it prints an
  explicit skip and exits 0. The value is passed only to the extraction step as
  an environment variable and never reaches receipts, summaries, logs or
  artifacts.
- `.secrets.baseline` records the audited findings (sha256 digests in corpora
  and manifests, fake credentials in tests) with `is_secret: false`; a new
  secret-like string fails the gate until it is audited.

## Named technical boundaries

Three classes of findings are known and mitigated rather than silently ignored:

- **SQL construction (bandit B608).** Every flagged statement interpolates
  internal table or column names chosen by the code, and binds every value with
  a placeholder. No user-supplied string is ever interpolated; the rule stays
  enabled and the class is reviewed by hand.
- **XML parsing (bandit B405/B314).** The core is standard-library only, so
  `xml.etree` is used deliberately. `parse_xml` rejects DTD and entity
  declarations before parsing and caps input at `MAX_XML_BYTES` (8 MiB); the
  parsers are additionally fed only by the ingestion allow-list.
- **Parser transport (bandit B310).** `lise.ingest.pdf` uses stdlib `urlopen`
  for the researcher's parser endpoint. `parse_pdf` resolves the URL through
  `_endpoint_url`, which admits only `http`/`https`, rejects credentials and
  appends a fixed path; every response is size-capped. Tests inject the
  transport, so no test ever opens a socket.
- **Package transports (bandit B310/B104).** `lise-lake`'s embedding transport
  and `lise-web`'s launcher health probes call stdlib `urlopen` on
  operator-configured http(s) endpoints; the `0.0.0.0` literal in the launcher
  is only normalized for display, never bound. These four call sites carry a
  reviewed `# nosec` with the rule id; both rules stay enabled everywhere else.
