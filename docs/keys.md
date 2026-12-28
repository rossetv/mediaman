# The secret key

mediaman makes its own key in `/data/secret.key`, and locks with it the passwords and tokens in Settings, and the secrets of authenticator apps. Most people only need to [back it up](backup.md).

## Your own key

```bash
echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" > .env
```

```yaml
    environment:
      MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY}
```

Do this before the first start. Later, [change the key](#change-the-key) instead, or mediaman cannot read its own settings.

If the log warns that `/data/secret.key` differs, and Settings → Connections shows your services, copy the key in use over it:

```bash
docker compose exec -T mediaman sh -c '[ -n "$MEDIAMAN_SECRET_KEY" ] && echo "$MEDIAMAN_SECRET_KEY" > /data/secret.key && echo ok'
```

## Keep it in a file

This hides the key from `docker inspect`. With mediaman running, copy its key out. It prints `ok`; if not, stop here:

```bash
[ ! -e mediaman.key ] && (umask 077 && docker compose exec -T mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key' > mediaman.key) && [ -s mediaman.key ] && echo ok
```

Replace any `MEDIAMAN_SECRET_KEY` line, here and in `.env`, with:

```yaml
services:
  mediaman:
    environment:
      MEDIAMAN_SECRET_KEY_FILE: /run/secrets/mediaman_key
    secrets:
      - mediaman_key

secrets:
  mediaman_key:
    file: ./mediaman.key
```

Then `docker compose up -d`. If `id -u` is not 1000, run `sudo chown 1000 mediaman.key` first.

## Change the key

![On day 0 you add a new key beside the old one and run mediaman-rotate-key. On day 181 you remove the old key.](images/keys.svg)

1. [Back up](backup.md).
2. Put both keys in `.env`. If there is no `.env` yet, this makes it and prints `ok`:

   ```bash
   old=$(docker compose exec -T mediaman sh -c 'k=$(printenv MEDIAMAN_SECRET_KEY); [ -n "$k" ] && echo "$k" || cat /data/secret.key') && [ -n "$old" ] && [ ! -e .env ] && (umask 077 && printf "MEDIAMAN_SECRET_KEY=%s\nMEDIAMAN_SECRET_KEY_PREVIOUS=%s\n" "$(openssl rand -hex 32)" "$old" > .env) && echo ok
   ```

   If there is one, rename `MEDIAMAN_SECRET_KEY` in it to `MEDIAMAN_SECRET_KEY_PREVIOUS`, then add a new key:

   ```bash
   echo "MEDIAMAN_SECRET_KEY=$(openssl rand -hex 32)" >> .env
   ```

3. Under `environment:` in `docker-compose.yml`:

   ```yaml
         MEDIAMAN_SECRET_KEY: ${MEDIAMAN_SECRET_KEY}
         MEDIAMAN_SECRET_KEY_PREVIOUS: ${MEDIAMAN_SECRET_KEY_PREVIOUS:-}
   ```

4. Start it, then lock Settings and the authenticator secrets with the new key:

   ```bash
   docker compose up -d
   docker compose exec mediaman mediaman-rotate-key
   ```

5. After 181 days, remove the `MEDIAMAN_SECRET_KEY_PREVIOUS` line from `.env` and run `docker compose up -d`.

**Did the old key leak?** Do step 5 at once; links in emails already sent stop working. If a backup leaked with it, change the passwords and tokens in Settings too, and have anyone with an authenticator app turn it off and on again.

**Key in a file?** Instead of steps 2 and 3, move `mediaman.key` to `mediaman.key.previous`, make a new `mediaman.key` with `(umask 077 && openssl rand -hex 32 > mediaman.key)`, and add a second secret, `mediaman_key_previous`, read by `MEDIAMAN_SECRET_KEY_PREVIOUS_FILE: /run/secrets/mediaman_key_previous`. Keep the old file with the backups it opens.
