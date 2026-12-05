# Serving OnboardCheck over HTTPS

This guide is for reaching OnboardCheck from other computers on your own private network,
over HTTPS, on a server you control. It does not cover the public internet: the README's
advice to keep OnboardCheck on a private network still applies. Nothing here is run for
you by this project; every step happens on your own host.

The app speaks plain HTTP on 127.0.0.1 and nothing else. HTTPS comes from a reverse proxy
on the same host. The example uses nginx; any proxy that does the four things under "What
the proxy must do" will work.

```
browser --HTTPS--> reverse proxy, port 443 --HTTP--> uvicorn, 127.0.0.1:8000 --> Postgres, 127.0.0.1:5432
```

Names, addresses and paths below (`onboardcheck.example`, `/etc/ssl/onboardcheck/...`)
are placeholders. Replace them with your own.

## Why HTTPS is needed off this computer

When a request came over HTTPS, or its host name is not `localhost`, `127.0.0.1` or
`::1`, the app marks its cookies Secure (`cookie_secure` in `app/auth.py`). A browser
sends a Secure cookie
only over HTTPS, so over plain HTTP from another machine the sign-in form's CSRF cookie
and the session cookie never come back, and sign-in does not stick. That is deliberate.

## What the proxy must do

Each point follows from how the app reads a request.

1. **Pass on the Host header the browser sent.** Next and previous links on long lists
   (Activity, the list of checks, officers and PSCs) are built as full addresses from
   the request. If the proxy sends its own `Host: 127.0.0.1:8000` instead (the nginx
   default), those links point at `127.0.0.1:8000`, which other computers cannot open.
2. **Send `X-Forwarded-Proto: https`.** This tells the app the browser is on HTTPS. It
   keeps the cookies Secure even if the Host header is wrong, and makes the links above
   start with `https://`. Without it, and without the Host header, the cookies are sent
   without the Secure flag, so they are no longer held to HTTPS.
3. **Send the visitor's address in `X-Forwarded-For`, replacing any value the visitor
   sent.** The per-address limit (20 failed sign-ins in 15 minutes) and the audit log
   both use the address uvicorn reports, and uvicorn believes this header when it comes
   from the proxy. If the proxy does not set it, nginx passes on whatever the visitor
   sent, so a visitor can choose the address that is logged and get round the
   per-address limit by changing it on each try; visitors who send nothing all appear
   as 127.0.0.1, so 20 failures from anyone refuse sign-in for everyone for 15 minutes.
   Setting it to the connecting address, rather than adding to what the visitor sent,
   avoids both.
4. **Allow time for long requests.** A check reads every page of officers and PSCs and
   every current officer's appointment history, and pauses whenever it reaches the
   Companies House limit of 600 requests in 5 minutes. On a large company that can take
   minutes. Downloading the sanctions list also takes a while. nginx stops waiting for a
   reply after 60 seconds by default, which would cut these off.

## Start the app

```bash
set -a; . ./.env; set +a
uvicorn app.main:app --host 127.0.0.1 --port 8000 --forwarded-allow-ips 127.0.0.1
```

- `--host 127.0.0.1` (also uvicorn's default) keeps the app out of reach of other
  machines, except through the proxy.
- uvicorn takes `X-Forwarded-For` and `X-Forwarded-Proto` only from the addresses in
  `--forwarded-allow-ips`. Its default is the loopback address; naming it keeps that
  explicit. Never set it to `*`: anyone who could reach port 8000 could then choose the
  address that is logged.
- Run one process, with no `--workers` option. The per-address limit and the Companies
  House window are held in memory for each process; see "What resets when the app
  restarts" in the README.

Keep `.env` readable only by the account that runs the app, and out of the repository.

## Example: nginx

```nginx
# Example only: replace the server name and certificate paths with your own.
server {
    listen 443 ssl;
    server_name onboardcheck.example;

    ssl_certificate     /etc/ssl/onboardcheck/certificate.pem;
    ssl_certificate_key /etc/ssl/onboardcheck/private-key.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Forwarded-Proto https;
        proxy_set_header   X-Forwarded-For   $remote_addr;
        proxy_read_timeout 900s;
    }
}

# Plain HTTP only redirects to HTTPS.
server {
    listen 80;
    server_name onboardcheck.example;
    return 301 https://$host$request_uri;
}
```

`proxy_read_timeout 900s` allows 15 minutes. Raise it if checks on very large companies
are cut off. In the host's firewall, allow ports 80 and 443 only from your own network.

## Certificates

Use a certificate for the name your colleagues type, issued by a certificate authority
their computers already trust: your organisation's internal one, or a public one if the
name is in a domain you own. Keep the private key readable only by the proxy, and never
put it in the repository. Avoid a self-signed certificate that everyone has to click
past: it teaches people to ignore the warning that matters.

## Check it works

1. From another computer on the network, open `https://onboardcheck.example/login`. In
   the browser's developer tools, the `oc_login_csrf` cookie should be marked Secure.
   After signing in, `oc_session` should be marked Secure and HttpOnly.
2. Open `http://onboardcheck.example/login`. You should land on the HTTPS address.
3. Sign out, enter one wrong password, sign in again and open Activity. The failed
   sign-in should show the other computer's address, not 127.0.0.1.
4. From another computer, try port 8000 and port 5432 on the server. Both should be
   refused: only the proxy answers.

## What this does not change

- The app sends its own security headers (no framing, no scripts, no caching) whatever
  the proxy does. It does not send `Strict-Transport-Security`. You can add that at the
  proxy once HTTPS works for every name you use; browsers will then refuse plain HTTP
  to that name for as long as the header says.
- Postgres stays on 127.0.0.1, as in `docker-compose.yml`.
- HTTPS protects traffic between the browser and the proxy. Backups, operating system
  updates and who can sign in to the server itself remain yours to manage.
