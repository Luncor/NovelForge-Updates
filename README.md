# Novel Forge — Updates
Official distribution and Windows validation channel for Novel Forge by Imperial Forge.
No application release is available yet.

## Maintainer validation
Trusted maintainers with write access to this repository may request validation by changing only ci/source-sha.txt on main to an exact, reviewed private NovelForge commit SHA. A push to this file triggers Windows validation; no other push, pull request, fork or schedule triggers the job. Manual owner-only workflow_dispatch remains available. Protect main from untrusted writes. Never use a SHA from an untrusted contribution. The private read token SOURCE_READ_TOKEN is used solely for source checkout; do not disclose it. No private build logs, artifacts or releases are published by this workflow.

## Shared dependency validation
Trusted main pushes to ci/editor-source-sha.txt request isolated editor tests. Separate from application validation and its fixed dependency pin. Read-only existing credential; no source, logs, test reports, packages or artifacts published. Only exact SHA, aggregate test counts and sanitized diagnostic identifiers. No private repository CI or release.
