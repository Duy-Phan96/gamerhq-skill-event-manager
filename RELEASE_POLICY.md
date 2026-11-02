# Independent release policy

Version 0.1.0 is an unreleased preview. Runtime API 1 and SDK >=0.3,<0.4 are
required. Public contract IDs and storage identities must stay stable within a
compatible release. Breaking pre-1.0 changes require a minor version bump and
consumer review. Production consumers pin reviewed bytes; never a moving branch.

Pull requests run offline tests on Python 3.12 and 3.14, conformance and packaging.
A `v<project-version>` tag runs the same gates, builds a universal wheel and sdist,
produces SHA256SUMS and creates a GitHub prerelease. Tag/version must match.
There is no SSH, Docker mutation or Host deployment credential in this workflow.

Release artifacts are independent of Host production. The Host must separately
review source/provenance, dependencies, capabilities, migrations and checksum;
prepare a staged immutable image; run migration/restart/permission/smoke checks;
record upgrade history and verify health/rollback. Checksums prove byte identity,
not publisher trust. An automatic update policy must not bypass a breaking,
capability-expanding or unsafe migration review.

Before production readiness: eliminate the degraded integration state, prove
complete V1 preservation, persistent Discord area behavior and full UX acceptance,
and replace candidate SDK input with a reviewed released dependency. No release
tag, package publication, production rollout or live acceptance is implied by a PR.
