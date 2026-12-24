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

**Plex sees another path?** One installed on the host often does. Choose each library's folder, as mediaman sees it, in setup or in Settings → Quality & Files. The next library sync looks for some of Plex's files there and matches the two. A library stays unmatched, so Delete refuses its titles and none is evicted, when:

- it has a folder only under Libraries & Paths;
- fewer than half of those files are in the folder, at the same place and of the same size;
- one of the two paths is inside the other, or you typed Plex's path under Libraries & Paths;
- two of Plex's folders would be one folder of yours.

After that sync, Settings → Libraries & Paths warns of it beside the folder.

## First sign-in

1. Open `http://<host>:8282` by its home-network address and type the code from `docker logs mediaman`. Expired? `docker compose restart mediaman` prints a new one.
2. Make the admin account. The password needs 12 characters of mixed kinds, or a phrase of 20.
3. Connect your services on the one page that lists them, in any order. Once Plex is connected you can leave; the rest waits in Settings → Overview.

| Service | You enter |
|---|---|
| Plex | URL and [token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) |
| TMDB | API Read Token |
| NZBGet and indexers | see [Downloads](downloads.md) |
| AI | an OpenAI or Claude API key; see [Privacy](privacy.md) |
| Email | Mailgun, Amazon SES (needs only `ses:SendEmail`) or SMTP |
| OMDb | API key |

Write URLs as the container sees them, such as `http://plex:32400`. Set **Web address** under Settings → General & Schedule: links in emails are made from it.

## People

Add them in Settings → Users & Access. They choose their own password at first sign-in.

| | Viewer | Admin |
|---|---|---|
| Watch, search, ask for titles, download again | ✓ | ✓ |
| Own history and picks | ✓ | ✓ |
| Keep, delete, cancel downloads | | ✓ |
| Settings, storage, everyone's history | | ✓ |

Or from the command line:

```bash
docker compose exec mediaman mediaman-create-user --role viewer
docker compose exec mediaman mediaman-unlock-user maren   # after too many wrong passwords
```

## Your own key

mediaman makes its secret key by itself. To set your own, or keep it in a file, see [The secret key](keys.md#your-own-key).

## Change the key

Keep the old key beside the new one for 181 days: see [Change the key](keys.md#change-the-key).
