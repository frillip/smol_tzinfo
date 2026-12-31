# Tests and releases

| | Where | What |
| --- | --- | --- |
| Pushes, pull requests | GitHub's runners (`ci.yml`) | The tests, on several Python versions |
| Tag `vX.Y.Z-test` | The release runner (`release.yml`) | The tag's checks and the tests. Nothing is published |
| Tag `vX.Y.Z` | The release runner | The same, then an approval, then a GitHub release: `smol_tzinfo-X.Y.Z.tar.gz` and `SHA256SUMS` |

The tag is the version, of the service and the library together. The library
also states it, in `library.properties` and `src/SmolTzinfo.h`, and a release
is refused if those say another.

## Making a release

1. In `CHANGELOG.md`, turn `## Unreleased` into `## X.Y.Z (date)`: that
   section becomes the release notes. Set the version in `library.properties`
   and `src/SmolTzinfo.h` to X.Y.Z. Commit and push.
2. `git tag -a vX.Y.Z -m "smol_tzinfo vX.Y.Z"`, then `git push origin vX.Y.Z`.
3. Approve it when GitHub asks.

`sh tools/ci/release.sh check vX.Y.Z origin/main` runs the checks by hand. A
release puts nothing on any server: installing it is `service/INSTALL.md`,
*Updating*.

## GitHub, once

- **Tag ruleset** (Settings > Rules > Rulesets): target `v*`, restrict
  creations, updates and deletions; bypass list, the Repository admin role.
- **Environment** `production` (Settings > Environments): yourself as the
  required reviewer, "Prevent self-review" off; deployment tags `v*`.
- **Actions > General:** approval required for all outside collaborators'
  fork pull requests. `release.yml` starts on tags only, so forks never reach
  the runner; this keeps it so.

## The release runner, once

A Linux machine with git, `python3-venv`, gcc (for the contract test), `tzdata` (2026f or later) and the
GitHub CLI (`gh`). On a personal account a runner serves one repository, so
this one needs its own even where another repository's runner already lives.

**Give it its own account.** The tests install packages from PyPI and run
their code. That account should hold nothing worth stealing: no upload keys,
no credentials for a server, no sudo. If the machine also builds other
releases, their account's home must not be readable by this one.

```bash
sudo adduser --disabled-password --gecos '' smolservice
sudo -u smolservice mkdir /home/smolservice/actions-runner
```

As that user, download the runner into the folder (Settings > Actions >
Runners > New self-hosted runner shows the commands and gives the token), then
from an admin account:

```bash
cd /home/smolservice/actions-runner
sudo -u smolservice ./config.sh --url https://github.com/OWNER/smol_tzinfo --token TOKEN --name NAME --labels smol-release --unattended
sudo ./svc.sh install smolservice && sudo ./svc.sh start
```
