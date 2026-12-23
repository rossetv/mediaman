# Installing mediaman

- [What you need](#what-you-need)
- [Start it](#start-it)
- [Connect your services](#connect-your-services)
- [Downloading](#downloading)
- [Moving from Sonarr or Radarr](#moving-from-sonarr-or-radarr)
- [People](#people)
- [Https and a reverse proxy](#https-and-a-reverse-proxy)
- [Eviction](#eviction)
- [TVs](#tvs)
- [The AI, and what it is sent](#the-ai-and-what-it-is-sent)
- [Backup, update, roll back](#backup-update-roll-back)
- [Hosts it calls](#hosts-it-calls)
- [Environment](#environment)
- [Limits](#limits)
- [When something is wrong](#when-something-is-wrong)

## What you need

Docker with Compose on an amd64 or arm64 machine, and a Plex Media Server mediaman can reach, with its token. To download as well: NZBGet, a Newznab indexer and a free TMDB token. The rest is optional:

![mediaman needs Plex, and NZBGet, your indexers and TMDB to download. Email (Mailgun, Amazon SES or SMTP), OMDb and an AI (OpenAI or Claude) are optional. It keeps its database in /data and works on the media mount.](images/connections.svg)

## Start it

Make a folder for it, and in it a `docker-compose.yml`:

```yaml
services:
  mediaman:
    image: ghcr.io/rossetv/mediaman
    container_name: mediaman
    restart: unless-stopped
    ports:
      - "8282:8282"
    environment:
      # Plain http on a home network. Delete this line behind https.
      MEDIAMAN_FORCE_SECURE_COOKIES: "false"
      # What mediaman may delete from, to upgrade, delete and evict.
      MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv
    volumes:
      - mediaman-data:/data
      - /path/to/your/media:/media

volumes:
  mediaman-data:
    name: mediaman-data
```

Put your own folder in place of `/path/to/your/media`, and mount it at the path NZBGet uses for it: where that is `/mnt/films`, write `/mnt/films:/mnt/films`, name your library folders in `MEDIAMAN_DELETE_ROOTS`, and add `MEDIAMAN_MEDIA_PATH: /mnt/films`, where the weekly email reads its disk figures. Plex may have the same folders at other paths, as a Plex installed on the host does: in setup, choose for each library its folder as mediaman sees it.

```bash
docker compose up -d
docker logs mediaman
```

Open `http://<host>:8282` in a browser: enter the setup code, make the admin account, then connect Plex, TMDB, NZBGet and an indexer, in any order, on the one page that lists them. You can leave once Plex is connected; what is left waits under Settings → Overview.

### Sign in

The setup code is in `docker logs mediaman`:

- It works for 30 minutes after mediaman starts. After too many wrong tries a new one is printed a minute later; `docker compose restart mediaman` prints one at once.
- Open the page by its home-network address (`http://192.168.1.20:8282`) or a name in `MEDIAMAN_ALLOWED_HOSTS`; other names and untrusted proxies are refused. It works only until the first admin exists.

A password needs 12 characters or more with three of lowercase, uppercase, digits and symbols, or 20 or more as a phrase of several words; common, username-holding, repetitive or run-like (`12345`) passwords are refused.

mediaman makes its secret key in `/data/secret.key` on first start. It encrypts the tokens and passwords you enter in Settings; back it up on its own, apart from the database ([Backup, update, roll back](#backup-update-roll-back)), since whoever holds both can read them.

Behind https, delete the `MEDIAMAN_FORCE_SECURE_COOKIES` line and run `docker compose up -d`: the cookie is then `Secure` and named `__Host-session_token`. With the line it is `session_token`.

### Advanced

**Your own key.** `MEDIAMAN_SECRET_KEY` wins over `/data/secret.key`:

```bash
echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" > .env
```

with `MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY}` under `environment:`. To keep it out of `docker inspect`, see [The key in a file](#the-key-in-a-file).

If `/data/secret.key` holds a different key, the log warns at each start. Once Settings shows your services, copy the key in use into the file:

```bash
docker compose exec -T mediaman sh -c 'k=${MEDIAMAN_SECRET_KEY:-}; [ -z "$k" ] && [ -n "${MEDIAMAN_SECRET_KEY_FILE:-}" ] && k=$(cat "$MEDIAMAN_SECRET_KEY_FILE"); [ -n "$k" ] && echo "$k" > /data/secret.key && echo ok'
```

**An admin from the command line**, without the setup page:

```bash
docker compose exec mediaman mediaman-create-user
```

It asks for the username and password. `--username NAME` skips the first question, `--password-stdin` reads the password from a pipe, and `--role viewer` makes a viewer.

**A reverse proxy.** Give mediaman the proxy's address in `MEDIAMAN_TRUSTED_PROXIES`; see [Https and a reverse proxy](#https-and-a-reverse-proxy).

### The key in a file

`docker inspect` shows a container's environment, and with it the key. With mediaman running, copy its key into `mediaman.key`:

```bash
[ ! -e mediaman.key ] && (umask 077 && docker compose exec -T mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key' > mediaman.key) && [ -s mediaman.key ] && echo ok
```

It prints `ok` only when it made the file and the file holds a key; if it prints nothing, stop here. Never touch an existing `mediaman.key`, which may be the only copy. If the line left it empty, `[ -s mediaman.key ] || rm mediaman.key` removes it, then look at why `docker compose exec` failed.

mediaman runs as user 1000: if `id -u` is not 1000, run `sudo chown 1000 mediaman.key`.

Replace the `MEDIAMAN_SECRET_KEY` line if there is one, and add `secrets:` under `mediaman:` and at the end of the file:

```yaml
services:
  mediaman:
    environment:
      MEDIAMAN_SECRET_KEY_FILE: /run/secrets/mediaman_key
    secrets:
      - mediaman_key

secrets:
  mediaman_key:
    file: ./mediaman.key
```

Put `#` in front of any `MEDIAMAN_SECRET_KEY` line in `.env`, then run `docker compose up -d` (with both set, mediaman does not start). Once signed in and Settings shows your services, remove that line. Back `mediaman.key` up apart from the data volume; the copy in `/data/secret.key` is no longer read.

### Moving from `docker run`

Do not make a new key: the database opens only with the one your container has. Make a folder with the `docker-compose.yml` above, and in it:

- your own mounts, port and `-e` settings;
- `external: true` under `name: mediaman-data` (or your own `/data` mount, here and in the backup line);
- the network, if you gave `--network`: `networks: [media]` under `mediaman:`, and at the end `networks:` with `media: {external: true}` under it.

If the folder has a `.env`, rename it and afterwards add back any other lines. Then, with mediaman running:

```bash
key=$(docker exec mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key') && [ -n "$key" ] && [ ! -e .env ] &&
docker pull ghcr.io/rossetv/mediaman &&
docker stop mediaman &&
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman tar czf /backup/mediaman-data.tgz -C /data . &&
docker rename mediaman mediaman-old &&
(umask 077 && printf "MEDIAMAN_SECRET_KEY='%s'\n" "$key" > .env) &&
docker compose up -d &&
docker update --restart=no mediaman-old
```

The last line keeps the old container from starting again and taking the port. It stops at the first failed step: if that was `docker compose up -d`, fix the file and run the last two lines again; if earlier and mediaman is stopped, `docker start mediaman` (after `docker rename mediaman-old mediaman`, if renamed) and begin again. `unset MEDIAMAN_SECRET_KEY` first, since a shell value wins over `.env`.

Once the new one works, delete `mediaman-data.tgz` (it holds the key) and back up as below.

To go back:

```bash
docker compose down
docker rename mediaman-old mediaman
```

If the new one had started, put the backup back now:

```bash
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman sh -c 'rm -rf /data/* && tar xzf /backup/mediaman-data.tgz -C /data'
```

Then:

```bash
docker start mediaman
docker update --restart=unless-stopped mediaman
rm .env
```

Once signed in and Settings shows your services, `docker rm mediaman-old`, then [update](#backup-update-roll-back) like everyone else.

## Connect your services

Under Integrations in Settings, fill in a service, save, and press Test.

| Service | You enter | It gives you |
|---|---|---|
| Plex | URL, token | The library, the video and what was watched. Needed. |
| TMDB | API Read Token | Asking for titles, search past your library, trending and popular rows, title pages, collections |
| AI | An OpenAI or a Claude API key, and which answers | Picks, and asking in your own words |
| OMDb | API key | Ratings |
| Email | Mailgun, Amazon SES or SMTP, and its settings | The weekly email and download alerts |

URLs are as the container sees them, such as `http://plex:32400` or the machine's own address. The browser never talks to Plex: mediaman passes the video on, and the token never leaves mediaman. Plex's help explains [how to find a token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).

Under Libraries & Paths choose the Plex libraries mediaman reads and each one's path as mediaman sees it, then press Sync now under General & Schedule. Base URL there is the address people open mediaman at; links in emails and the TV page are made from it.

### Email

| Provider | You enter |
|---|---|
| Mailgun | domain, API key, from address |
| Amazon SES | region (as in `eu-west-1`), access key ID, secret access key, from address |
| SMTP | host, port, STARTTLS or TLS, user and password if asked, from address |

An install set up with Mailgun before there was a choice keeps sending through it. Amazon SES uses its v2 API; the key needs only `ses:SendEmail`:

```json
{
  "Version": "2012-10-17",
  "Statement": [{ "Effect": "Allow", "Action": "ses:SendEmail", "Resource": "*" }]
}
```

For SES, Test confirms the keys and region only: the first email is the real test of the from address. Mailgun and SES go over https (`HTTPS_PROXY` applies). SMTP needs a direct connection, always encrypted (STARTTLS or TLS), and its certificate is checked against the same CAs (`REQUESTS_CA_BUNDLE` applies).

### Https to your services

Over `http://`, the Plex token, API keys and NZBGet's password cross the network as plain text:

- Plex: your server's address with dashes, then its own code, as in `https://192-168-1-10.<code>.plex.direct:32400`. Its certificate is trusted already; `openssl s_client -connect 192.168.1.10:32400 </dev/null 2>/dev/null | openssl x509 -noout -subject` shows the code. Some routers and DNS filters drop such answers; allow `plex.direct`. With `MEDIAMAN_STRICT_EGRESS` on, mediaman refuses home addresses, and so this name.
- NZBGet and your indexers: their own https, or the https address of a reverse proxy in front of them.

Every certificate is checked, with no switch to skip it. For your own CA, make a bundle that holds the public CAs and yours, mount it, and name it in `REQUESTS_CA_BUNDLE`:

```bash
docker compose exec -T mediaman sh -c 'cat "$(python -m certifi)"' > ca-bundle.pem
cat my-ca.pem >> ca-bundle.pem
```

```yaml
    environment:
      REQUESTS_CA_BUNDLE: /certs/ca-bundle.pem
    volumes:
      - ./ca-bundle.pem:/certs/ca-bundle.pem:ro
```

Then `docker compose up -d`. Only what is in that file is trusted, so without the public CAs TMDB, the AI and your mail provider stop working. Make it again after an update.

## Downloading

In NZBGet:

- **Login.** The control or restricted login, not the add-only one.
- **KeepHistory** above 0, and unpacking on.
- **RenameAfterUnpack** off, or a season pack can lose episodes. On NZBGet 25.4 or newer, Settings → Downloading offers to switch it off.
- **Categories.** `mm-movies`, `mm-tv` and, for anime, `mm-anime`, or your own names, set for each kind of library under Settings → Downloading, each with its `DestDir` inside that library's folder, at `.mediaman-incoming/<category>`: for example `/media/films/.mediaman-incoming/mm-movies`. On NZBGet 25.4 or newer, that page can add missing ones for you.

NZBGet and mediaman see the library folders under the same paths, and user 1000 can write in them and in what NZBGet puts there. Downloads are then renamed into place, not copied. If NZBGet must see them elsewhere, give both paths under Settings → Quality & Files → Finished downloads.

Then, in Settings:

1. **Downloading**: connect NZBGet, unless you did during setup (the storage panel's Activity tab reads it too), and add each Newznab indexer by its URL and API key. Give an indexer its expiry date and mediaman emails the admins 30, 14 and 7 days before it, once [email is set up](#email). **Try a real download** on the same page proves the whole way.
2. **Quality & Files**: open each Plex library and set the folder its new titles go in, the lowest and highest quality worth having, and where upgrades stop. Language, file sizes and refused words are optional. Nothing downloads for a library until it is set up.

## Moving from Sonarr or Radarr

mediaman replaces them, and Prowlarr. It copies your titles, what you still want, root folders, quality profiles and blocked releases, moving no file and only reading the apps. Add indexers and NZBGet yourself, and check the quality rules under Quality & Files: custom formats do not carry over. Before mediaman starts downloading, stop the apps searching and let NZBGet's queue empty.

At first start, on the setup page, open Coming from Sonarr or Radarr? and choose Yes, bring it all over. An install already set up that still has their addresses saved gets Bring the library in under Settings → Overview. Or from the command line, in a shell that has their keys:

```bash
read -rs MEDIAMAN_MIGRATE_SONARR_KEY; export MEDIAMAN_MIGRATE_SONARR_KEY
read -rs MEDIAMAN_MIGRATE_RADARR_KEY; export MEDIAMAN_MIGRATE_RADARR_KEY
docker compose exec -e MEDIAMAN_MIGRATE_SONARR_KEY -e MEDIAMAN_MIGRATE_RADARR_KEY mediaman \
  mediaman-migrate-arr --sonarr-url http://sonarr:8989 --radarr-url http://radarr:7878
```

That only reports; add `--apply` to do it. Shows need the TMDB token saved first. Where the apps see a folder under another path, add `--root-map /tv=/media/tv`, once for each. To look around before anything is downloaded, start with `MEDIAMAN_ENGINE=shadow`; `--refresh` then brings the copy up to date just before you switch it `on`.

## People

Under Users & Access in Settings, press Add user; new people choose their own password when they first sign in. A viewer can watch, search, ask for titles, see downloads and picks, and download evicted titles again, and sees only their own History. An admin can do everything: settings, storage, keeping a title for 7, 30 or 90 days or for good, deleting, cancelling downloads, and everyone's History.

```bash
docker compose exec mediaman mediaman-create-user --role viewer
docker compose exec mediaman mediaman-unlock-user maren
```

Five wrong passwords in a row from one address lock that name there for 15 minutes, ten for an hour and fifteen for 24 hours. Fifty wrong passwords for one name from all addresses within 24 hours slow sign-in to that name to one try every 30 seconds, except from an address used in the last 180 days or a browser it signed in with in that time (a cookie, `__Host-known_device`, that signs nobody in and ends when the password changes). The second line lifts both locks.

## Https and a reverse proxy

Give the proxy's address to mediaman so it knows who is really asking, and turn HSTS on once every request is https:

```yaml
      MEDIAMAN_TRUSTED_PROXIES: 172.18.0.5
      # MEDIAMAN_HSTS_ENABLED: "true"
```

The proxy, or a CDN in front, must not buffer or cache the video: mediaman sends `Cache-Control: no-store, no-transform` and `X-Accel-Buffering: no`. In nginx, inside your `server` block:

```nginx
location / {
    proxy_pass http://mediaman:8282;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}

location ~ ^/api/(watch/stream|cast)/ {
    proxy_pass http://mediaman:8282;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;
    proxy_read_timeout 1h;
    proxy_send_timeout 1h;
    access_log off;
}
```

`access_log off` keeps out of the log the addresses TVs stream at; those play without signing in for up to 6 hours, so turn the log off for `/api/cast/` in any other proxy too.

### Post-quantum key exchange

`X25519MLKEM768` keeps recorded traffic private from a later quantum computer; current Chrome, Edge, Firefox and Safari offer it. The proxy must accept it: Caddy 2.10+ does (keep `x25519mlkem768` if you set `curves`); Traefik 3.4.2+ does (3.4.2, or 2.11.26+ on the 2.11 line, with Go 1.24+; remove a `curvePreferences` list or keep `X25519MLKEM768` in it on 3.5+); nginx does with OpenSSL 3.5+, where `ssl_ecdh_curve X25519MLKEM768:X25519:prime256v1:secp384r1;` may be set — older OpenSSL refuses that name and nginx will not start. Check with:

```bash
openssl s_client -connect mediaman.example.com:443 -groups X25519MLKEM768 </dev/null 2>/dev/null | grep 'Negotiated TLS1.3 group'
```

It says `Negotiated TLS1.3 group: X25519MLKEM768`. Only the key exchange changes; the certificate stays as it is.

## Eviction

mediaman keeps disks full and makes room only when a download would leave a disk with less than it keeps free. It evicts titles, the longest untouched first, and stops as soon as there is room. It never evicts a kept title, one being watched or one that arrived today, and by default only titles your indexers still have. Anyone can download an evicted title again, with one press.

![A download needs room. mediaman lines up the titles that could go, longest untouched first. If they cover it, it evicts only what is needed, all inside MEDIAMAN_DELETE_ROOTS, and the download goes on. If not, nothing is evicted and the download waits. Anyone can download an evicted title again. Delete on Watch removes files only inside the roots too.](images/how-it-works.svg)

mediaman deletes only inside the folders you name, as the container sees them, `:`-separated. Without them it cannot upgrade, delete or evict:

```yaml
      MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv
```

`/`, `/media`, `/data`, `/mnt`, `/srv`, `/home` and system folders are refused as roots, and one refused root stops all eviction. Each library also needs its folder under Libraries & Paths; a library with none is never evicted from. Automatic eviction is a switch under Cleanup, off until you turn it on (changing it asks for your password).

| Setting, under Cleanup | Default | What it does |
|---|---|---|
| Automatic eviction | Off | On or Off |
| Keep free on each disk | 20 GB | What a disk keeps free, plus room for what is arriving |
| Most to evict in a day | 250 GB | Per disk. A download needing more waits; an admin can press Allow more today in the storage panel. Can be switched off. |
| Only evict what can be downloaded again | On | Skips titles your indexers no longer have, or with a hand-picked copy |

Libraries on one disk share one line and one keep-free amount; each disk keeps its own free space. When a download cannot be covered, it waits, and its card says Waiting for space; the same happens when mediaman cannot tell which disk it will land on or cannot trust a disk (an unplugged drive, say). Admins see this in the storage panel, opened from the meter on Watch. A film larger than the free space is fetched only once its room has been made. Better copies mediaman fetches by itself never evict anything: they wait until the disk has room to spare. If a disk has not given the space back ten minutes after an eviction (a snapshot can hold it), nothing more goes from it until it does.

A download held for want of room has Make room on its row in Downloads, for admins, also with Automatic eviction off. It shows exactly which titles would go; press Delete and it removes those within a minute, and never another in their place. (With Automatic eviction on, that goes on beside it by its own rules.) Meanwhile that room is kept: any other download or new request waits for room of its own. One that was kept, watched or changed since stays, and if the rest is then not enough, nothing more goes and the row says what is missing. What it removes counts toward the daily limit but is not held back by it.

Only admins keep or delete a title.

## TVs

Open `/tv` at mediaman's address in the TV's browser, for example `https://mediaman.example.com/tv`, and enter the code it shows at `/pair` on a phone or computer where you are signed in. The TV is then yours and needs no password; your TVs are on your Profile, where you can rename and unpair them.

Press Play on, on a film's page or in the player, to choose a TV, AirPlay or Chromecast.

### AirPlay

Safari on an iPhone, iPad or Mac, and a TV with AirPlay that can open mediaman's address. Nothing to turn on. The player it was started in must stay open: leaving that page stops it. Volume is on the TV's own remote.

### Chromecast

Chrome, or a browser built on it such as Edge, on a computer or an Android device, mediaman over https, and a TV with Chromecast or Google Cast that can open that address. It carries on when you leave the page, steered from that browser.

It is off until an admin turns on Allow Chromecast, under TVs & Casting in Settings. Turning it on lets in:

- Google's Cast script from gstatic.com, running inside mediaman with the signed-in person's powers;
- it loads only on Watch and Downloads, when someone opens Play on in such a browser or while a Chromecast plays, never on Settings, Profile, History or sign-in;
- Google sees that person's internet address and mediaman's address;
- Google's player on the TV gets the film's title and a ticket for that one film, never anyone's sign-in.

Turning it off stops no playing Chromecast: stop it there first. AirPlay and paired TVs do not need it.

## The AI, and what it is sent

With an AI key, these go to the provider chosen in the AI card, OpenAI or Anthropic, never with an account's name:

- for each person's picks: the titles they played (in Plex's apps too, once linked), their picks of the last 30 days and, for the server's owner once linked, their Plex stars; then the titles it proposed, with year, TMDB description and draft reason, to choose from. Mixing them sends the same data again, with each candidate's type and which played title led to it;
- for the new and popular picks everyone sees: those of the last 30 days and the titles it proposed likewise, and nothing of what anyone watched;
- when somebody asks the AI in search: their question, or the name and year of a title they want more like, plus on narrowing the answer its titles and the narrowing chosen;
- unless they turn off Use my history on their Profile: for their picks, their searches, ratings, requests and how their plays went; and with each question and once a day on opening search, their searches and the titles they played, liked and disliked.

AI recommendations under General & Schedule turns both kinds of picks off. A mark as watched is not sent on its own; once marked, an already played title is sent as finished and a started one as played.

Each person may ask 20 questions a day, and everyone together makes 100 calls; both are under the AI card's Limits and extras, and 0 turns asking off. Plex gets no watched marks, progress or history from mediaman. Trailers play from youtube-nocookie.com; Play trailers on hover, in a preview's More menu, turns them off in that browser.

## Backup, update, roll back

Everything is in the `mediaman-data` volume. Keep the key (`/data/secret.key` or the one you set) in a file of its own, apart from the database backup, such as in a password manager: whoever has both can read the passwords and tokens in Settings. Stop mediaman first:

```bash
docker compose stop
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman tar czf /backup/mediaman-data.tgz --exclude=./secret.key -C /data .
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman tar czf /backup/mediaman-key.tgz -C /data ./secret.key
docker compose start
```

Move `mediaman-key.tgz` away from `mediaman-data.tgz`. To put both back, into a new volume or an old one:

```bash
docker compose down
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman sh -c 'rm -rf /data/* && tar xzf /backup/mediaman-data.tgz -C /data && tar xzf /backup/mediaman-key.tgz -C /data'
docker compose up -d
```

With no `/data/secret.key` (the key set yourself from the first start), leave out the second `docker run` line and the `&& tar xzf /backup/mediaman-key.tgz -C /data` at the end of the line restoring it.

To update, back up, then:

```bash
docker compose pull && docker compose up -d
```

Upgrading from a version that worked through Sonarr and Radarr:

- **Let "another copy" swaps finish before you upgrade.** One still under way through Sonarr or Radarr blocks new ones until the previous version finishes it, or you remove the apps' settings under Settings → Overview.
- **Move your library in first** ([how](#moving-from-sonarr-or-radarr)). Until each app whose address is saved is brought in, mediaman deletes and evicts nothing. Then stop both. If you no longer use them, remove their settings under Settings → Overview.
- **NZBGet categories.** Add `mm-movies`, `mm-tv` and `mm-anime`, each with its folder ([Downloading](#downloading)).
- **Eviction** stays on if it was running; otherwise it is off until you turn it on under Cleanup.

There are no version numbers: `latest` is the newest build, and each one is also tagged with the date it was built (`2026.12.19`) and `sha-` with its full commit. To go back, set `image: ghcr.io/rossetv/mediaman:sha-<commit>`, put back both backup files from before the update, and run `docker compose up -d`.

mediaman does not start on a database too old for it; the error names the image(s) to start to bring it up to date (amd64 only).

### Change the key

To change the key, keep the old one beside the new one for a while: what you entered in Settings, and links in emails already sent, keep working. If the key is in `mediaman.key`, steps 2, 3 and 5 are under [Change a key kept in a file](#change-a-key-kept-in-a-file).

1. Back up, as above.
2. If the key is the one in `/data/secret.key`, with no `.env` yet, make one that holds the old key and a new one:

   ```bash
   old=$(docker compose exec -T mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key') && [ -n "$old" ] && [ ! -e .env ] && (umask 077 && printf "MEDIAMAN_SECRET_KEY=%s\nMEDIAMAN_SECRET_KEY_PREVIOUS=%s\n" "$(openssl rand -hex 32)" "$old" > .env) && echo ok
   ```

   It prints `ok` when it made the file. If you already keep the key in `.env`, rename `MEDIAMAN_SECRET_KEY` there to `MEDIAMAN_SECRET_KEY_PREVIOUS` and add a new key:

   ```bash
   echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" >> .env
   ```

3. If your `docker-compose.yml` has `env_file:`, as the longer one in the repository does, skip this. Otherwise add two lines under `environment:`. In the file under [Start it](#start-it):

   ```yaml
         MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY}
         MEDIAMAN_SECRET_KEY_PREVIOUS: ${MEDIAMAN_SECRET_KEY_PREVIOUS:-}
   ```

   In a file whose lines there begin with `-`:

   ```yaml
         - MEDIAMAN_SECRET_KEY=${MEDIAMAN_SECRET_KEY}
         - MEDIAMAN_SECRET_KEY_PREVIOUS=${MEDIAMAN_SECRET_KEY_PREVIOUS:-}
   ```

4. Start it again and encrypt Settings with the new key:

   ```bash
   docker compose up -d
   docker compose exec mediaman mediaman-rotate-key
   ```

   It names the settings it changed, changes all or none, and can run again. Until then the log warns that settings are still under the old key. If `/data/secret.key` exists, copy the new key into it afterwards, as under [Advanced](#advanced).

5. After 181 days, remove the `MEDIAMAN_SECRET_KEY_PREVIOUS` line from `.env` and run `docker compose up -d`. Keep `.env` backed up; links made with the old key then stop working (unsubscribe links and email pictures last up to 181 days, download links 14 days).

If you forget, the old key stops opening links 181 days after mediaman first started with it, and the log asks you to remove it; what you entered in Settings still reads with it, so you are never locked out of Settings. If the old key leaked, do step 5 straight after step 4: links in emails already sent then stop working. Backups made before still open with the old key, so if one leaked too, also change the tokens and keys you entered in Settings.

### Change a key kept in a file

In place of step 2, move the old key aside and make a new one:

```bash
[ ! -e mediaman.key.previous ] && mv mediaman.key mediaman.key.previous && (umask 077 && openssl rand -hex 32 > mediaman.key) && echo ok
```

It prints `ok` when it made both files. If it prints nothing and `mediaman.key` is still there, `mediaman.key.previous` is left from an earlier change: move it, with the backups it opens, somewhere safe, and run the line again. If `mediaman.key` is gone, `mv mediaman.key.previous mediaman.key` puts the old key back. If `id -u` is not 1000, `sudo chown 1000 mediaman.key`.

In place of step 3, give mediaman the old file as a second secret:

```yaml
services:
  mediaman:
    environment:
      MEDIAMAN_SECRET_KEY_FILE: /run/secrets/mediaman_key
      MEDIAMAN_SECRET_KEY_PREVIOUS_FILE: /run/secrets/mediaman_key_previous
    secrets:
      - mediaman_key
      - mediaman_key_previous

secrets:
  mediaman_key:
    file: ./mediaman.key
  mediaman_key_previous:
    file: ./mediaman.key.previous
```

In step 5, remove the `MEDIAMAN_SECRET_KEY_PREVIOUS_FILE` line and the `mediaman_key_previous` lines you added, and run `docker compose up -d`. Keep `mediaman.key.previous` with the backups made before step 4: they open only with it.

## Hosts it calls

Behind a filtering proxy, allow:

- `plex.tv`, to sign in with Plex
- `api.themoviedb.org`, `image.tmdb.org`, `api.tvmaze.com` (episode lists), `thexem.info` and `raw.githubusercontent.com` (scene and anime numbering)
- `m.media-amazon.com`, `images.amazon.com` (posters)
- your indexers, and whatever host their NZB links point at, which may be another one
- what you set up: `www.omdbapi.com`; `api.openai.com` or `api.anthropic.com`; `api.mailgun.net`, `api.eu.mailgun.net` or `email.<region>.amazonaws.com`

With `HTTPS_PROXY` set, list Plex and NZBGet in `NO_PROXY`. SMTP connects directly.

## Environment

| Variable | Default | What it does |
|---|---|---|
| `MEDIAMAN_SECRET_KEY` | none: `/data/secret.key` on first start | 64+ hex or 43+ URL-safe base64 characters; a weak one stops the start |
| `MEDIAMAN_SECRET_KEY_FILE` | none | A file holding the key, in place of `MEDIAMAN_SECRET_KEY` and `/data/secret.key` ([The key in a file](#the-key-in-a-file)); both stops the start |
| `MEDIAMAN_SECRET_KEY_PREVIOUS` | none | The old key, only while [changing the key](#change-the-key) |
| `MEDIAMAN_SECRET_KEY_PREVIOUS_FILE` | none | A file holding the old key, in place of `MEDIAMAN_SECRET_KEY_PREVIOUS` |
| `MEDIAMAN_DELETE_ROOTS` | none: nothing deleted | Folders mediaman may delete from, `:`-separated |
| `MEDIAMAN_ENGINE` | `on` | Downloading. `off` switches downloads off; `shadow` is a dry run that records what it would grab. In both, nothing at all is evicted or deleted, Delete on Watch included |
| `MEDIAMAN_FORCE_SECURE_COOKIES` | `Secure`, `false` in the compose above | `false` allows signing in over plain http and turns HSTS off |
| `MEDIAMAN_TRUSTED_PROXIES` | none | Reverse proxy addresses, comma-separated |
| `REQUESTS_CA_BUNDLE` | the public CAs in the image | The CAs trusted for https to your services and the internet |

[`.env.example`](../.env.example) has the rest: port, data folder, allowed hosts, HSTS and others. A longer [compose file](../docker-compose.yml), with limits and a build from source, needs Compose 2.24+; on older Compose remove its `env_file` block or replace it with `env_file: .env` and an empty `.env`.

## Limits

- iPhone and iPad need iOS 17.1 or later.
- No choice of audio or subtitles in the browser: Plex's saved choice is used, and a chosen subtitle is drawn into the picture.
- Quality is Automatic (Original for plain H.264 up to 1080p and 20 Mbps with no subtitle chosen), or a step from 1080p down to 480p.
- One process; a worker count above 1 stops the start.
- On a disk shared with downloads, a very fast download can fill it before room is made (checked every minute); NZBGet then pauses its queue until you resume it.
- Downloading is Usenet through NZBGet only; no torrents.

## When something is wrong

`docker compose logs mediaman` says why it did not start.

| What you see | What to do |
|---|---|
| Signing in brings the sign-in page back | The cookie needs https: see [Sign in](#sign-in) |
| Every request is refused | `MEDIAMAN_ALLOWED_HOSTS` does not hold the name you use |
| `/readyz` answers 503 | The key is not this database's, or the scheduler has not started |
| Nothing downloads | No TMDB token, indexer or NZBGet (Settings → Downloading says which), or a library not set up under Quality & Files |
| Nothing is evicted | `MEDIAMAN_DELETE_ROOTS` unset; no library folder under Libraries & Paths; a folder refused (the log says which); Automatic eviction Off; or no title can be downloaded again |
| The video stalls behind a proxy | It buffers: see [Https](#https-and-a-reverse-proxy) |
| One person's wrong passwords stop every device signing in, and the log says every client comes from one address | All devices arrive as that address. If it is your proxy, put it in `MEDIAMAN_TRUSTED_PROXIES`; with no proxy and a container on a bridge network, run it with `network_mode: host` |

`/healthz` answers 200 while the process runs.
