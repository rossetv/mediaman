# Reference

## Something is wrong

`docker compose logs mediaman` says why it did not start.

| You see | Do this |
|---|---|
| Sign-in brings the sign-in page back | You are on plain http: set `MEDIAMAN_FORCE_SECURE_COOKIES: "false"`, or use [https](https.md) |
| Every request is refused | Add the name you use to `MEDIAMAN_ALLOWED_HOSTS` |
| Nothing downloads | Settings → Downloading says what is missing; each library must be set up in [Quality & Files](downloads.md#2-tell-mediaman) |
| Nothing is evicted | Check the three steps in [Storage](storage.md#turn-it-on); the log names a refused folder |
| Video stalls behind a proxy | [The proxy buffers it](https.md#set-it-up) |
| Someone is locked out | `docker compose exec mediaman mediaman-unlock-user <name>`. Five wrong passwords or codes lock a name for 15 minutes, ten for an hour, fifteen for a day. A passkey still signs them in |
| A passkey or authenticator app is lost | Sign in with the password and a recovery code (a viewer without two-step needs the password alone). No codes left either: `docker compose exec mediaman mediaman-reset-sign-in <name>` removes their passkeys, two-step sign-in, codes, sign-ins and locks. Password, TVs and Claude stay |
| The Web address is wrong, so no passkey works | `docker compose exec mediaman mediaman-reset-sign-in --web-address https://mediaman.example.com`, or `--no-web-address` to clear it. See [Passkeys](https.md#passkeys) |
| One person's wrong passwords lock out everyone | All devices arrive as one address. Put your proxy in `MEDIAMAN_TRUSTED_PROXIES`; with no proxy, use `network_mode: host` |
| `/readyz` answers 503 | The key does not belong to this database, or the scheduler has not started |

`/healthz` answers 200 while mediaman runs.

## Environment

| Variable | Default | What it does |
|---|---|---|
| `MEDIAMAN_DELETE_ROOTS` | none | Folders it may delete from, `:` between them |
| `MEDIAMAN_ENGINE` | `on` | `off` stops downloads, and then nothing is deleted |
| `MEDIAMAN_FORCE_SECURE_COOKIES` | on | `false` allows sign-in over plain http |
| `MEDIAMAN_TRUSTED_PROXIES` | none | Your reverse proxy's address; commas between several |
| `MEDIAMAN_ALLOWED_HOSTS` | any | Names mediaman answers to |
| `MEDIAMAN_MEDIA_PATH` | `/media` | Where disk figures are read |
| `MEDIAMAN_SECRET_KEY` | made for you | [Your own key](keys.md): 64+ hex or 43+ URL-safe base64 characters |
| `REQUESTS_CA_BUNDLE` | public CAs | [Your own CA](https.md#to-your-own-services) |

[`.env.example`](../.env.example) lists them all. The repository's own [`docker-compose.yml`](../docker-compose.yml) builds from source, with a limit on memory; it needs Compose 2.24 or newer.

## Limits

- iPhone and iPad need iOS 17.1 or newer.
- Audio and subtitles in the browser follow the choice saved in Plex.
- Quality is Automatic, or a step from 1080p down to 480p.
- It runs as one process.
- Give its container no CPU limit (`cpus`) on a Mac: there a slow disk uses the limit up and the whole app freezes. `cpu_shares` is fine.
- A very fast download can fill a shared disk before room is made. NZBGet then pauses, and mediaman resumes it once there is room.
