# SmolTzinfo service: installation

The model: Ubuntu or Debian, systemd, a Python virtual environment, Gunicorn
on a Unix socket behind Apache or nginx, which terminate HTTPS. The examples
use `tzinfo.example.org` for the site. A service for one host only skips the
front end: §7, *On one host*. The parts:

- **Three units and two timers.** `smol-tzinfo` (Gunicorn) serves the API.
  `smol-tzinfo-geoipupdate`, run by its timer twice a week, downloads the
  GeoLite2 City database. `smol-tzinfo-boundaries`, run weekly, installs new
  zone boundaries.
- **Two accounts.** The updaters run as the system user `smol-tzinfo`, which
  alone can read the MaxMind licence key, and whose boundary unit cannot. The web service runs as `www-data`,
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

Zones' old names (`Asia/Calcutta`, `US/Eastern`, `GB`) are a package of their
own on newer systems, Ubuntu 24.04 and Debian 13 among them. Without it a
request for one answers `404 unknown_zone`; positions and GeoIP do not need
it:

```bash
ls /usr/share/zoneinfo/Asia/Calcutta           # there already on older systems
sudo apt install tzdata-legacy                 # if not
```

Python 3.10 or later. The rules, `zdump` and the leap-second table come from
the host:

```bash
command -v zdump
head -1 /usr/share/zoneinfo/tzdata.zi          # 2026f or later for the tests
grep '^#@' /usr/share/zoneinfo/leap-seconds.list
```

### What keeps the data current

The service answers from the data on this machine, whatever its release.
Nothing pins it:

| Data | Kept current by | In use |
| --- | --- | --- |
| Rules, `zdump`, leap seconds | `apt`: the host's `tzdata` and `libc-bin` | At once, no restart |
| Zone boundaries | `smol-tzinfo-boundaries.timer` (§2) | After a restart, which it does |
| GeoLite2 | `smol-tzinfo-geoipupdate.timer` (§3) | Within a minute, no restart |

The service never downloads rules itself, so check that something here does,
for `tzdata` in particular: it is not a security update everywhere, and
unattended upgrades may be set to take only those.

```bash
apt-cache policy tzdata                        # installed, and what is on offer
sudo unattended-upgrade --dry-run --debug 2>&1 | grep -i 'allowed origins'
```

## 2. Application

For a first installation. Over an existing one, go to *Updating*: this alone
leaves in the venv what an older version had there.

```bash
sudo install -d -o root -g root -m 0755 /opt/smol-tzinfo
sudo cp -r smol_tzinfo wsgi.py requirements.lock requirements-boundaries.txt /opt/smol-tzinfo/
sudo python3 -m venv /opt/smol-tzinfo/.venv
sudo /opt/smol-tzinfo/.venv/bin/pip install -r /opt/smol-tzinfo/requirements.lock
```

`requirements.lock` holds the exact versions of the web framework and the
other libraries that this release was tested with, and pip checks each file
against its hash. Root installs those, and only those.

The zone boundaries are data, always the newest, so they are not in the lock
and not in the venv. `smol-tzinfo` installs them in
`/var/lib/smol-tzinfo-boundaries/`, checks them (every zone they name is in
the host's `tzdata`, and eight known places are where they should be), and
points `current` there:

```bash
sudo cp deploy/systemd/smol-tzinfo-boundaries.service deploy/systemd/smol-tzinfo-boundaries.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start smol-tzinfo-boundaries.service        # once now
journalctl -u smol-tzinfo-boundaries.service -n 20         # now timezonefinder-...
sudo systemctl enable --now smol-tzinfo-boundaries.timer
```

It needs pip 22.2 or later in the venv. The newest boundaries need Python 3.12
or later: older ones get the last made for them.

The host tests, run from the checkout with the same venv (no network, no
database needed):

```bash
PYTHONPATH=/var/lib/smol-tzinfo-boundaries/current \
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
    PYTHONPATH=/var/lib/smol-tzinfo-boundaries/current \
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

Once, from a version that had `timezonefinder` in the venv, first make the venv
again: the updater refuses to run while either of the boundaries' packages is
in it. The running service has what it needs in memory, and goes on until the
restart:

```bash
sudo rm -rf /opt/smol-tzinfo/.venv /opt/smol-tzinfo/requirements.txt
sudo python3 -m venv /opt/smol-tzinfo/.venv
```

From a checkout or unpacked release of the new version:

```bash
sudo rm -rf /opt/smol-tzinfo/smol_tzinfo
sudo cp -r smol_tzinfo wsgi.py requirements.lock requirements-boundaries.txt /opt/smol-tzinfo/
sudo /opt/smol-tzinfo/.venv/bin/pip install -r /opt/smol-tzinfo/requirements.lock
sudo cp deploy/systemd/smol-tzinfo*.service deploy/systemd/smol-tzinfo*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start smol-tzinfo-boundaries.service        # a new venv or release: check them again
PYTHONPATH=/var/lib/smol-tzinfo-boundaries/current \
    /opt/smol-tzinfo/.venv/bin/python -m unittest discover -s tests -t .
sudo systemctl restart smol-tzinfo.service
sudo systemctl enable --now smol-tzinfo-boundaries.timer
curl -s https://tzinfo.example.org/smol/tzinfo/api/v1/ready
```

On one host, if the unit's `ExecStart` changed, copy the change into the
drop-in too (§7). A restart forgets the rate limit's counts, which does no
harm.

### The boundaries

The timer looks for new ones weekly, and restarts the service when it has
installed some. If the check fails, or PyPI cannot be reached, the service
keeps those it has, the unit shows as failed, and it tries again the next
week. It installs and runs code from PyPI that nobody here has read, as
`smol-tzinfo` and then as the web service: to choose the moment yourself,
leave the timer disabled and start the unit when it suits. The release before
is kept, to go back to:

```bash
ls -l /var/lib/smol-tzinfo-boundaries
sudo -u smol-tzinfo ln -sfn <the one before> /var/lib/smol-tzinfo-boundaries/current
sudo systemctl restart smol-tzinfo.service                 # and disable the timer
```

## When something is wrong

| Sign | Look at |
| --- | --- |
| `/ready` says `"geoip": false` | `systemctl status smol-tzinfo-geoipupdate.service`, and the group check in §3 |
| `/ready` says `"leap_seconds": false` (readiness itself is not affected) | An old `tzdata`: `sudo apt install --only-upgrade tzdata` |
| `/ready` says `"zdump": false`, or answers are `zdump_failed` | `journalctl -u smol-tzinfo.service`: a line `zdump` printed that was not understood, or where it and `zoneinfo` disagree. Usually a new `libc-bin` or `tzdata` |
| `smol-tzinfo-boundaries.service` failed | Its journal says what the check found. A zone not in the host's `tzdata`: `tzdata` is behind. The service goes on with the boundaries it had |
| `timezonefinder` or `timezonefinder-data` `in the venv itself` in that journal | *Updating*, first step: make the venv again |
| `No module named 'timezonefinder'` in the journal | The boundaries were never installed (§2) |
| `404 unknown_zone` for an old name, `US/Eastern` say | `tzdata-legacy` is not installed (§1) |
| Everything answers `429` | The front end is not passing `X-Forwarded-For` (§6) |
| `502` from the front end | `journalctl -u smol-tzinfo.service`, and that `www-data` is the front end's account |
