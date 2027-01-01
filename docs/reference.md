# Reference

## Something is wrong

`docker compose logs mediaman` says why it did not start.

| You see | Do this |
|---|---|
| Sign-in brings the sign-in page back | You are on plain http: set `MEDIAMAN_FORCE_SECURE_COOKIES: "false"`, or use [https](https.md) |
| Every request is refused | Add the name you use to `MEDIAMAN_ALLOWED_HOSTS` |
| Nothing downloads | Settings → Downloads says what is missing; each library must be set up in [Libraries](downloads.md#2-tell-mediaman) |
| Nothing is evicted | Check the two steps in [Disk space](storage.md#turn-it-on); the log names a refused folder |
| A disk is not under **Add a disk** | Give mediaman the folder above your media disks: [Add a disk](storage.md#add-a-disk) |
| A disk you plugged back in is still away | You gave it by itself: `docker compose restart mediaman` |
| Video stalls behind a proxy | [The proxy buffers it](https.md#set-it-up) |
| Someone is locked out | `docker compose exec mediaman mediaman-unlock-user <name>`. Five wrong passwords or codes lock a name for 15 minutes, ten for an hour, fifteen for a day. A passkey still signs them in |
| A passkey or authenticator app is lost | Sign in with the password and a recovery code (a viewer without two-step needs the password alone). No codes left either: `docker compose exec mediaman mediaman-reset-sign-in <name>` removes their passkeys, two-step sign-in, codes, sign-ins and locks. Password, TVs and Claude stay |
| The Web address is wrong, so no passkey works | `docker compose exec mediaman mediaman-reset-sign-in --web-address https://mediaman.example.com`, or `--no-web-address` to clear it. See [Passkeys](https.md#passkeys) |
| One person's wrong passwords lock out everyone | All devices arrive as one address. Put your proxy in `MEDIAMAN_TRUSTED_PROXIES`; with no proxy, use `network_mode: host` |
| `/readyz` answers 503 | The key does not belong to this database, or the scheduler has not started |

`/healthz` answers 200 while mediaman runs.

## Move one title

mediaman moves titles between [disks](storage.md#several-disks) by itself. To have one moved:

```bash
docker compose exec mediaman mediaman-move-title "Orbit Seven" --season 2 --to "Garage"
```

Give a name or TMDB id and the disk's name from Disk space; `--season` moves one season of a show. The running app does the move, and the command prints how it goes.

## Environment

| Variable | Default | What it does |
|---|---|---|
| `MEDIAMAN_DELETE_ROOTS` | none | Folders it may delete from, `:` between them |
| `MEDIAMAN_ENGINE` | `on` | `off` stops downloads, and then nothing is deleted |
| `MEDIAMAN_AUTO_MOVE` | `on` | `off` stops titles moving off the fastest disk by themselves, so none keeps [room for new titles](storage.md#room-for-new-titles) once all are full. **Stop using it** still moves them |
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
- A very fast download can fill a disk before room is made. NZBGet then pauses, and mediaman resumes it once there is room.
- After a title moves to another disk, Plex detects its intros and credits again, which takes a few minutes. The audio and subtitle tracks chosen in Plex, and its marks for adverts, do not come along.
