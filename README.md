# mediaman

A home for your Plex library: watch films and shows in the browser, find what to watch next, and ask for what is missing. When a disk needs room for a new download, mediaman evicts what has gone untouched longest, and anyone can download it again.

<img src="docs/images/watch.webp" alt="The Watch page: a film to go on with over its own picture, with Resume and Details, and under it a row of films and shows, each with how much is left.">

## Watch and play

Rest the pointer on a poster for a preview with the trailer. Each person keeps their own place in every title, in mediaman and never in Plex. Skip the intro, jump by chapter, or run along the bar to see where you are going; the video comes through mediaman, so the browser never talks to Plex. Reduce loud sounds levels the sound on the server, for every device. When the credits start, a card asks how it was, and the next episode is one press away.

## Find

Say how long you have tonight for what fits: what you are partway through, the next episode, then what you have not seen. Or ask in your own words: what you have comes first, then what you could ask for. Everyone gets picks of their own, each with its reason, and their ratings stay private to them.

## On the TV

Open `/tv` in the TV's browser and type its code at `/pair` on your phone. That TV is then yours: press Play on it, and your phone is its remote. Two people paired with one TV can say they are watching together and each keep their own place. AirPlay and Chromecast are listed in Play on too; neither needs pairing.

## Storage

Nothing is deleted on a calendar. When a disk needs room, mediaman evicts titles, the longest untouched first, only as many as it takes, and by default only ones Radarr or Sonarr can find again. Evicted titles sit under Evicted in All titles with Download again one press away; admins can keep a title. Eviction is off until you name the folders it may delete from.

## Run it

In a new folder, make a `docker-compose.yml`, with your own folder in place of `/path/to/your/media`, mounted at the path Plex uses for it:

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

Then start [`ghcr.io/rossetv/mediaman`](https://github.com/rossetv/mediaman/pkgs/container/mediaman) and read its setup code:

```bash
docker compose up -d
docker logs mediaman
```

Open `http://<host>:8282`, type the code, and make the admin account there. The code works for 30 minutes after start, from your home network. mediaman makes its secret key in `/data`; back it up apart from the data, as [the guide](docs/install.md#backup-update-roll-back) says. The [install guide](docs/install.md) covers the rest: connecting Plex and the others, https, eviction, TVs, backups and updates.

To ask Claude to find, request and play from your library, see [Use mediaman from Claude](docs/claude.md).

mediaman is GPL-3.0-or-later under [LICENSE](LICENSE). To change it, see [CONTRIBUTING.md](CONTRIBUTING.md); to report a security problem, [SECURITY.md](SECURITY.md).
