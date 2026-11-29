# Security policy

## Supported versions

Only the latest release on `main` receives security fixes.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting:
**Security → Report a vulnerability** in this repository.  Do not open a public
issue, and do not include live API keys, private manuscripts or full texts that
are not already public.

You can expect an acknowledgement within a few days and a coordinated
disclosure once a fix is available.

## In scope

- citation and offset verification bypasses (a quote accepted that is not in the
  artifact);
- licence-gate bypasses (a non-commercial or unknown-licence text admitted);
- SQL injection, path traversal or unsafe XML parsing in ingestion;
- SSRF through source adapters, redirects or artifact URLs;
- credential leakage through logs, caches or run manifests.

## Out of scope

- the quality of a model's extraction or judgement (that is a measurement, not a
  vulnerability — report it as a bug with the numbers);
- denial of service through intentionally huge public inputs, unless it bypasses
  a documented limit;
- issues that require a modified local database or a patched interpreter.
