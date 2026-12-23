# Downloads

You need NZBGet, a Newznab indexer and a free TMDB token. There are no torrents.

![NZBGet unpacks a film into the incoming folder of its category. mediaman renames it into its own folder in the library, tells Plex and empties the incoming folder.](images/folders.svg)

## 1. Set up NZBGet

| Setting | Value |
|---|---|
| Login | the control or restricted one, not add-only |
| `KeepHistory` | above 0 |
| Unpacking | on |
| `RenameAfterUnpack` | off, or season packs can lose episodes |
| Categories | `mm-movies`, `mm-tv`, `mm-anime` |
| Each category's `DestDir` | `<library folder>/.mediaman-incoming/<category>` |

On NZBGet 25.4 or newer, mediaman sets the last three itself.

NZBGet sees another path? Once connected, Settings → Quality & Files asks where mediaman finds it.

## 2. Tell mediaman

1. **Settings → Downloading**: connect NZBGet and add each indexer by URL and API key. With an expiry date, admins get an email 30, 14 and 7 days before.
2. **Settings → Quality & Files**: for each library, choose the folder for new titles, the lowest and highest quality, and where upgrades stop. Nothing downloads for a library until you do.

![The Downloads panel: Marrow at 40 percent, Tallow Hill at 72 percent, and Windward up next.](images/downloads.webp)

"Isn’t connected" means a library folder is empty or gone where it held titles before. Its disk is taken to be away: nothing downloads there, nothing counts as deleted, and it goes on by itself once the disk is back. If you emptied it yourself, choose the folder again in Settings, Quality & Files.

A download that says it waits for space goes on by itself once there is room. [Storage](storage.md) says when titles are evicted to make it.

## Coming from another app

If another app looks after your films or series, mediaman can take over from it. It copies your titles, wanted list, folders, quality profiles and blocked releases. It moves no files and changes nothing in that app.

1. During first-time setup, open **Coming from another app?** and choose **Bring your library from another app**. Give its address and API key; **Add another app** takes a second one. mediaman finds your folders by itself, and asks only where it can't tell.
2. Add your indexers and NZBGet, and check the quality rules: custom formats do not come over.
3. Switch the other app off once mediaman says you can: until then, both may download the same title.

From the command line, once TMDB is connected, with one `--url` for each app:

```bash
read -rs MEDIAMAN_IMPORT_KEY; export MEDIAMAN_IMPORT_KEY
read -rs MEDIAMAN_IMPORT_KEY_2; export MEDIAMAN_IMPORT_KEY_2
docker compose exec -e MEDIAMAN_IMPORT_KEY -e MEDIAMAN_IMPORT_KEY_2 mediaman \
  mediaman-import --url http://192.168.1.20:8000 --url http://192.168.1.20:8001
```

This only reports; add `--apply` to do it. If the apps see a folder elsewhere, add `--root-map /tv=/media/tv` for each.

To look around before anything downloads, start with `MEDIAMAN_ENGINE: off`. Run the command with `--refresh` just before you switch to `on`.
