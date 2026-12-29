# Disk space

Nothing is deleted on a calendar. Titles go only when a download needs the room.

![Titles stand in line, untouched longest first. Kept titles, ones being watched, new ones and ones with no copy left are skipped. If enough can go, only those go; if not, nothing goes and the download waits. Anyone can download an evicted title again.](images/eviction.svg)

## Turn it on

1. Name the folders mediaman may delete from in `docker-compose.yml`. Without them it cannot upgrade, delete or evict:

   ```yaml
         MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv
   ```

   Name library folders, not a whole disk: one refused entry, such as `/media` or `/mnt`, stops all eviction.
2. Give each library its folder, as mediaman sees it, in Settings → Libraries. [Plex sees another path?](install.md#folders)
3. Switch on **Automatic eviction** in Settings → Disk space.

| In Disk space | Default |
|---|---|
| Automatic eviction | off |
| Keep free on each disk | 20 GB |
| Most per disk each day | 250 GB |
| Only evict what can be downloaded again | on |

The last two defaults are under **More**. Type a new amount to keep free and mediaman shows which titles would go, before you press **Save**. Any other change that would evict titles names them and asks first.

![Disk space: the room available, what each kind of title takes, the titles next to go, each with Keep, and the room on each disk.](images/storage.webp)

Disk space also opens from the meter at the top of the home page.

## Good to know

- Only admins can keep a title, for 7, 30 or 90 days or for good, or delete one. Deleting a kept title in the web app ends its keep, though a show's stays while a season of it is still to come. Nothing else deletes a kept title.
- A file that changed since Plex last read it stays until Plex has scanned it again.
- With automatic eviction off, a download that does not fit waits until you delete something.
- An automatic upgrade never evicts anything. It waits for spare room.
- If a disk gives no space back after an eviction (a snapshot can hold it), nothing more goes from it until it does.
- On ZFS and btrfs, keep about a tenth of the pool free.
