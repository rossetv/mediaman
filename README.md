# mediaman

mediaman is a home for a Plex library. Watch your films and shows in the browser, find what to watch next, and ask for what is missing. Disks stay full of media: when one needs room for a new download, mediaman evicts what has gone untouched longest, and anyone can download it again.

<img src="docs/images/watch.webp" alt="The Watch page: a film to go on with over its own picture, with Resume and Details, and under it a row of films and shows, each with how much is left.">

## Watch

Rest the pointer on a poster and it opens into a preview with the trailer. Everyone has their own place in every title, kept in mediaman and never written to Plex.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/preview-still.webp">
  <img src="docs/images/preview.webp" alt="The pointer rests on a film's poster. It grows into a preview with the year, the length, the score and Play, the trailer starts, and it folds back as the pointer leaves.">
</picture>

## Play

Skip the intro, jump from chapter to chapter, or run along the bar to see where you are going. The film comes through mediaman, so the browser never talks to Plex.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/player-still.webp">
  <img src="docs/images/player.webp" alt="The player: Skip intro is pressed and the film goes on after its titles. The pointer runs along the bar and a small frame shows each place, with the chapter's name and the time.">
</picture>

When the credits start, it asks how it was, and the next episode is one press away.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/credits-still.webp">
  <img src="docs/images/credits.webp" alt="As the credits start, a card asks how the film was: Strong no, Not for me, I like it, I love it. I love it is pressed, and the card says it counts most in your picks.">
</picture>

Reduce loud sounds levels the sound on the server, so it holds for every device and the browser does nothing extra.

## Find

Say how long you have tonight, and it offers what fits: what you are partway through, the next episode, then what you have not seen.

<img src="docs/images/search.webp" alt="The open search: How long have you got tonight, with 2 h chosen and six titles ready to play that fit, each with its year and how long it runs or has left.">

Or ask in your own words. What you have comes first, then what you could ask for.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/ask-still.webp">
  <img src="docs/images/ask.webp" alt="Something kind and funny for a tired evening is typed and asked. Six titles come back, each with one line on why it fits: four ready to watch, and two that are not in the library, marked Download.">
</picture>

## Picks and ratings

Each person gets picks of their own, each with its reason. Your ratings are yours alone to see, and the picks follow them.

<img src="docs/images/picks.webp" alt="The Recommended for you row, with one pick open: a documentary that is not in the library, with Download and why it was picked: nine people and weather, you watched Northering twice.">

## Collections

Open one film of a series to see the others, and fetch the missing ones together.

<img src="docs/images/collection.webp" width="680" alt="Part of a film's page: its collection of four films, three of them in the library, with a button to download the missing one.">

## On the TV

Open `/tv` in the TV's browser and type the code it shows into your phone. That TV is then yours: press Play on a TV, on a film's page or in the player, and choose it. While that TV plays, the phone is its remote, and you can lock it or put it away.

A TV can be paired with several people. When two of you watch something on it together, say so on the remote: it asks “Watching with someone?” as you start a title, and whoever else is paired with the TV can say “Me too” on theirs. From then on that title's place is kept for each of you, whoever presses Play, on any TV you are both paired with, and the TV and your remotes name you both while it plays. What either of you watched before, or watches elsewhere, on a phone or on a TV the other is not paired with, stays your own.

Play on also lists AirPlay and Chromecast, which need no pairing:

- AirPlay: Safari on an iPhone, iPad or Mac, and a TV with AirPlay, such as an Apple TV. The player must stay open: leaving it stops the film.
- Chromecast: Chrome, or a browser built on it, on a computer or an Android device, mediaman opened over https, and a TV with Chromecast or Google Cast. It is off until an admin turns on Allow Chromecast in Settings, under TVs & Casting, since it loads Google's Cast script into mediaman's pages. The [install guide](docs/install.md#chromecast) says what that lets in.

Either way the TV must be able to open mediaman's address.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/tv-still.webp">
  <img src="docs/images/tv.webp" alt="A film on a TV, and beside it a phone with the remote: pause, ten seconds back and forward, volume, chapters and quality. Pause is pressed on the phone and the film pauses on the TV, then goes on.">
</picture>

## Storage

Nothing is deleted on a calendar. When a disk needs room for something new, mediaman evicts titles, the longest untouched first, only as many as it takes and by default only ones Radarr or Sonarr can download again. Anyone can find an evicted title under Evicted in All titles and download it again with one press, and the weekly email lists what was evicted. Admins can keep a title so it is never evicted.

<img src="docs/images/evicted.webp" alt="All titles with the Evicted filter selected, 14 titles: dark, colour-drained posters in two rows, each marked Evicted and named, with how long ago it went and a Download again button under it. Seasons show as S2, S1–2 and S1–3; The Long Coast, with one season evicted, is among them.">

The meter in the bar shows admins what is available: free space plus what could be evicted if needed. Open it for what stays, what is reclaimable, what was evicted and what is happening now. Eviction is off until you name the folders it may delete from, and it skips a library with no folder set under Libraries & Paths.

<img src="docs/images/storage.webp" width="430" alt="The storage panel: 1.17 TB available of 1.6 TB, a bar of movies, TV shows, anime, other files and free space with reclaimable parts hatched, three figures for what stays, what is reclaimable and what is free, and a row for each kind.">

## History

Admins see who watched, asked for and kept what, and what mediaman evicted and scanned. Everyone else sees only what they did themselves.

<img src="docs/images/history.webp" width="680" alt="History: a day's events, such as a film started, one finished, one kept and one downloaded, each with who and when. Above are a search, a chip for each kind of event, and filters by person, title and day.">

## Profile

Choose a picture, change your own email and password, link your Plex account (what you play in Plex apps then shapes your picks), see where you are signed in and sign out your other devices, rename or unpair your TVs, and say whether the AI may use your searches, ratings and requests and how your plays went.

<img src="docs/images/profile.webp" width="400" alt="The Picture panel of a profile: Upload a photo, or pick one of ten drawn portraits.">

## Run it

In a new folder, make a `docker-compose.yml`, with your own folder in place of `/path/to/your/media`, mounted at the path Plex uses for it:

```yaml
services:
  mediaman:
    image: rossetv/mediaman
    container_name: mediaman
    restart: unless-stopped
    ports:
      - "8282:8282"
    environment:
      MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY:?run the line that makes .env}
    volumes:
      - mediaman-data:/data
      - /path/to/your/media:/media

volumes:
  mediaman-data:
    name: mediaman-data
```

Then, in that folder, make the key, start [`rossetv/mediaman`](https://hub.docker.com/r/rossetv/mediaman) and create the first admin:

```bash
[ -f .env ] || (umask 077 && echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" > .env)
docker compose up -d
docker compose exec mediaman mediaman-create-user
```

Keep `.env`: your settings cannot be read without its key. If you later [move the key to a file](docs/install.md#the-key-in-a-file), keep that file instead. Open `http://localhost:8282` in Chrome or Firefox; for Safari or another machine, see [Sign in](docs/install.md#sign-in). Then [connect Plex and the rest](docs/install.md#connect-your-services). The guide also covers https, eviction, TVs, backups and updates, and [moving from `docker run`](docs/install.md#moving-from-docker-run).

mediaman is under the [MIT licence](LICENSE). To change it, see [CONTRIBUTING.md](CONTRIBUTING.md); to report a security problem, [SECURITY.md](SECURITY.md).
