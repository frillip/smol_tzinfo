# smol_tzinfo service: installation

The model: Ubuntu or Debian, systemd, a Python virtual environment, Gunicorn
on a Unix socket behind Apache or nginx, which terminate HTTPS. The examples
use `tzinfo.example.org` for the site. A service for one host only skips the
front end: §7, *On one host*. The parts:

- **Two units and a timer.** `smol-tzinfo` (Gunicorn) serves the API.
  `smol-tzinfo-geoipupdate`, a oneshot run by its timer twice a week,
  downloads the GeoLite2 City database.
- **Two accounts.** The updater runs as the system user `smol-tzinfo`, which
  alone can read the MaxMind licence key. The web service runs as `www-data`,
  as most web front ends expect, and reads the database through the
  `smol-tzinfo` group. The application files are owned by root, so no service
  can change its own code.
- **One Gunicorn worker**, without threads: the per-address rate limit lives
  in the process.

Commands are run from this folder, `service/`, in a checkout of the
repository or an unpacked release.

## 1. Packages and account

```bash
sudo apt install python3-venv tzdata geoipupdate
sudo adduser --system --group --no-create-home --home /var/lib/smol-tzinfo smol-tzinfo
sudo install -d -o smol-tzinfo -g smol-tzinfo -m 0750 /var/lib/smol-tzinfo
```

Python 3.10 or later. The rules, `zdump` and the leap-second table come from
the host:

```bash
command -v zdump
head -1 /usr/share/zoneinfo/tzdata.zi          # 2026f or later for the tests
grep '^#@' /usr/share/zoneinfo/leap-seconds.list
```

Keep `tzdata` up to date (unattended upgrades will do): the service never
downloads rules or leap seconds itself. It uses a new release at once,
without a restart.

## 2. Application

```bash
sudo install -d -o root -g root -m 0755 /opt/smol-tzinfo
sudo cp -r smol_tzinfo wsgi.py requirements.txt /opt/smol-tzinfo/
sudo python3 -m venv /opt/smol-tzinfo/.venv
sudo /opt/smol-tzinfo/.venv/bin/pip install -r /opt/smol-tzinfo/requirements.txt
```

The host tests, run from the checkout with the same venv (no network, no
database needed):

```bash
/opt/smol-tzinfo/.venv/bin/python -m unittest discover -s tests -t .
```

## 3. GeoIP database

Needed only for requests that send neither a position nor a zone. Without it
those answer `503`, everything else works, and `/ready` says `not_ready`: to
do without, skip this section.

