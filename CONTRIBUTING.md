# Contributing to mediaman

Pull requests are welcome. For a non-trivial change, open a draft pull request that describes the approach first, so we can agree on it before you code.

- Bugs: GitHub issues are off; send a pull request with a fix or a failing test, and say which commit or image (`sha-<commit>`) you ran, with logs minus secrets.
- Security: report privately as [SECURITY.md](SECURITY.md) says, never in a public pull request.

## Setup

mediaman needs Python 3.12 and Node.js on `PATH` (one test runs `node --check` over the static JavaScript).

```bash
git clone https://github.com/rossetv/mediaman.git
cd mediaman
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

To run it from source:

```bash
mkdir -p data
[ -f mediaman.key ] || openssl rand -hex 32 > mediaman.key   # reuse one key
export MEDIAMAN_SECRET_KEY="$(cat mediaman.key)" MEDIAMAN_DATA_DIR=./data MEDIAMAN_FORCE_SECURE_COOKIES=false
mediaman-create-user   # once
mediaman               # serves http://127.0.0.1:8282
```

[docs/install.md](docs/install.md) covers running it for real.

## Checks

CI requires every check below; `make check` runs them all. `bandit` and `pip-audit` come from `pip install "bandit[toml]" pip-audit`.

```bash
make check         # all of them
make test          # pytest with coverage
make lint          # ruff check
make format-check  # ruff format --check
make typecheck     # mypy src/mediaman
make bandit        # bandit security scan
make audit         # pip-audit on requirements.lock
```

Changing a dependency in `pyproject.toml` needs `bash scripts/pin-lock.sh` (needs Docker; bumps every pin to the newest `pyproject.toml` allows), with the result committed, or CI fails.

`pip install pre-commit && pre-commit install` runs ruff on staged files before each commit; mypy is CI's.

## Standards

Follow the conventions of the file you are editing. Prefer clear names over comments; comment only a why the code cannot show. New behaviour needs tests, and a bug fix a regression test. One logical change per commit and per pull request. Use [Conventional Commits](https://www.conventionalcommits.org/): imperative, lowercase, no trailing period.

Branch from `main` (`fix/…`, `feat/…`), run `make check`, and keep the pull request description to what changed and why.
