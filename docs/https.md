# Https

![A browser or TV reaches your proxy over https, and the proxy reaches mediaman over http on port 8282. The proxy must not buffer the video, and mediaman must know the proxy’s address.](images/https.svg)

## Set it up

1. In `docker-compose.yml`, delete the `MEDIAMAN_FORCE_SECURE_COOKIES` line and name your proxy:

   ```yaml
         MEDIAMAN_TRUSTED_PROXIES: 172.18.0.5
         # MEDIAMAN_HSTS_ENABLED: "true"    # once everything is https
   ```

2. In the proxy, pass the caller's address on and never buffer video. In nginx:

   ```nginx
   location / {
       proxy_pass http://mediaman:8282;
       proxy_set_header Host $http_host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
   }

   location ~ ^/api/(watch/stream|cast)/ {
       proxy_pass http://mediaman:8282;
       proxy_set_header Host $http_host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_buffering off;
       proxy_read_timeout 1h;
       proxy_send_timeout 1h;
       access_log off;
   }
   ```

3. `docker compose up -d`

Keep `access_log off` for `/api/cast/` in any proxy: those addresses play without signing in for up to 6 hours.

## Passkeys

Set **Web address** under Settings → General & Schedule to your https name, such as `https://mediaman.example.com`. Admins then sign in with a passkey, and anyone can add one in Profile → Security. A passkey belongs to that name, so open mediaman by it.

**Changing the address?** Have your recovery codes at hand: an admin needs one to get in, then makes a new passkey. Saved a wrong one? Put it right in the browser that saved it, where your passkey still counts for 24 hours, or from the server:

```bash
docker compose exec mediaman mediaman-reset-sign-in --web-address https://mediaman.example.com
```

## To your own services

Over `http://`, tokens and passwords cross your network as plain text.

- **Plex** has a certificate already. Use `https://192-168-1-10.<code>.plex.direct:32400`; this shows the code:

  ```bash
  openssl s_client -connect 192.168.1.10:32400 </dev/null 2>/dev/null | openssl x509 -noout -subject
  ```

- **NZBGet and indexers**: use their https address.
- **Your own CA**: add it to the public ones. Make the file again after each update.

  ```bash
  docker compose exec -T mediaman sh -c 'cat "$(python -m certifi)"' > ca-bundle.pem
  cat my-ca.pem >> ca-bundle.pem
  ```

  ```yaml
      environment:
        REQUESTS_CA_BUNDLE: /certs/ca-bundle.pem
      volumes:
        - ./ca-bundle.pem:/certs/ca-bundle.pem:ro
  ```

## Post-quantum

Caddy 2.10+, Traefik 3.4.2+ and nginx with OpenSSL 3.5+ can protect recorded traffic from later quantum computers. To check yours:

```bash
openssl s_client -connect mediaman.example.com:443 -groups X25519MLKEM768 </dev/null 2>/dev/null | grep 'Negotiated TLS1.3 group'
```
