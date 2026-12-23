# Backup and updates

![The database goes into mediaman-data.tgz, on a backup disk. The key goes into mediaman-key.tgz, in a password manager.](images/backup.svg)

## Back up

```bash
docker compose stop
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman tar czf /backup/mediaman-data.tgz --exclude=./secret.key -C /data .
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman tar czf /backup/mediaman-key.tgz -C /data ./secret.key
docker compose start
```

Then move `mediaman-key.tgz` somewhere else. If you [set your own key](keys.md) from the start, there is no `secret.key`: skip that line, and keep your key safe instead.

## Restore

This replaces everything in the volume:

```bash
docker compose down
docker run --rm -u 0 -v mediaman-data:/data -v "$PWD":/backup ghcr.io/rossetv/mediaman sh -c 'rm -rf /data/* && tar xzf /backup/mediaman-data.tgz -C /data && tar xzf /backup/mediaman-key.tgz -C /data'
docker compose up -d
```

With your own key, leave out `&& tar xzf /backup/mediaman-key.tgz -C /data`.

## Update

Back up, then:

```bash
docker compose pull && docker compose up -d
```

If your database is too old, mediaman does not start, and the log names the image to run first.

## Go back

There are no version numbers. Each build is tagged with its date (`2026.12.19`) and its commit (`sha-<commit>`). Set the one you want, then restore the backup you made before the update:

```yaml
    image: ghcr.io/rossetv/mediaman:sha-<commit>
```

If a library folder still holds a hidden `.mediaman-deleted` folder, delete it yourself: older builds leave it there.

## Coming from a version that used Sonarr and Radarr

1. Let any "another copy" swap finish before you update.
2. [Bring your library in](downloads.md#moving-from-sonarr-or-radarr) under Settings → Overview. Until then mediaman deletes and evicts nothing.
3. Add the [NZBGet categories](downloads.md#1-set-up-nzbget).
4. Stop Sonarr and Radarr, and remove their settings under Settings → Overview.
