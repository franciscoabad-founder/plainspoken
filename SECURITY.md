# Security Policy

Plainspoken is a local-first, solo-maintained personal project. There's no formal
SLA, but security reports are taken seriously and prioritized over regular
issues.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for a security vulnerability.

Instead, report it privately via [GitHub's private security advisory
feature](../../security/advisories/new) on this repository, or by email to
the address in the repository owner's GitHub profile.

Include, if possible:
- A description of the vulnerability and its impact.
- Steps to reproduce.
- The affected version/commit.

## Scope

Plainspoken runs entirely on your own machine by default. Relevant security surface
includes:
- Local data handling (SQLite database, recordings, settings — all stored
  unencrypted on disk, as with most local-first apps).
- The optional cloud provider integrations (API keys stored in
  `settings.json`, which is never committed to git).
- The local web server (`localhost` only by default).

There's no promised response time, but reports will be acknowledged as soon
as reasonably possible.
