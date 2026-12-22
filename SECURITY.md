# Security Policy

## Reporting a vulnerability

Do **not** report security problems in a public pull request. Report them privately through GitHub's [private vulnerability reporting](https://github.com/rossetv/mediaman/security/advisories/new), or if you cannot, email the author listed under `authors` in `pyproject.toml`. Include what the issue is and its impact, steps to reproduce with any relevant configuration, and the commit or image tag (`sha-<commit>`) you ran.

We aim to acknowledge reports within five working days and to agree a fix and disclosure timeline with you. Please give us time to ship a fix before talking about it publicly.

## Supported versions

There are no versioned releases. Fixes land on `main`, and CI publishes each build as `ghcr.io/rossetv/mediaman:latest`. Only the latest image is supported.

## Scope

In scope: authentication, sessions and password storage (`src/mediaman/domain/auth/`); signing, encryption and key derivation (`src/mediaman/platform/crypto/`, anything reading `MEDIAMAN_SECRET_KEY`); request handling and input validation (`src/mediaman/web/`); filesystem operations during deletion and scanning; and outbound integrations (Plex, NZBGet, Newznab indexers, TVmaze, XEM, the Anime-Lists file, Mailgun, Amazon SES, SMTP, TMDB, OMDb, OpenAI, Anthropic).

Out of scope: self-inflicted misconfiguration (a weak key, an exposed admin port, `MEDIAMAN_DELETE_ROOTS` wider than intended), and third-party services we integrate with.

## Known limitations

By design, not findings:

- One process only; `MEDIAMAN_WORKERS`, `UVICORN_WORKERS` or `WORKERS` above 1 stops the start.
- The Content Security Policy still allows inline `style` attributes; scripts are same-origin files with per-request nonces.
- `MEDIAMAN_DELETE_ROOTS` bounds eviction, upgrades and deleting from your library. The download engine also removes its own download folders under `.mediaman-incoming`, listed there or not.
