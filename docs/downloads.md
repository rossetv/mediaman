# Downloads

You need NZBGet, a Newznab indexer and a free TMDB token. There are no torrents.

![Each disk has a folder for each library. mediaman picked the disk Flash for a film: NZBGet unpacks it into the incoming folder of the category mm-movies-flash there, and mediaman renames it into its own folder on the same disk, tells Plex and empties the incoming folder. TV and anime on Flash have mm-tv-flash and mm-anime-flash.](images/folders.svg)

## 1. Set up NZBGet

| Setting | Value |
|---|---|
| Login | the control or restricted one, not add-only |
| `KeepHistory` | above 0 |
| Unpacking | on |
| `RenameAfterUnpack` | off, or season packs can lose episodes |
| Categories | `mm-movies`, `mm-tv`, `mm-anime` |
| Each category's `DestDir` | `<library folder>/.mediaman-incoming/<category>` |

On NZBGet 25.4 or newer, mediaman sets the last three itself. For each disk you [add](storage.md#add-a-disk) it makes categories of its own, such as `mm-movies-flash`.

NZBGet sees another path? Once connected, give the folder both names on NZBGet's page, under **Folders with two names**.

## 2. Tell mediaman

1. **Settings → Downloads**: connect NZBGet and add each indexer by address and API key. With a **Paid until** date, admins get an email 30, 14 and 7 days before.
2. **Settings → Libraries**: for each library, choose the quality. Its lowest, highest and where upgrades stop are under **More**. Nothing downloads for a library until you set it up.

![Downloads. On the way: The Hollow Archive in 12 minutes, Paper Lanterns waiting for space, The Tin Lighthouse waiting, Northern Reach still looking. Paper Lanterns is opened: 8 GB more is needed, with Make room in Disk space, Other copies, Open the film and Stop. Under it, Found on lists the indexers.](images/downloads.webp)

"Isn’t connected" means a library folder is empty or gone where it held titles before. Its disk is taken to be away: nothing downloads there, nothing counts as deleted, and it goes on by itself once the disk is back. Emptied it yourself? Press **Use it as it is** on the library's page. See [When a disk goes away](storage.md#when-a-disk-goes-away).

A download that says it waits for space goes on by itself once there is room. [Disk space](storage.md) says when titles are evicted to make it.

## Coming from another app

If another app looks after your films or series, mediaman can take over from it. It copies your titles, wanted list, folders, quality profiles and blocked releases. It moves no files and changes nothing in that app.

1. During first-time setup, open **Coming from another app?** and choose **Bring your library from another app**. Give its address and API key; **Add another app** takes a second one. mediaman finds your folders by itself, and asks only where it can't tell.
2. Add your indexers and NZBGet, and check the quality rules: custom formats do not come over.
3. Switch the other app off once mediaman says you can: until then, both may download the same title.

To look around before anything downloads, start with `MEDIAMAN_ENGINE: off`.
