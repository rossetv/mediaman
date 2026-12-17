# Replaying the screens

The real app, started with a made-up library (`library.py`: Movies 35, TV 15, Anime 7,
/media/movies and /media/tv, the evicted titles), put in any approved state with one call, and
filmed frame by frame in Chromium and WebKit.

## Open it in a browser

```sh
.venv/bin/python -m tests.e2e.watch waiting --open
```

It prints the address and two logins (amy, an admin; bob, a viewer) and serves until Ctrl-C.
While it runs, open `/_watch/state/<name>` to switch state, `/_watch/step` to take the next
timed step, and `/_watch/download?title=Windward&stage=downloading&percent=40` to move a
download along. `--play` lets the timed steps land by themselves, two seconds apart.

## States

| Name | What it shows |
|---|---|
| `usual` | Sat 12 Dec 2026, before any making room: 45 GB free, 1.19 TB reclaimable, 6 evicted this week |
| `making_room` | /media/tv making room for Brightwater · Season 2; 5 steps: four evictions, then it lands |
| `stopped` | Eviction stopped on /media/tv: its free space did not rise after Dockside · Season 2. Steps wait until Check the disk again (`POST /api/eviction/check-again`) is pressed, then the run goes on |
| `waiting` | Paper Lanterns waits for room on /media/movies |
| `searching` | Radarr looks for Northern Reach, which bob asked for: searched 20 times over two days, so an admin is offered Abandon. Radarr's calendar has Copper Kettle (15 Dec) and Winter Orchard (8 Jan) coming |
| `limit`, `limit_allowed` | The Hollow Archive held by the daily limit on /media/tv; then Allow pressed |
| `untrusted` | /media/tv cannot be trusted (its folder is empty) |
| `trial`, `off` | Eviction off; `trial` is the old Trial run value saved by an earlier version, which reads as off |
| `no_arr` | No Radarr or Sonarr set up; eviction off |
| `upgrade` | The notice about the scheduled deletions called off |
| `ai_anthropic` | Made-up keys for OpenAI and Claude, Claude in use with Opus for picks, and this month's calls of both |
| `ai_budget_near` | This month's AI spending at $170 of its $200 cap (85%): amy, an admin, gets the red dot on the way into Settings and the pop-up once |
| `setup_partial` | Setup left half done: Plex and libraries saved, apps and email skipped, so Overview reads "3 of 6 done" |
| `fresh` | A new install: no account, no settings; open `/setup` and type the code `K7QM-3XB9` |
| `fresh_closed`, `fresh_spent` | The same, once its 30 minutes have run out; once ten wrong codes were typed |
| `mail` | Mail set up, with the site address the stand-in's own (each mail sent goes to `mail.jsonl` in the data dir). amy (admin) and bob (viewer) have addresses and choices (amy: weekly and ready, not updates; bob: ready and updates, not weekly), and a request notification of bob's waiting |
| `no_mail` | Mail set up, as in `mail`. amy has an address; bob has none, so the add-your-email prompt shows after he signs in |
| `picks` | amy has 13 picks of 12 Dec, four made since her last visit (New), over an older shared batch: open `/?all=recommended` for the top picks |
| `picks_pool` | As `picks`, with 31 more of amy's own picks from three earlier batches: 44 in all, so Recommended shows its most, the newest 40 |
| `home` | As `picks`, with amy part way through films: Midnight at the Orchard played this morning (40%), The Blue Hour, Lowlands and Orchard Hours part way, and Quiet Engines, which she asked for, came in yesterday; Tallow Hill and Marrow, which she asked for again, are on their way. A film she only opened and a show she left a month ago are not up next. Open `/` for the home's lead title and Up next |
| `taste` | Claude keyed, as in `ai_anthropic`. amy has a taste portrait, made two days before from the two titles she played, and a note of her own; bob has played one film and has none yet. A portrait asked of the model is answered after a second and a half, with `states.NEW_PORTRAIT` |
| `taste_updating` | As `taste`, with a new portrait of amy's being made from the note she has just written. Nothing finishes it, so it reads as being made for a quarter of an hour |
| `taste_held` | As `taste`, with a note amy wrote twenty minutes ago whose update failed: the next waits until an hour after she asked (`held` is `wait`) |
| `taste_moved` | As `taste`, with amy's portrait made an hour ago over one with other shares (coastal drama 52%, gentle comedy 20%, quiet thrillers 28%, now gone; heists are new), and she last looked over the one before, so the check-in on it is due |
| `taste_old` | As `taste`, with amy's portrait kept before styles had keys, offers or posters: each lane only a name, a share, its anchors' titles and what it loves. The first read has the posters looked up behind the page |

