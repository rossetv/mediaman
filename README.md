# mediaman

A home for your Plex library: watch in the browser, find what to watch next, and ask for what is missing. It downloads through NZBGet, and when a disk needs room evicts what has gone untouched longest.

<img src="docs/images/watch.webp" alt="The Watch page: a film to go on with over its own picture, with Resume and Details, and under it a row of films and shows, each with how much is left.">

## Watch and play

Rest the pointer on a poster for a preview with the trailer. Each person keeps their own place in every title, in mediaman and never in Plex. Skip the intro, jump by chapter, level out loud sounds, and go to the next episode from the credits. The video comes through mediaman, so the browser never talks to Plex.

## Find

Say how long you have tonight for what fits, or ask in your own words: what you have comes first, then what you could ask for. Everyone gets picks of their own, each with its reason, and their ratings stay private.

## Ask and it downloads

Press Download and mediaman searches your own Newznab indexers, picks a release by your quality rules, hands it to NZBGet, files it in your library and tells Plex. It fetches new episodes, upgrades and retries failures. Sonarr, Radarr and Prowlarr are not needed; setup [brings their library across](docs/install.md#moving-from-sonarr-or-radarr).

## On the TV

Open `/tv` in the TV's browser and type its code at `/pair` on your phone: press Play on that TV, and your phone is its remote. Two people can watch one TV together and each keep their place. AirPlay and Chromecast work too, without pairing.

## Storage

Nothing is deleted on a calendar. When a disk needs room, the longest untouched titles go, by default only ones your indexers still have; each has Download again, and admins can keep a title. Eviction starts on once you name the folders mediaman may delete from; turn it off under Cleanup.

## Run it

You need Plex, and to download, NZBGet, a Newznab indexer and a free TMDB token. In a new folder, make a `docker-compose.yml`, with your own folder in place of `/path/to/your/media`, mounted at the path NZBGet uses for it (Plex may use another):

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

Then start [`ghcr.io/rossetv/mediaman`](https://github.com/rossetv/mediaman/pkgs/container/mediaman) and read its setup code:

```bash
docker compose up -d
docker logs mediaman
```

Open `http://<host>:8282`, type the code, and make the admin account there. The code works for 30 minutes after start, from your home network. mediaman makes its secret key in `/data`; back it up apart from the data, as [the guide](docs/install.md#backup-update-roll-back) says. The [install guide](docs/install.md) covers the rest: NZBGet, indexers and profiles, https, eviction, TVs, backups and updates.

To ask Claude to find, request and play from your library, see [Use mediaman from Claude](docs/claude.md).

mediaman is GPL-3.0-or-later under [LICENSE](LICENSE). To change it, see [CONTRIBUTING.md](CONTRIBUTING.md); to report a security problem, [SECURITY.md](SECURITY.md).