Create a free MaxMind account and a licence key
(https://www.maxmind.com/en/geolite2/signup), then:

```bash
sudo install -d -o root -g smol-tzinfo -m 0750 /etc/smol-tzinfo
sudo install -o root -g smol-tzinfo -m 0640 deploy/GeoIP.conf.example /etc/smol-tzinfo/GeoIP.conf
sudoedit /etc/smol-tzinfo/GeoIP.conf           # account ID and licence key
sudo cp deploy/systemd/smol-tzinfo-geoipupdate.service deploy/systemd/smol-tzinfo-geoipupdate.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start smol-tzinfo-geoipupdate.service       # once now
sudo ls -l /var/lib/smol-tzinfo                            # GeoLite2-City.mmdb
sudo systemctl enable --now smol-tzinfo-geoipupdate.timer
```

The web service must be able to read it through the group:

```bash
sudo -u www-data -g smol-tzinfo test -r /var/lib/smol-tzinfo/GeoLite2-City.mmdb && echo readable
```

## 4. Check it before it is public

Run it by hand on port 8088, without the rate limit, in one terminal:

```bash
cd /opt/smol-tzinfo
sudo -u smol-tzinfo env TZINFO_RATE_PER_HOUR=0 \
    TZINFO_GEOIP_DB=/var/lib/smol-tzinfo/GeoLite2-City.mmdb \
    .venv/bin/python -m smol_tzinfo.app
```

and the QA script against it in another, from the checkout:

```bash
python3 tools/tzinfo_qa.py http://127.0.0.1:8088/smol/tzinfo/api/v1
```

It checks about 40 answers against this host's own zoneinfo, and ends with
`0 failures`. The GeoIP request answers `geoip_unresolvable` here, because the
caller is the loopback address: §6 checks that one. Without a GeoIP database,
`/ready` counts as one failure. Stop the service with Ctrl-C.

## 5. Web service

```bash
sudo cp deploy/systemd/smol-tzinfo.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now smol-tzinfo.service
journalctl -u smol-tzinfo.service -n 20
sudo curl -s --unix-socket /run/smol-tzinfo/gunicorn.sock http://localhost/smol/tzinfo/api/v1/ready
```

## 6. Front end

Apache: `sudo a2enmod proxy proxy_http`, add `deploy/apache/smol-tzinfo.conf`
inside the site's `<VirtualHost *:443>`, then `sudo apachectl configtest &&
sudo systemctl reload apache2`. nginx: `deploy/nginx/smol-tzinfo.conf`.

The front end's access log normally records each request line, query string
included, so a client's position would be kept beside its address there. Both
examples leave the query out for this path. The Apache one does so for
everything under `/smol/`, and its two `CustomLog` lines replace the virtual
host's own. If the site already has such lines for another service, extend
their `SetEnvIf` rather than adding a second pair, or requests are logged
twice.

```bash
curl -s https://tzinfo.example.org/smol/tzinfo/api/v1/ready
curl -s 'https://tzinfo.example.org/smol/tzinfo/api/v1/tzinfo?lat=51.18&lon=-1.83&prec=2'
curl -s 'https://tzinfo.example.org/smol/tzinfo/api/v1/tzinfo?zone=Europe/London'
curl -s https://tzinfo.example.org/smol/tzinfo/api/v1/tzinfo          # GeoIP: this host's public address
```

The last must show your own location's zone. If it answers
`geoip_unresolvable` from a public address, the front end is not passing
`X-Forwarded-For`. That matters beyond GeoIP: every client would share one
rate limit.

## 7. On one host

The service and its only client on the same machine. Gunicorn listens on the
loopback address itself, and the client speaks plain http to it. §1 to §5 as
they are, no §6, and the drop-in, which binds `127.0.0.1:8088` in place of the
Unix socket and stops trusting `X-Forwarded-For`:

```bash
sudo install -d -m 0755 /etc/systemd/system/smol-tzinfo.service.d
sudo install -m 0644 deploy/systemd/smol-tzinfo-local.conf /etc/systemd/system/smol-tzinfo.service.d/local.conf
sudo systemctl daemon-reload
sudo systemctl restart smol-tzinfo.service
curl -s 'http://127.0.0.1:8088/smol/tzinfo/api/v1/tzinfo?zone=Europe/London'
```

GeoIP cannot locate a loopback or private address, so the client must send a
position or a zone, and §3 can be skipped. The same goes for clients on a
private network served by a front end on that network.

Keep it on the loopback address. Plain http carries positions in the clear;
to serve other hosts, put the front end back (§6).

## Updating

From a checkout or unpacked release of the new version:

```bash
sudo rm -rf /opt/smol-tzinfo/smol_tzinfo
sudo cp -r smol_tzinfo wsgi.py requirements.txt /opt/smol-tzinfo/
sudo /opt/smol-tzinfo/.venv/bin/pip install -r /opt/smol-tzinfo/requirements.txt
/opt/smol-tzinfo/.venv/bin/python -m unittest discover -s tests -t .
sudo cp deploy/systemd/smol-tzinfo*.service deploy/systemd/smol-tzinfo*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart smol-tzinfo.service
curl -s https://tzinfo.example.org/smol/tzinfo/api/v1/ready
```

On one host, if the unit's `ExecStart` changed, copy the change into the
drop-in too (§7). A restart forgets the rate limit's counts, which does no
harm.

## When something is wrong

| Sign | Look at |
| --- | --- |
| `/ready` says `"geoip": false` | `systemctl status smol-tzinfo-geoipupdate.service`, and the group check in §3 |
| `/ready` says `"leap_seconds": false` (readiness itself is not affected) | An old `tzdata`: `sudo apt install --only-upgrade tzdata` |
| Everything answers `429` | The front end is not passing `X-Forwarded-For` (§6) |
| `502` from the front end | `journalctl -u smol-tzinfo.service`, and that `www-data` is the front end's account |