In every other state mail is not set up and nobody has an address.

The `fresh` states are set only at start (`python -m tests.e2e.watch fresh`), and `python -m
tests.e2e.watch` prints the code. In them plex.tv approves the sign-in on its second poll and
owns one server at `plex.test:32400`; `/_watch/plex_tv?mode=no_server` (`app.plex_tv("no_server")`)
makes it own none. Radarr (`radarr.test:7878`), Sonarr (`sonarr.test:8989`), NZBGet
(`nzbget.test:6789`) and an SMTP server (`smtp.test`) answer any address and key.

Every state but `fresh`'s starts from nothing, so they switch in any order. Evicted titles, and two titles
amy deleted by hand (History's Deletions), are in all of them. Plex reports nothing playing
until `app.play("Brass Sparrow", "bob")` (or `/_watch/play?title=...&user=...`) says otherwise;
a playing title leaves its disk's line, and `play("")` stops everything.
A download of any title, evicted or new, goes `queued`, `downloading` (with a percent), `ready`.

## In a test

```python
@pytest.mark.parametrize("watch_state", ["off"], indirect=True)
def test_the_meter(browser, watch_state, frames):
    context = capture.new_context(browser, watch_state.url, viewport="390",
                                  token=watch_state.token("amy"), reduced=False)
    page = context.new_page()
    page.goto(f"{watch_state.url}/")
    capture.settle(page)
    shot = capture.step_frames(page, lambda: page.click(".space-meter"), frames,
                               name="meter", state="off", viewport="390")
```

- `watch_app` is the running app (one per worker); `watch_state` puts it in a state first.
  `app.state(name)`, `app.step()`, `app.download(title, stage, percent)`, `app.play(title, user)`,
  `app.get_json(path, who="amy")` and `app.post(path, body, who="amy")` drive it from the test.
- `browser` comes from `tests/e2e/conftest.py`, once each for Chromium and WebKit.
- Viewports: `390`, `768`, `1280`, `1920` and `tv` (1920x1080). For /tv, use
  `capture.tv_context(browser, app)`: a TV already paired and chosen on.
- `step_frames` pauses every CSS animation and transition and pictures evenly spaced moments of
  them; it returns the paths, the longest run in ms and the properties animated. Under
  `reduced=True` none of those may be in `capture.MOVING`. `timed_frames` pictures the page in
  real time instead, for motion driven by script; `new_context(..., video=dir)` records video.
- Frames are named `<page>-<state>-<browser>[-reduced]-<width>-frameNN.png` and go to
  `$WATCH_FRAMES_DIR` if set, else the test's tmp path.

The browser clock is the app's (12 Dec 2026, running on). Mail is rendered from the real
templates elsewhere, not here.

Two seams stand in for the machine. The disk readings come from the state, and the check that
a title's files lie inside the delete folders is a name test (`line.path_within_delete_roots`
is replaced in `server.py`): the real one needs those folders to exist, and the made-up library
lives under `/media`, which a test cannot create. The real check is tested in
`tests/unit/services/eviction`.

```sh
.venv/bin/pytest -m e2e tests/e2e/watch -n 2
```
