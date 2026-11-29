# Benchmarks

Reproducible measurements of lise: where the time goes, what scales, and which
optimisations are worth their risk. The harness is standard library only and
network-free, so a number measures lise rather than the internet or a provider.

## Run

    uv run python bench/run.py --quick                 # ~1 minute, small datasets
    uv run python bench/run.py --full --json bench/last-full.json
    uv run python bench/run.py --only jats --profile jats
    uv run python bench/run.py --quick --real-jats /path/to/epmc.xml

The harness prints a table per scenario and writes raw samples as JSON with the
environment (Python, SQLite, platform, CPU count, git commit) when --json is
given. Results live in [RESULTS.md](RESULTS.md).

## External audit

[audit/](audit/README.md) holds the independent 30-case adversarial suite
(provenance, stability, efficiency, S3 bridge). It is not part of `pytest tests/`
because it needs scratch corpora under `/tmp/lise-real/`:

    uv run python -m pytest bench/audit -q      # 30 passed

## Token accounting

Extraction cost is reported in tokens per matched claim, never in money: a
provider returns usage, not a price, and an invented unit cost cannot be checked.
`bench/golden/real/tokens.py` reads the run ids from a batch directory, sums the
manifests through `lise.eval.token_usage`, and divides by matched claims.

## What is measured

| scenario | what it answers |
|---|---|
| core | cost of attach_paper / attach_claim, one transaction per entity vs one outer transaction, hypothesis + evidence + close, artifact verification |
| read | page/count/search/FTS/get_many/list_topics/by_topic/bibtex at corpus scale, offset vs keyset paging, partial/covering index experiments, payload size and database bytes |
| jats | JATS to canonical text with the offset map: parse, raw_span, map JSON round-trip, peak memory |
| cache | persistent HTTP cache: per-item writes vs batched put_many, hits/misses, get_many, purge, bytes |
| pipeline | full L0 ingest over a fake network: metadata only vs metadata+JATS vs +retraction, requests per paper, peak memory |
| retraction | RetractionWatcher.check_many on a corpus with a cold and a warm cache, a mixed run where some papers are missing from the batched sources, requests per host |
| concurrency | four threads sharing one kernel vs separate kernels on one WAL database |
| prototypes | candidate optimisations on copies: synchronous mode, batched cache writes, memoized artifacts |

## Method

- Timings use time.perf_counter, one warmup, then repeated samples; the table
  reports the median and p95. A scenario with a destructive write builds a fresh
  database per sample, so samples do not benefit from rows created by earlier
  samples.
- Claims and papers are generated deterministically from a fixed seed; the text
  is synthetic but the shape (title, abstract, 48 KiB full text, identifiers)
  matches the real corpus.
- The L0 scenarios replace the HTTP transport with a fake that returns real
  response shapes and counts requests. Pacing is disabled in the client, so the
  number is lise's cost, not the source's latency.
- Memory is measured separately under tracemalloc, never inside a timed sample.
- The database uses WAL with the default synchronous=FULL, so every committed
  entity pays the durability cost the product actually pays.

## Caveats

- Microbenchmarks on one laptop are not a capacity plan; use the ratios and the
  shape of the curves, not the absolute microseconds, for decisions.
- SQLite commit cost depends on the filesystem; macOS APFS numbers will differ
  from Linux ext4/NVMe. The harness records the platform so runs stay comparable.
- Synthetic JATS is regular; real publisher XML is messier. A real EPMC file can
  be supplied with --real-jats.
- Benchmarks are not part of the test suite: pytest must stay fast and
  deterministic, and a timing assertion on shared CI is a flaky test.

## Adding a scenario

Write a function scenario_<name>(tmp: Path, quick: bool) -> list[Result], add it
to SCENARIOS, and use measure()/measure_build()/measure_phase(). Keep the timed
block free of dataset generation and of assertions; report metadata through
Result.meta so a reader can see the workload behind the number.
