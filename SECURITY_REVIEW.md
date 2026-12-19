# Security and code review

## Scope and safety conclusion

Reviewed the AWS mutation paths in `engine/`, the API and persistence in `backend/`, the IAM policy in `infra/`, and dashboard requests and rendering in `frontend/`. The application checks the live AWS tag before invoking a start or stop. The checked-in policy separately denies those operations without the required tag. This protection depends on attaching the policy to the acting role and controlling who can tag resources. It has not been verified against a live AWS account.

The engine has one real AWS mutation dispatch point in `engine/stageguard_engine/reconciler.py`. It re-reads the instance, verifies the supplied account and region when present, and checks `stageguard:managed=true` from AWS rather than trusting database tags. RDS tags are fetched using the returned ARN. The same checks apply to wake requests and dry runs. IAM provides the additional guard if a tag changes between the read and the action. IAM condition key names are case-insensitive, so deployments should prevent conflicting tag keys that differ only by case.

AWS documents [EC2 tag-based start and stop permissions](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_examples_ec2-start-stop-tags.html), [RDS action condition keys](https://docs.aws.amazon.com/service-authorization/latest/reference/list_rds.html), and [tag key matching behavior](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_tags.html).

## Findings and changes

- **Unsafe mutation boundary** — A stale or forged inventory record could reach a stop operation. Added live identity, tag, and state checks at the reconciler boundary, plus an explicit IAM deny for missing or mismatched tags.
- **API access** — Live endpoints previously accepted unauthenticated requests. Added bearer-token enforcement in live mode and optional token enforcement in demo mode. The dashboard keeps the token in memory.
- **Wake failures** — A failed or skipped wake could still create a two-hour override. The API now rejects the request without setting the override and records successful overrides in the audit log.
- **Invalid schedules** — Invalid hours could be treated as a sleep window. The API rejects invalid schedule input and refuses reconciliation when stored or environment configuration is invalid.
- **Inventory display** — The dashboard previously fetched only the first API page. It now loads all pages for accurate resource counts.
- **Local exposure** — Bound Compose ports to loopback and changed application containers to run as non-root users. Local database files are excluded from Git.

## Verification

| Check | Result |
| --- | --- |
| `pytest backend/tests/ -v` | 12 passed, using SQLite and simulated AWS clients |
| `pytest engine/tests/ -v` | 13 passed, using moto and a static IAM policy check |
| `ruff check backend/` and `ruff check engine/` | Passed |
| `npm run lint` and `npm run build` in `frontend/` | Passed |
| `python -m json.tool infra/iam-policy.json` | Passed |
| `python -m pip check` in both Python environments | Passed |
| `npm audit --omit=dev` | Inconclusive, the npm registry could not be resolved |
| `docker compose config --quiet` | Not run successfully, Docker was unavailable on the review machine |

The engine tests cover unmanaged EC2 and RDS instances, revoked tags, mismatched account and region, schedule evaluation, RDS safeguards, and dry runs. The static policy test checks mutation conditions and the explicit deny. Neither moto nor this static check proves effective IAM permissions in a deployed account.

## Deployment considerations

- Run an AWS policy simulation and a controlled test in a disposable account before enabling live reconciliation. Restrict policy ARNs to approved accounts and regions, and protect the management tag from unauthorized changes.
- The shared token has full API access. Use HTTPS and private networking, rotate the token, and add identity-based authorization and rate limiting for multi-user deployments.
- The repository has no background timer. Enroll approved resources with `python -m app.enroll` and configure a trusted scheduler before using automatic reconciliation. The live backend and enrollment command reject root identities.
- AWS actions and database audit writes are not atomic. A process failure can leave an action without a persisted audit record. Add durable external audit collection and coordination before running multiple reconciliation workers.
- Savings are estimates based on configured hourly rates and exchange rates. They exclude retained storage and other ongoing charges.
