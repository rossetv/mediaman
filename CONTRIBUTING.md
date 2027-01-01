# Contributing

![Branch from main, run make check, open a pull request, and a merge to main publishes a new image. If CI is red, fix it and push again.](docs/images/contributing.svg)

For anything big, open a draft pull request with your approach first. GitHub issues are off: report a bug with a pull request that fixes it, or one with a failing test. Security problems go [here](SECURITY.md) instead, in private.

## Set up

You need Python 3.12 and Node.js.

```bash
git clone https://github.com/rossetv/mediaman.git
cd mediaman
python3.12 -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements.lock
pip install -e ".[dev]" bandit pip-audit
```

## Run it

```bash
mkdir -p data
[ -f mediaman.key ] || openssl rand -hex 32 > mediaman.key
export MEDIAMAN_SECRET_KEY="$(cat mediaman.key)" MEDIAMAN_DATA_DIR=./data MEDIAMAN_FORCE_SECURE_COOKIES=false
mediaman-create-user   # once
mediaman               # http://127.0.0.1:8282
```

No Plex at hand? The [stand-in app](tests/e2e/watch/README.md) has a made-up library.

## Check it

`make check` runs what CI runs; `make help` lists the parts. After changing a dependency in `pyproject.toml`, run `bash scripts/pin-lock.sh` (needs Docker) and commit the result.

## House style

- Follow the file you are in. Clear names over comments; comment only a why.
- New behaviour comes with a test, and a fix with one that failed before it.
- One change per commit and pull request, titled as a [Conventional Commit](https://www.conventionalcommits.org/): `fix(tv): keep the pointer hidden`.
