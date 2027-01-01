# mediaman

A home for your Plex library. Watch in the browser or on the TV, find what to watch next, and ask for what is missing.

![You press Download on a show. mediaman picks the best copy from your own indexers, makes room if no disk has room, NZBGet downloads it, mediaman files it and tells Plex, and you watch.](docs/images/how-it-works.svg)

![The home page: a film to go on with over its own picture, with Resume and Details, and under it the titles you are in the middle of.](docs/images/watch.webp)

| | |
|---|---|
| ![An answer to “something quiet for a rainy evening”: a top pick with its reason, and rows of titles by style.](docs/images/search.webp) | ![The TV’s home page, with a row of titles to go on with.](docs/images/tv.webp) |
| **Ask in your own words.** What you own comes first. | **Watch on the TV.** Your phone is the remote. |
| ![Downloads: posters of titles on the way, one opened to say that it waits for space, with its buttons, and under it the indexers.](docs/images/downloads.webp) | ![Disk space: the room available, what each kind of title takes, the titles next to go, each with Keep, and each disk with its speed and room.](docs/images/storage.webp) |
| **See what is coming.** Press a poster for more. | **Share your disks.** Films, TV and anime use all of them. |

## Run it

You need Docker and Plex. In a new folder, save this as `docker-compose.yml`, with your own folder in place of `/path/to/your/media`:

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
      # The only folders mediaman may delete from.
      MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv
    volumes:
      - mediaman-data:/data
      # On the right, best the path Plex uses for the same folder.
      - /path/to/your/media:/media

volumes:
  mediaman-data:
    name: mediaman-data
```

```bash
docker compose up -d
docker logs mediaman     # shows your setup code
```

Open `http://<host>:8282` from your home network within 30 minutes and type the code. The page walks you through the rest.

More than one disk, or might have one day? Give mediaman the folder above them: [Several disks](docs/storage.md#several-disks).

## Where next

| I want to | Read |
|---|---|
| Finish setting up, add people | [Install](docs/install.md) |
| Download films and shows, or bring your library from another app | [Downloads](docs/downloads.md) |
| Add or take out a disk, or make room | [Disk space](docs/storage.md) |
| Watch on a TV | [TVs](docs/tv.md) |
| Open it from outside, over https | [Https](docs/https.md) |
| Back up, update, go back | [Backup](docs/backup.md) |
| Know what leaves my house | [Privacy](docs/privacy.md) |
| Ask Claude to do it | [Claude](docs/claude.md) |
| Look up a setting, or fix a problem | [Reference](docs/reference.md) |
| Change the code | [Contributing](CONTRIBUTING.md) |
| Report a security problem | [Security](SECURITY.md) |

GPL-3.0-or-later: see [LICENSE](LICENSE).
