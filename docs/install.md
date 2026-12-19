# Installing mediaman

- [What you need](#what-you-need)
- [Start it](#start-it)
- [Connect your services](#connect-your-services)
- [People](#people)
- [Https and a reverse proxy](#https-and-a-reverse-proxy)
- [Eviction](#eviction)
- [TVs](#tvs)
- [The AI, and what it is sent](#the-ai-and-what-it-is-sent)
- [Backup, update, roll back](#backup-update-roll-back)
- [Environment](#environment)
- [Limits](#limits)
- [When something is wrong](#when-something-is-wrong)

## What you need

Docker with Compose on an amd64 or arm64 machine, and a Plex Media Server that mediaman can reach, with its token. Everything else is optional:

![mediaman needs Plex; Radarr, Sonarr, NZBGet, email (Mailgun, Amazon SES or SMTP), TMDB, OMDb and an AI (OpenAI or Claude) are optional. It keeps its database in /data and evicts from the media mount.](images/connections.svg)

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
    volumes:
      - mediaman-data:/data
      - /path/to/your/media:/media

volumes:
  mediaman-data:
    name: mediaman-data
```

Put your own folder in place of `/path/to/your/media`, and mount it at the path Plex uses for it: where Plex's libraries are under `/mnt/films`, write `/mnt/films:/mnt/films`, and under `environment:` add `MEDIAMAN_MEDIA_PATH: /mnt/films`, where the weekly email then reads its disk figures.

```bash
docker compose up -d
docker logs mediaman
```

Open `http://<host>:8282` in a browser, and set it up there: the first person in makes the admin account, then connects Plex and the rest.

### Sign in

The first time, the page asks for a setup code. It is in the output of `docker logs mediaman`:

- It works for 30 minutes after mediaman starts. After too many wrong tries a new one is printed a minute later; `docker compose restart mediaman` prints one at once.
- The code is what protects setup, so open the page from your home network by its IP address, as in `http://192.168.1.20:8282`, or by a name in `MEDIAMAN_ALLOWED_HOSTS`, if you set it: mediaman then refuses an address not in it. Setup refuses any other name, and a proxy mediaman is not told to trust. It works only until the first admin exists.

The password needs 12 characters or more, with three of lowercase, uppercase, digits and symbols, or 20 or more as a phrase of several words. One that is common, holds the username, repeats a few characters or is mostly a run such as 12345 is refused.

mediaman makes its secret key in `/data/secret.key` on first start. It encrypts the tokens and passwords you enter in Settings, and without it they cannot be read. Back it up on its own, apart from the database, as under [Backup, update, roll back](#backup-update-roll-back): whoever holds one backup with both can read them.

Behind https, delete the `MEDIAMAN_FORCE_SECURE_COOKIES` line and run `docker compose up -d`: the session cookie is then `Secure` and named `__Host-session_token`. With the line, it is `session_token`, as a browser takes a `__Host-` cookie only when it is `Secure`.

### Advanced

**Your own key.** Set `MEDIAMAN_SECRET_KEY` under `environment:` and it wins over `/data/secret.key`:

```bash
echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" > .env
```

with `MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY}` under `environment:`. To keep it out of `docker inspect`, see [The key in a file](#the-key-in-a-file).

If `/data/secret.key` holds a different key, the log warns at each start: without the variable, mediaman would use the file's key and could not read your settings. Once Settings shows your services, copy the key in use, from `MEDIAMAN_SECRET_KEY` or the file `MEDIAMAN_SECRET_KEY_FILE` names, into the file:

```bash
docker compose exec -T mediaman sh -c 'k=${MEDIAMAN_SECRET_KEY:-}; [ -z "$k" ] && [ -n "${MEDIAMAN_SECRET_KEY_FILE:-}" ] && k=$(cat "$MEDIAMAN_SECRET_KEY_FILE"); [ -n "$k" ] && echo "$k" > /data/secret.key && echo ok'
```

**An admin from the command line**, without the setup page:

```bash
docker compose exec mediaman mediaman-create-user
```

It asks for the username and password. `--username NAME` skips the first question, `--password-stdin` reads the password from a pipe, and `--role viewer` makes a viewer. [People](#people) has the rest.

**A reverse proxy.** Give mediaman the proxy's address with `MEDIAMAN_TRUSTED_PROXIES`, so the home-network check sees who is really asking; see [Https and a reverse proxy](#https-and-a-reverse-proxy).

### The key in a file

`docker inspect` shows a container's environment, and with it the key. To keep it out, give mediaman the key as a file. With mediaman running, copy its key, from `MEDIAMAN_SECRET_KEY` or else the `/data/secret.key` it made, into `mediaman.key`:

```bash
[ ! -e mediaman.key ] && (umask 077 && docker compose exec -T mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key' > mediaman.key) && [ -s mediaman.key ] && echo ok
```

It prints `ok` only when it made the file and the file holds a key. If it prints nothing, stop here and change nothing else. If `mediaman.key` was there already, do not touch it: it may be the only copy of your key. If the line made it but left it empty, `[ -s mediaman.key ] || rm mediaman.key` removes it only while it is empty; then look at why `docker compose exec` failed.

mediaman runs as user 1000 and must be able to read the file. If `id -u` does not print 1000, run `sudo chown 1000 mediaman.key`.

In `docker-compose.yml`, replace the `MEDIAMAN_SECRET_KEY` line if there is one, and add `secrets:` under `mediaman:` and at the end of the file:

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

Then, if `.env` holds a `MEDIAMAN_SECRET_KEY` line, put `#` in front of it, so it is kept but not used, and run `docker compose up -d`. With both set, mediaman does not start. Once you have signed in and Settings shows your services, remove that line. Keep `mediaman.key` safe, and back it up apart from the data volume. The copy in `/data/secret.key` is no longer read; leave it.

### Moving from `docker run`

If you started mediaman with `docker run`, do not make a new key: the database opens only with the one your container has, from `MEDIAMAN_SECRET_KEY` or `/data/secret.key`. Make a folder with the `docker-compose.yml` above, and in it:

- your own mounts, port and `-e` settings;
- `external: true` under `name: mediaman-data`. If your `/data` is mounted from elsewhere, use that in the file and in the backup line below;
- the network, if you gave `--network`: `networks: [media]` under `mediaman:`, and at the end of the file `networks:`, with `media: {external: true}` under it. `media` stands for its name.

If that folder already has a `.env`, rename it, and afterwards add back any other lines it held. Then, with mediaman running:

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

The last line keeps the old container from starting again by itself and taking the port. It stops at the first step that fails. If that was `docker compose up -d`, put the file right and run the last two lines again. If it was earlier and mediaman is stopped, `docker start mediaman` (after `docker rename mediaman-old mediaman`, if it was renamed already) and begin again. A `MEDIAMAN_SECRET_KEY` exported in your shell wins over `.env`: `unset` it first.

This `mediaman-data.tgz` holds the key as well. Once the new one works, delete it, and back up as under [Backup, update, roll back](#backup-update-roll-back).

To go back:

```bash
docker compose down
docker rename mediaman-old mediaman
```

If the new one had started, put the backup back now, with your own `/data` in place of `mediaman-data`:

```bash
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman sh -c 'rm -rf /data/* && tar xzf /backup/mediaman-data.tgz -C /data'
```

Then:

```bash
docker start mediaman
docker update --restart=unless-stopped mediaman
rm .env
```

If you gave `--restart` with another value, use that one in the `docker update` line.

Once you have signed in and Settings shows your services, `docker rm mediaman-old`. From then on you [update](#backup-update-roll-back) like everyone else.

## Connect your services

In Settings, under Integrations, fill in a service, save, and press Test.

| Service | You enter | It gives you |
|---|---|---|
| Plex | URL, token | The library, the video and what was watched. Needed. |
| TMDB | API Read Token | Search past your library, trending and popular rows, title pages, collections |
| Radarr, Sonarr | URL, API key | Asking for films and shows, downloading evicted ones again, checking a copy can still be found, and deleting titles they hold, by hand or by eviction |
| NZBGet | URL, user, password | How far a download has got |
| AI | An OpenAI or a Claude API key, and which of them answers | Picks, and asking in your own words |
| OMDb | API key | Ratings |
| Email | Mailgun, Amazon SES or SMTP, and its settings | The weekly email and download alerts |

URLs, all but Public URL, are as the container sees them: `http://plex:32400` for a container on the same Docker network, or the machine's own address. Public URL is optional: for Radarr and Sonarr it is the address your browser opens them at, for their links on Downloads. The browser never talks to Plex: mediaman passes the video on, and the token never leaves mediaman. Plex's help explains [how to find a token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).

Under Libraries & Paths choose the Plex libraries mediaman reads, and give each the path Plex has for it. Then press Sync now under General & Schedule, and they appear on Watch.

Also under General & Schedule, Base URL is the address people open mediaman at. The links in emails and the TV page are made from it.

### Email

Under Email, choose who sends it:

| Provider | You enter |
|---|---|
| Mailgun | domain, API key, from address |
| Amazon SES | region (as in `eu-west-1`), access key ID, secret access key, from address |
| SMTP | host, port, STARTTLS or TLS, user and password if the server asks for them, from address |

An install that had Mailgun set up before there was a choice keeps sending through Mailgun.

Amazon SES is reached through its v2 API. The access key needs only `ses:SendEmail`:

```json
{
  "Version": "2012-10-17",
  "Statement": [{ "Effect": "Allow", "Action": "ses:SendEmail", "Resource": "*" }]
}
```

For Amazon SES, Test confirms the keys and the region, and nothing more. Amazon SES says whether the key may send from the from address, and whether that address is verified, only when an email goes out, so the first email is the real test.

Mailgun and Amazon SES are reached over https, through `HTTPS_PROXY` when it is set. SMTP is not: it needs a direct connection to the mail server, and cannot go through an https proxy. SMTP always encrypts: STARTTLS (port 587) or TLS (port 465), and the server's certificate is checked against the same CAs as https, so `REQUESTS_CA_BUNDLE` below applies to it too.

### Https to your services

Over `http://`, the Plex token, the API keys and NZBGet's password cross your network as plain text. Over `https://` they do not:

- Plex has an https name of its own: your server's address with dashes, then its own code, as in `https://192-168-1-10.<code>.plex.direct:32400`. Its certificate is for that name, and mediaman trusts it already. `openssl s_client -connect 192.168.1.10:32400 </dev/null 2>/dev/null | openssl x509 -noout -subject` shows the code, in `*.<code>.plex.direct`. The name points at a home address, and some routers and DNS filters drop such answers to guard against DNS rebinding; then let them answer for `plex.direct`. With `MEDIAMAN_STRICT_EGRESS` on, mediaman refuses home addresses, so it refuses this name too.
- Radarr, Sonarr and NZBGet: the https address of a reverse proxy in front of them, or their own https if you have turned it on.

mediaman checks every certificate, and has no switch to skip that. A certificate from your own CA works once mediaman trusts it: make a file that holds the public CAs and yours, mount it, and name it in `REQUESTS_CA_BUNDLE`.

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

Then `docker compose up -d`. mediaman trusts only what is in that file, so without the public CAs TMDB, the AI and your mail provider stop working. Make it again after an update, so it holds the image's newest list.

## People

In Settings, under Users & Access, press Add user. New people choose their own password when they first sign in.

A viewer can watch, search, ask for films and shows, see downloads and picks, and download an evicted title again. Their History shows what they did themselves. An admin can do everything: settings, storage, keeping a title for 7, 30 or 90 days or for good, deleting, cancelling downloads, and everyone's History.

From the command line:

```bash
docker compose exec mediaman mediaman-create-user --role viewer
docker compose exec mediaman mediaman-unlock-user maren
```

The first line makes a viewer; leave out `--role viewer` for an admin. Five wrong passwords in a row from one address lock that name there for 15 minutes, ten for an hour and fifteen for 24 hours. Fifty wrong passwords for one name within 24 hours, from all addresses together, slow sign-in to that name to one try every 30 seconds. An address that name signed in from in the last 180 days is not slowed, and neither is a browser it signed in with in that time, wherever it is: the browser keeps a cookie, `__Host-known_device`, that signs nobody in and ends when the password changes. The second line lifts both.

## Https and a reverse proxy

Give the proxy's address to mediaman, so it knows who is really asking, and turn HSTS on once every request is https:

```yaml
      MEDIAMAN_TRUSTED_PROXIES: 172.18.0.5
      # MEDIAMAN_HSTS_ENABLED: "true"
```

The proxy, or a CDN in front of it, must not buffer or cache the video. mediaman sends `Cache-Control: no-store, no-transform` and `X-Accel-Buffering: no` with it. In nginx, inside your `server` block:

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

`access_log off` keeps out of the proxy's log the addresses TVs read their streams at. Those play without signing in, for up to 6 hours, so turn the log off for `/api/cast/` in any other proxy too.

### Post-quantum key exchange

Someone who records your traffic today may read it later, with a quantum computer. The key exchange `X25519MLKEM768` guards against that, and current Chrome, Edge, Firefox and Safari offer it. Your proxy has to accept it:

- Caddy 2.10 or later does. If you set `curves`, keep `x25519mlkem768` in it.
- Traefik 3.4.2 or later does, and 2.11.26 or later on the 2.11 line; `traefik version` shows the Go, which must be 1.24 or later. A `curvePreferences` list turns it off: remove the list, or, on Traefik 3.5 or later, keep `X25519MLKEM768` in it.
- nginx does when it runs with OpenSSL 3.5 or later; `nginx -V` names the OpenSSL. If your config has an `ssl_ecdh_curve` line, then, and only with OpenSSL 3.5 or later, make it `ssl_ecdh_curve X25519MLKEM768:X25519:prime256v1:secp384r1;`. Older OpenSSL does not know that name, and nginx will not start.

To check, with OpenSSL 3.5 or later on your own machine:

```bash
openssl s_client -connect mediaman.example.com:443 -groups X25519MLKEM768 </dev/null 2>/dev/null | grep 'Negotiated TLS1.3 group'
```

It says `Negotiated TLS1.3 group: X25519MLKEM768`. Chrome shows the key exchange too: in DevTools, open Privacy and security and choose the site. Only the key exchange changes: the certificate stays RSA or ECDSA, so this keeps what is sent private, and does not change how the server proves who it is.

## Eviction

mediaman keeps your disks full of media and makes room only when a disk needs it: a download is arriving and the disk would be left with less than it keeps free. It then evicts titles, the longest untouched first, and stops as soon as there is room. It never evicts a kept title, one being watched or one that arrived today, and by default only titles Radarr or Sonarr can find a copy of again. Anyone can download an evicted title again, with one press.

![A download needs room. mediaman lines up the titles that could go, longest untouched first. If they cover it, it evicts only what is needed, through Radarr or Sonarr where they hold the title and otherwise itself, all inside MEDIAMAN_DELETE_ROOTS, and the download goes on. If not, nothing is evicted and the download waits. Anyone can download an evicted title again. Delete on Watch goes through Radarr or Sonarr and does not check the roots.](images/how-it-works.svg)

Eviction is off until you name the folders it may delete from. Add your library folders as the container sees them, separated by `:`, and start mediaman again with `docker compose up -d`. The media mount must be writable by uid 1000.

```yaml
      MEDIAMAN_DELETE_ROOTS: /media/movies:/media/tv
```

`/`, `/media`, `/data`, `/mnt`, `/srv`, `/home` and the system's own folders are refused as roots, and one refused root stops all eviction.

Each library also needs its folder, under Libraries & Paths in Settings. A library with no folder is never evicted from, so a setup upgraded without folders set evicts nothing.

Automatic eviction is a switch under Cleanup in Settings. Off evicts nothing, and the storage panel's Reclaimable tab shows what would be reclaimable with it on. Changing these asks for your password.

| Setting, under Cleanup | Default | What it does |
|---|---|---|
| Automatic eviction | On | On or Off |
| Keep free on each disk | 20 GB | What a disk keeps free, plus room for what is arriving |
| Most to evict in a day | 250 GB | Per disk. A download that needs more waits, and an admin can press Allow more today in the storage panel. Can be switched off. |
| Only evict what can be downloaded again | On | Skips a title Radarr or Sonarr cannot find a copy of, or that has a hand-picked copy. Off, and cannot be turned on, with no Radarr or Sonarr. |

How it fits your disks:

- **Downloads on a disk of their own:** room is made on the library disk once a download is complete and waiting to import.
- **Downloads on the library's disk:** room is made as soon as the download starts moving, with allowance for unpacking. NZBGet and the others do not say where a download is written, so mediaman learns this from where earlier downloads were imported. Until one has been, it cannot tell, evicts nothing for that download and only the keep-free amount protects the disk.
- **One disk:** libraries on the same disk share one line and one keep-free amount.
- **Several library disks:** each disk has its own line and keeps its own free space.
- **No Radarr or Sonarr:** a disk is kept at its free amount, judged on its real free space every minute. An evicted title cannot be downloaded again from mediaman, so Automatic eviction starts Off until you turn it on.

When a download cannot be covered, nothing is evicted for it: it waits, and its card says Waiting for space. The same happens when mediaman cannot tell which disk a download will land on, or cannot trust a disk, for example an unplugged drive. Admins are told in the storage panel, opened from the meter on Watch.

Only admins keep a title, for 7, 30 or 90 days or for good. Eviction and an admin's Delete both ask Radarr or Sonarr to delete the files of a title they hold; mediaman itself removes only a title neither holds. Eviction deletes only inside the roots, whoever does the deleting. An admin's Delete does not look at the roots.

## TVs

Open `/tv` at mediaman's address in the TV's browser, for example `https://mediaman.example.com/tv`, and enter the code it shows at `/pair`, on a phone or computer where you are signed in. The TV is then yours, and needs no password. Your TVs are on your Profile, where you can rename and unpair them.

To play on any TV, press Play on, on a film's page or in the player. A paired TV is steered from a phone's remote. AirPlay and Chromecast are listed there too; neither needs pairing.

### AirPlay

Safari on an iPhone, iPad or Mac, and a TV with AirPlay. The TV reads the stream itself, by an address that needs no sign-in, so it must be able to open the address mediaman is open at. Nothing to turn on. It is steered from the player it was started in, which must stay open: leaving that page stops it. Volume is on the TV's own remote.

### Chromecast

Chrome, or a browser built on it such as Edge, on a computer or an Android device, mediaman opened over https, and a TV with Chromecast or Google Cast that can open that address. Other browsers show nothing of it. It carries on when you leave the page, and is steered from that browser.

It is off until an admin turns on Allow Chromecast, in Settings under TVs & Casting. Casting needs Google's Cast script, so turning it on lets in:

- That script, from gstatic.com, runs inside mediaman, and can do all that the person signed in there can.
- It loads only on Watch's pages and Downloads, when someone opens Play on in such a browser or while a Chromecast plays, and never on Settings, Profile, History or sign-in.
- Google sees that person's internet address and the address they open mediaman at.
- Google's player on the TV gets the film's title and a ticket for that one film, never anyone's sign-in.

Turning it off stops no Chromecast that is playing: stop it there first. AirPlay and paired TVs do not need it.

## The AI, and what it is sent

With an AI key, these go to the provider chosen in the AI card, OpenAI or Anthropic, never with the name of an account:

- for each person's picks: the titles they played (in Plex's apps too, once they link their account), their picks of the last 30 days and, for the server's owner, their Plex stars once linked. Then the titles it proposed, with year, TMDB description, and draft reason, to choose from. To mix them, the same data about the person goes again, with each candidate's type (film or show) and which of their played titles led to it;
- for the new and popular picks everyone sees: those of the last 30 days, and the titles it proposed in the same way. Nothing of what anyone watched;
- when somebody asks the AI in search: their question, or the name and year of the title they want more like. When they narrow the answer, also its titles and the narrowing they chose;
- unless they turn off Use my history on their Profile:
  - for their picks: their searches, ratings, requests and how their plays went, such as finished, watched again or left part way;
  - with each question, and once a day as they open search, for the phrases to try: their searches and the titles they played, liked and disliked.

AI recommendations, under General & Schedule, turns both kinds of picks off. A mark as watched is not sent on its own. Once a title is marked, one already played is sent as finished, and one only started is sent as played.

Each person may ask 20 questions a day, and everyone together makes 100 calls. Both are under the AI card's Limits and extras in Settings, and 0 turns asking off.

Plex gets no watched marks, progress or history from mediaman. Trailers play from youtube-nocookie.com; Play trailers on hover, in a preview's More menu, turns them off in that browser.

## Backup, update, roll back

Everything is in the `mediaman-data` volume. Keep the key mediaman made (`/data/secret.key`) in a file of its own, somewhere other than the database backup, such as a password manager: whoever has both can read the passwords and tokens in Settings. If you set the key yourself, in `.env` or `mediaman.key`, keep that apart the same way. Stop mediaman first:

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

With no `/data/secret.key`, as when you set the key yourself from the first start, leave out the second `docker run` line, and the `&& tar xzf /backup/mediaman-key.tgz -C /data` at the end of the line that puts it back.

To update, back up, then:

```bash
docker compose pull && docker compose up -d
```

There are no version numbers: `latest` is the newest build, and each one is also tagged with the date it was built (`2026.12.19`) and `sha-` with its full commit. To go back, set `image: ghcr.io/rossetv/mediaman:sha-<commit>`, put back both backup files from before the update, and run `docker compose up -d`.

mediaman does not start on a database too old for it. The error names the image to start once, or the two to start in order, to bring it up to date; they are for amd64 only.

### Change the key

To change the key, for example because someone else may have seen it, keep the old one beside the new one for a while. What you entered in Settings, and the links in emails already sent, then keep working. If the key is in `mediaman.key`, as under [The key in a file](#the-key-in-a-file), steps 2, 3 and 5 are under [Change a key kept in a file](#change-a-key-kept-in-a-file).

1. Back up, as above.
2. If the key is the one mediaman made in `/data/secret.key`, with no `.env` yet, make one that holds the old key and a new one:

   ```bash
   old=$(docker compose exec -T mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key') && [ -n "$old" ] && [ ! -e .env ] && (umask 077 && printf "MEDIAMAN_SECRET_KEY=%s\nMEDIAMAN_SECRET_KEY_PREVIOUS=%s\n" "$(openssl rand -hex 32)" "$old" > .env) && echo ok
   ```

   It prints `ok` when it made the file. If you already keep the key in `.env`, rename `MEDIAMAN_SECRET_KEY` there to `MEDIAMAN_SECRET_KEY_PREVIOUS`, then add a new key:

   ```bash
   echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" >> .env
   ```

3. If your `docker-compose.yml` has `env_file:`, as the longer one in the repository does, skip this step. Otherwise add two lines under `environment:`. In the file under [Start it](#start-it):

   ```yaml
         MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY}
         MEDIAMAN_SECRET_KEY_PREVIOUS: ${MEDIAMAN_SECRET_KEY_PREVIOUS:-}
   ```

   In a file whose lines there begin with `-`:

   ```yaml
         - MEDIAMAN_SECRET_KEY=${MEDIAMAN_SECRET_KEY}
         - MEDIAMAN_SECRET_KEY_PREVIOUS=${MEDIAMAN_SECRET_KEY_PREVIOUS:-}
   ```

4. Start it again, and encrypt what you entered in Settings with the new key:

   ```bash
   docker compose up -d
   docker compose exec mediaman mediaman-rotate-key
   ```

   It names the settings it changed. It changes all of them or none, and you can run it again. Until it has run, the log warns that settings are still under the old key. If `/data/secret.key` is there, copy the new key into it afterwards, as under [Advanced](#advanced).

5. After 181 days, remove the `MEDIAMAN_SECRET_KEY_PREVIOUS` line from `.env` and run `docker compose up -d`. The new key stays in `.env` from now on, so back `.env` up too. Links made with the old key then stop working. Unsubscribe links and pictures in emails last up to 181 days, and download links 14 days.

If you forget, the old key stops opening links on its own 181 days after mediaman first started with it, and the log asks you to remove it. What you entered in Settings still reads with it after that, so you are never locked out of Settings.

Until then, the old key still makes links that mediaman accepts. If it leaked, do step 5 straight after step 4: links in emails already sent then stop working. Backups made before still open with the old key, so if one of them leaked too, also change the tokens and keys you entered in Settings, at each service.

### Change a key kept in a file

In place of step 2, move the old key aside and make a new one:

```bash
[ ! -e mediaman.key.previous ] && mv mediaman.key mediaman.key.previous && (umask 077 && openssl rand -hex 32 > mediaman.key) && echo ok
```

It prints `ok` when it made both files. If it prints nothing and `mediaman.key` is still there, `mediaman.key.previous` is left from an earlier change: move it, with the backups it opens, somewhere safe, and run the line again. If `mediaman.key` is gone, `mv mediaman.key.previous mediaman.key` puts the old key back.

If `id -u` does not print 1000, run `sudo chown 1000 mediaman.key`.

In place of step 3, give mediaman the old file as a second secret. In `docker-compose.yml`:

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

## Environment

| Variable | Default | What it does |
|---|---|---|
| `MEDIAMAN_SECRET_KEY` | none: mediaman makes `/data/secret.key` on first start | 64 or more hex characters, or 43 or more of URL-safe base64. A weak one stops the start. |
| `MEDIAMAN_SECRET_KEY_FILE` | none | A file that holds the key, in place of `MEDIAMAN_SECRET_KEY` and `/data/secret.key`: see [The key in a file](#the-key-in-a-file). Setting both stops the start. |
| `MEDIAMAN_SECRET_KEY_PREVIOUS` | none | The old key, only while you [change the key](#change-the-key). It must be as strong, and not the same. |
| `MEDIAMAN_SECRET_KEY_PREVIOUS_FILE` | none | A file that holds the old key, in place of `MEDIAMAN_SECRET_KEY_PREVIOUS`. Setting both stops the start. |
| `MEDIAMAN_DELETE_ROOTS` | none: nothing is evicted | Folders eviction may delete from, separated by `:` |
| `MEDIAMAN_FORCE_SECURE_COOKIES` | always `Secure`; `false` in the compose file above | `false` allows signing in over plain http, and turns HSTS off |
| `MEDIAMAN_TRUSTED_PROXIES` | none | Addresses of your reverse proxies, separated by commas |
| `REQUESTS_CA_BUNDLE` | the public CAs in the image | A file of the CAs mediaman trusts for https to your services and the internet; see [Https to your services](#https-to-your-services) |

[`.env.example`](../.env.example) describes the rest: port, data folder, allowed hosts, HSTS and others seldom needed. Add one under `environment:` to use it. A longer [compose file](../docker-compose.yml), with limits and a build from source, is in the repository; it needs Docker Compose 2.24 or later. On older Compose, remove its `env_file` block, or replace it with the line `env_file: .env` and create an empty `.env`.

## Limits

- iPhone and iPad need iOS 17.1 or later.
- In the browser there is no choice of audio or subtitles: what Plex has saved for the title is used, and a chosen subtitle is drawn into the picture.
- Quality is Automatic, Original for plain H.264 up to 1080p and 20 Mbps with no subtitle chosen, or a step from 1080p down to 480p.
- mediaman runs as one process; a worker count above 1 stops the start.
- On a disk shared with downloads, a very fast download can fill the disk before room is made, since it checks every minute. NZBGet then pauses its queue until you resume it.
- Without Radarr or Sonarr, an evicted title cannot be downloaded again from mediaman.

## When something is wrong

`docker compose logs mediaman` says why it did not start.

| What you see | What to do |
|---|---|
| Signing in brings the sign-in page back | The cookie needs https: see [Sign in](#sign-in) |
| Every request is refused | `MEDIAMAN_ALLOWED_HOSTS` does not hold the name you use |
| `/readyz` answers 503 | The key is not the one of this database, or the scheduler has not started |
| Nothing is evicted | `MEDIAMAN_DELETE_ROOTS` is not set; no library has a folder under Libraries & Paths; or one of its folders is refused (the log says which); or Automatic eviction is Off; or no title can be downloaded again |
| The video stalls behind a proxy | It buffers: see [Https](#https-and-a-reverse-proxy) |
| One person's wrong passwords stop every device signing in, and the log says every client comes from one address | All devices arrive as that address. If it is your proxy, put it in `MEDIAMAN_TRUSTED_PROXIES`; with no proxy, and mediaman in a container on a bridge network, run it with `network_mode: host` |

`/healthz` answers 200 while the process runs.
