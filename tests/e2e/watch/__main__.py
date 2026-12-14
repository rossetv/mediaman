"""Start the stand-in app in a state, for a person to open in a browser.

    python -m tests.e2e.watch [state] [--port N] [--play] [--open]

Prints the address and the two logins, then serves until Ctrl-C. Switch state while it runs by
opening ``<address>/_watch/state/<name>``; ``/_watch/step`` takes the next timed step.
"""

from __future__ import annotations

import argparse
import signal
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from tests.e2e.watch import states
from tests.e2e.watch.app import running


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.e2e.watch", description=__doc__)
    parser.add_argument("state", nargs="?", default="usual", choices=states.STATES)
    parser.add_argument("--port", type=int, default=0, help="default: any free port")
    parser.add_argument(
        "--play", action="store_true", help="let the timed steps land by themselves"
    )
    parser.add_argument("--open", action="store_true", help="open the address in a browser")
    args = parser.parse_args()
    # A plain kill stops the app it started too, as Ctrl-C does.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with (
        tempfile.TemporaryDirectory(prefix="mediaman-watch-") as data,
        running(Path(data), args.state, args.port) as app,
    ):
        if args.play:
            app.state(args.state, play=True)
        lines = [f"mediaman in state {args.state!r} at {app.url}"]
        for who, person in app.people.items():
            lines.append(f"  {person['role']:<6}  {who} / {person['password']}")
        if args.state in states.FRESH:
            lines.append(f"  setup code: {states.SETUP_CODE[:4]}-{states.SETUP_CODE[4:]}")
        lines.append(f"  states: {', '.join(states.STATES)}  ({app.url}/_watch/state/<name>)")
        lines.append(f"  server log: {Path(data) / 'server.log'}")
        print("\n".join(lines), flush=True)
        if args.open:
            webbrowser.open(f"{app.url}/login")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
