# Security

**Found a problem? [Report it privately](https://github.com/rossetv/mediaman/security/advisories/new)**, never in a public pull request. If you cannot, email the author named in `pyproject.toml`.

Say what it is, how to reproduce it, and which image you ran (`sha-<commit>`). We aim to answer within five working days and agree a date with you. Please wait for the fix before talking about it.

Only the latest image is supported.

| In scope | Out of scope |
|---|---|
| Sign-in, passkeys, codes, sessions, passwords | A weak key, or an admin port left open |
| Encryption and signing | `MEDIAMAN_DELETE_ROOTS` set too wide |
| Requests and input | Plex, NZBGet and other services themselves |
| Deleting and scanning files | |
| Calls to other services | |

Known, and by design:

- mediaman runs as one process and refuses to start with more workers.
- The Content Security Policy allows inline `style` attributes. Scripts are same-origin, with a nonce per request.
- The download engine clears its own folders under `.mediaman-incoming`, even outside `MEDIAMAN_DELETE_ROOTS`.
