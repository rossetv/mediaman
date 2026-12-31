# Install

![To watch, you need Plex. To download, add NZBGet, a Newznab indexer and a free TMDB token. Email, an AI and OMDb are optional. mediaman keeps its database and key in /data and sees your media at the same path as Plex.](images/connections.svg)

Start it as the [README](../README.md#run-it) shows, on an amd64 or arm64 machine.

## Folders

It is simplest when Plex, NZBGet and mediaman see your media under the **same path**, and user 1000 must be able to write to it. If Plex has your films in `/mnt/films`:

```yaml
    environment:
      MEDIAMAN_DELETE_ROOTS: /mnt/films
      MEDIAMAN_MEDIA_PATH: /mnt/films    # for the disk figures in the weekly email
    volumes:
      - /mnt/films:/mnt/films
```

If you have several disks, or may add one later, give mediaman the folder above them instead: see [Several disks](storage.md#several-disks).

**Renamed or moved a library's folder?** Put the new path in `docker-compose.yml` too, in `MEDIAMAN_DELETE_ROOTS` (and `volumes`, if the mounted folder changed), and run `docker compose up -d`. If NZBGet sees the same paths as mediaman, change the `DestDir` of that library's categories to match. Then choose the new folder in Plex. mediaman goes along at its next library sync, on each disk; if it can't, the library's page says so.

**Plex sees another path?** One installed on the host often does. Choose each library's folder, as mediaman sees it, in setup. For a library added later whose folder it does not find, its page asks under **Where mediaman sees it**, until the library is set up. Give the folder of that library alone: it refuses another library's folder, or a whole disk that holds them. The next library sync looks for some of Plex's files there and matches the two. A library stays unmatched, so Delete refuses its titles and none is evicted, when:

- it has no folder for new titles, only **Where its files are**;
- fewer than half of those files are in the folder, at the same place and of the same size;
- one of the two paths is inside the other, or you typed Plex's path as **Where its files are**;
- two of Plex's folders would be one folder of yours.

## First sign-in

1. Open `http://<host>:8282` by its home-network address and type the code from `docker logs mediaman`. Expired? `docker compose restart mediaman` prints a new one.
2. Make the admin account. The password needs 12 characters of mixed kinds, or a phrase of 20.
3. Connect your services on the one page that lists them, in any order. Once Plex is connected you can leave; the rest waits in Settings, where a line says what is left to set up.

| Service | You enter |
|---|---|
| Plex | URL and [token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) |
| TMDB | API Read Token |
| NZBGet and indexers | see [Downloads](downloads.md) |
| AI | an OpenAI or Claude API key; see [Privacy](privacy.md) |
| Email | Mailgun, Amazon SES (needs only `ses:SendEmail`) or SMTP |
| OMDb | API key |

Write URLs as the container sees them, such as `http://plex:32400`. Set **Web address** under Settings → Connections: links in emails are made from it, and passkeys belong to it. To sign in to Plex again or use another server, open **Plex** there.

**Your first passkey.** Once the Web address is an [https](https.md#passkeys) name, sign out, then sign in at that address. mediaman takes each admin through making a passkey (Face ID, Touch ID, Windows Hello or a security key) and saving eight recovery codes. Without https you sign in with your password, and can add an authenticator app in Profile → Security.

## People

Add them in Settings → People with **Add a person**. They choose their own password at first sign-in. In Profile → Security they can add a passkey or an authenticator app.

Press somebody there to open their page:

- **Ask for titles** says who may ask. It is on until you switch it off, and then they can't ask in the app, from the weekly email, on a TV or through Claude.
- **Sign out** signs them out of every browser, phone, TV and connected Claude at once. Their password stays the same.

| | Viewer | Admin |
|---|---|---|
| Watch, search, ask for titles, download again | ✓ | ✓ |
| Own history and picks | ✓ | ✓ |
| Keep, delete, cancel downloads | | ✓ |
| Settings and storage | | ✓ |

Or from the command line:

```bash
docker compose exec mediaman mediaman-create-user --role viewer
docker compose exec mediaman mediaman-unlock-user maren   # after too many wrong passwords
docker compose exec mediaman mediaman-reset-sign-in maren # lost passkeys and recovery codes
```

## Your own key

mediaman makes its secret key by itself. To set your own, or keep it in a file, see [The secret key](keys.md#your-own-key).

## Change the key

Keep the old key beside the new one for 181 days: see [Change the key](keys.md#change-the-key).
