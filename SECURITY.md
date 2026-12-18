# Security policy

## Scope

CacheLift changes filesystem topology when `move`, `rollback`, or `finalize` is explicitly confirmed. Treat it as privileged data-management software: review the plan, close package-manager processes, and test against disposable data first.

## Reporting a vulnerability

Do not open a public issue for a suspected data-loss or path-confusion bug. Until a public security contact is configured, keep a private report with reproduction steps, the exact CacheLift version, Windows/Python versions, and whether the issue requires an edited journal or local administrator access. Do not include personal cache contents.

## Design commitments

- No telemetry, network client, or execution of cache contents.
- No automatic process termination or automatic backup deletion.
- Explicit confirmation for every mutating command.
- Transaction journals are validated before path mutation; ambiguous states fail closed.
