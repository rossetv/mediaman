# Storage

Nothing is deleted on a calendar. Titles go only when a download needs the room.

![Titles stand in line, untouched longest first. Kept titles, ones being watched, new ones and ones with no copy left are skipped. If enough can go, only those go; if not, nothing goes and the download waits. Anyone can download an evicted title again.](images/eviction.svg)

## Turn it on

1. Name the folders mediaman may delete from in `docker-compose.yml`. Without them it cannot upgrade, delete or evict:

   ```yaml
         MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv
   ```

   Name library folders, not a whole disk: one refused entry, such as `/media` or `/mnt`, stops all eviction.
2. Give each library its folder, as mediaman sees it, in Settings → Libraries & Paths. [Plex sees another path?](install.md#folders)
3. Switch on **Automatic eviction** in Settings → Cleanup.

| In Cleanup | Default |
|---|---|
| Automatic eviction | off |
| Keep free on each disk | 20 GB |
| Most to evict in a day, per disk | 250 GB |
| Only evict what can be downloaded again | on |

![The storage panel: 1.17 TB available of 1.6 TB, split into what stays, what is reclaimable and what is free, for each library.](images/storage.webp)

The panel opens from the meter at the top of the home page.

## Make room by hand

A download waiting for space has **Make room** on its row in Downloads, for admins, even with automatic eviction off. It lists exactly what would go. Press Delete, and only those can go.

## Good to know

- Only admins can keep a title, for 7, 30 or 90 days or for good, or delete one.
- A file that changed since Plex last read it stays until Plex has scanned it again.
- An automatic upgrade never evicts anything. It waits for spare room.
- If a disk gives no space back after an eviction (a snapshot can hold it), nothing more goes from it until it does.
- On ZFS and btrfs, keep about a tenth of the pool free.
