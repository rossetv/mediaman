# Disk space

Nothing is deleted on a calendar. Titles are evicted only when a download needs the room and no disk has it, when a fast disk has too little [room for new titles](#room-for-new-titles) and the others are full, or when you take a disk out and agree to it.

![Flash, Archive and Garage: while one has room the new title goes there. When none has, the disk whose titles have been untouched longest gives them up, longest first, skipping kept ones, ones being watched and ones with no copy left. If enough can go, only those go; if not, nothing goes and the download waits. A solid state disk beside slower ones keeps room ready, for which titles make way only as new ones come. Anyone can download an evicted title again.](images/eviction.svg)

## Turn it on

1. Name the folders mediaman may delete from in `docker-compose.yml`. Without them it cannot upgrade, delete or evict:

   ```yaml
         MEDIAMAN_DELETE_ROOTS: /media/films:/media/tv
   ```

   Name library folders, not a whole disk: one refused entry, such as `/media` or `/mnt`, stops all eviction.
2. Switch on **Automatic eviction** in Settings → Disk space.

| In Disk space | Default |
|---|---|
| Automatic eviction | off |
| Keep free on each disk | 20 GB |
| Most per disk each day | 250 GB |
| Only evict what can be downloaded again | on |

The last two defaults are under **More**. Type a new amount to keep free and mediaman shows which titles would go, before you press **Save**. Any other change that would evict titles names them and asks first.

![Disk space: the room available, what each kind of title takes, the titles next to go, each with Keep, and each disk with its speed and room.](images/storage.webp)

Disk space also opens from the meter at the top of the home page.

## Several disks

Films, TV and anime share your disks, and mediaman picks the disk for each film and season. You don't choose.

![A new title goes to the fastest disk with room. When that disk fills up it moves to a slower one, and it is evicted only when the slower disks are full. Give mediaman the folder above your disks, /disks:/disks:rslave, holding media disks and nothing else.](images/disks.svg)

It measures each disk's speed itself. Each disk's card and page in Disk space show it: **Very fast** from 1 GB/s, **Fast** from 300 MB/s, **Medium** from 100 MB/s, **Slow** below that, or **Not measured yet**, which counts as the slowest. The fastest disk comes first. When the fastest one runs low, mediaman moves the titles untouched longest to the next fastest, and so on down, one speed at a time, keeping the original until the copy has been checked and nobody is watching it. It does not move them back. Once every disk is full, a new title lands where the longest untouched one went, unless a fast disk keeps [room for new titles](#room-for-new-titles).

A disk you already use for one library keeps to that library until you press **Use it for everything** on its page.

Renamed or moved a library's folder on a disk? [Tell mediaman and Plex](install.md#folders). mediaman follows it on each disk once Plex has the new one; if it can't, the library's page says so.

### Room for new titles

With automatic eviction on, a solid state disk beside slower disks keeps some room even once all are full, so that a new title still lands on it. As new titles come, older ones move down a disk. Once none of them fits on a slower disk, the longest untouched title on any disk is evicted, within the limits above. Over time about as much goes as comes: after a title larger than what came, none goes until as much has come. With no new titles, nothing goes for it.

- The room is a tenth of the disk, at least 50 GB and at most 200 GB, beyond what you keep free on each disk. On a small disk it is at most a quarter. Each disk's card in Disk space shows what it keeps free in all, and its page what that is made of.
- Only what mediaman downloads counts as new. Nothing goes for the room because your disks are full already, because you add a disk with titles on it or because other programs fill one. The room then comes back with your downloads, for which over time up to a quarter more goes than they bring: 100 GB of new titles give about 25 GB of it back.
- Of several solid state disks the fastest comes first. The room of the next one may be used up once all are full.
- A disk counts as solid state where mediaman measures 300 MB/s or more. No room is kept until every disk that is shared has been measured.

### Add a disk

1. Keep your new media disks in one folder, one that holds nothing else, and give mediaman that folder with `rslave`, at the same path on both sides. Keep the lines already under `volumes`: without them mediaman no longer finds what is in your libraries.

   ```yaml
       volumes:
         - /mnt/films:/mnt/films    # the lines you have stay
         - /disks:/disks:rslave     # add this one
   ```

   Give Plex and NZBGet the disk too, at the same path if you can.
2. Add the new disk's folders to `MEDIAMAN_DELETE_ROOTS`, such as `/disks/Garage/films:/disks/Garage/tv:/disks/Garage/anime`. mediaman makes folders named `films`, `tv` and `anime` (a second library of one kind takes its Plex name). Where one is missing from the list, the page names it.
3. Run `docker compose up -d`.
4. Open Settings → Disk space → **Add a disk**, pick it and press **Add this disk**.

mediaman makes the folders, adds them to your Plex libraries and sets up NZBGet. What is on the disk already stays as it is. Films and episodes in those `films`, `tv` and `anime` folders are in your library once Plex has scanned them; move others into them. Of a film or show found there that is new to mediaman, nothing more is downloaded until somebody asks for it on its page. Only a disk mediaman used before is tidied: where a film or episode on it was downloaded again meanwhile, the better copy stays and the other is deleted a day later. One in parts, or in several versions on that disk, is left alone.

- User 1000 must be able to write to the disk.
- NZBGet is set up only while nothing is downloading. Until then mediaman starts no download of its own, for up to six hours. It needs NZBGet 25.4 or newer.
- If Plex cannot find the disk, type its path under **Where Plex sees it** and press **Try again**.
- Until the disk is ready, **Don’t add it** undoes this, and what was on the disk stays.

**A disk given by itself** (`/disks/Garage:/disks/Garage`) also works, but costs you two things. Once unplugged, it is seen again only after a restart, and Compose may not start mediaman while its folder is missing.

**On a Mac** the folder above your drives is `/Volumes`, which holds every drive you plug in. To keep one from mediaman, give each media drive by itself. Two drives of the same size and nearly the same free space under one shared folder can look like one.

### Take a disk out

Open the disk in Disk space and press **Stop using it**. mediaman moves its titles to the other disks, then says when you can unplug it, and emails admins. What it cannot move, such as a video it does not know, stays and is named. **Keep using it** stops the move.

Where the other disks have too little room, it says how much does not fit and about how many titles it would evict, and asks first. Kept titles are never evicted, nor, while **Only evict what can be downloaded again** is on, titles with no copy to download; if those alone do not fit, it does not start.

A disk that lets nothing be deleted, such as one that has turned read-only, is emptied of what fits elsewhere; the rest is named, and nothing on it is evicted. You can delete a title that moved off it only once it is unplugged.

On a Mac, Eject can be refused while mediaman runs: `docker compose stop mediaman`, eject, then `docker compose up -d`. If you gave the disk by itself, remove its line from `docker-compose.yml` first.

A disk that gives errors gets no new titles. **Stop using it** moves what can still be read, and downloads the rest again to another disk. It names what it finds no copy of.

### When a disk goes away

Its titles can’t be played, and mediaman deletes, moves and downloads nothing because of it. With another disk to take it, anyone can press **Get it again** on a film or season to download a new copy there.

| When | What happens |
|---|---|
| After an hour | Admins are asked whether it is coming back (in Disk space, and by email). **Coming back** makes mediaman wait, however long |
| **Gone for good**, or no answer for a week after you are asked | Kept titles, and seasons that are partly on another disk, are downloaded again. If there is no room for them, the longest untouched titles on your other disks go, within the daily limit; with automatic eviction off, they wait until there is. The others leave the library until somebody asks for them. **Take it off** removes the disk from the list |
| You plug it back in | Its titles come back by themselves, even after it counted as gone. Of a title you now have twice, the better copy stays; the other is deleted a day later |

The week starts with that question and counts only while mediaman runs. You are asked only where every library on the disk has another disk too; otherwise mediaman just waits. After **Take it off**, add the disk again to get its titles back. On Linux, a disk that cannot be read at all counts as away. To see that each disk is there, mediaman reads a small file on it every minute, so disks that share the libraries do not go to sleep.

mediaman knows a shared disk by the marker it left on it or, if that is lost, by the files it recorded there. Anything else mounted in its place, even while mediaman was off, is another disk and is not touched; once the old one counts as gone, add the new one like any other, and it takes the old one off the list. A library with a single folder of its own takes whatever is mounted there.

### What you can lose

mediaman is not a backup: it holds one copy of each title. If a disk dies, a title that cannot be found for download again is gone.

### In Plex

- Once two disks are shared, mediaman turns off Plex's automatic trash emptying and empties the trash itself, only while every disk is there and working. While one is missing or giving errors, titles you delete can stay listed in Plex.
- Plex's own apps have no **Get it again**. Where a title has two copies, they start the first, even if its disk is away: pick the other version by hand.
- After a disk that counted as gone returns, Plex treats its titles as new: "date added" changes. Watch history and resume points stay.

## Good to know

- Only admins can keep a title, for 7, 30 or 90 days or for good, or delete one. Deleting a kept title in the web app ends its keep, though a show's stays while a season of it is still to come. Nothing else deletes a kept title.
- For a download, titles are evicted only from the disk it goes to. A show's last season on a disk goes first, even if later ones are on another disk.
- A title mediaman may not delete is passed over. Where a download waits, admins are told which folder mediaman can't write to.
- A file that changed since Plex last read it stays until Plex has scanned it again.
- With automatic eviction off, a download that does not fit waits until you delete something.
- An automatic upgrade never evicts anything. It waits for spare room.
- If a disk gives no space back after an eviction (a snapshot can hold it), nothing more goes from it until it does.
- On ZFS and btrfs, keep about a tenth of the pool free.
