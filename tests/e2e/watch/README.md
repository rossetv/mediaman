# The stand-in app

The real app with a made-up library: no Plex, NZBGet or internet needed. Use it to look at a screen in any state, or to test one in Chromium and WebKit.

## Look at it

```sh
.venv/bin/python -m tests.e2e.watch waiting --open
```

It prints the address and two logins: amy, an admin, and bob, a viewer. While it runs:

| Open | To |
|---|---|
| `/_watch/state/<name>` | switch state |
| `/_watch/step` | take the next timed step (`--play` takes them for you) |
| `/_watch/download?title=Windward&stage=downloading&percent=40` | move a download: `queued`, `downloading`, `ready` |
| `/_watch/play?title=Brass%20Sparrow&user=bob` | have Plex say someone is watching |
| `/_watch/later?minutes=1500` | move the clock on |

## States

It is always Saturday 12 December 2026.

| State | What it shows |
|---|---|
| **Storage** | |
| `usual` | 45 GB free, 1.19 TB reclaimable, 6 evicted this week |
| `making_room` | Four evictions on /media/tv, then Brightwater Season 2 lands |
| `stopped` | Eviction stopped: a disk gave no space back. Goes on after Check the disk again |
| `waiting` | Paper Lanterns waits for room |
| `limit`, `limit_allowed` | A download held by the daily limit; then Allow pressed |
| `untrusted` | /media/tv is empty, so it is not trusted |
| `off`, `trial` | Eviction off; `trial` is an old value that now means off |
| **Home and downloads** | |
| `searching` | A title searched 20 times without luck, and two coming out later |
| `home` | amy is part way through four films, with two on their way |
| `picks`, `picks_pool` | 13 picks for amy, four of them new; or 44, in four batches |
| **Screens with their own titles** | |
| `long_show` | Harbour Watch, 22 seasons, watched up to season 7's eleventh episode; shows of 14, 2 and 1 seasons, one with Specials |
| `search_many` | Type `lantern` (14 in the library, 8 not, 2 people), `meadow` (one match in the library, 9 not), `marigold` (none; two on their way) or `juniper` (64) |
| `hard_posters` | New in the library starts with posters that are hard to set words beside; cards in every state |
| `home_rows` | Every row of home full, and Tidewater Nights in all of them |
| **AI and taste** | |
| `ai_anthropic` | Both keys set, Claude in use, and this month's calls |
| `ai_budget_near` | $170 of the $200 cap spent, so admins are warned |
| `taste` | amy has a taste portrait, bob has none |
| `taste_updating` | A new portrait is being made, and never finishes |
| `taste_held` | An update failed, and waits an hour |
| `taste_moved` | amy's taste changed, so the check-in is due |
| `taste_old` | A portrait from before styles had posters |
| **Setup** | |
| `fresh` | A new install. Open `/setup` and type `K7QM-3XB9` |
| `fresh_closed`, `fresh_spent` | The same, after 30 minutes; after too many wrong codes |
| `setup_new` | An account, and nothing connected |
| `setup_libraries` | Plex connected, no library chosen |
| `setup_tmdb` | Libraries chosen, no TMDB |
| `setup_library` | Asks about Sonarr and Radarr |
| `setup_partial` | Setup left half done, so Settings lists what is missing |
| **Mail** | |
| `mail` | Mail set up; what is sent goes to `mail.jsonl` |
| `no_mail` | The same, but bob has no address and is asked for one |
| **Settings, Libraries** | |
| `files` | Three libraries set up, with rules and a download folder |
| `files_first` | Nothing set up yet |
| `files_wrong` | Folders full, missing or not allowed |
| `files_many`, `files_long` | Very many rules; very long names |
| `files_titles` | As `files`, with titles that can be given a quality of their own |
| **Settings and Activity** | Films alone on a 4 TB disk; TV and Anime on one of 12 TB |
| `settings_well` | All well: 1.1 TB free for films, $3.10 of $10 spent on AI |
| `settings_near` | Films nearly full but room can be made; AI near its limit |
| `settings_full` | Films nearly full with nothing to evict; AI near its limit |
| `settings_off` | Eviction off, and films nearly out of room |
| `settings_unread` | The films disk cannot be read |
| `activity` | Three days of events of four made-up people, of every kind of row |
| **A household** | 21:52, five people, two disks, three TVs, two indexers. bob is the one who asks |
| `household` | Films held by the day's limit; downloads running, queued, waiting for room, looked for and ready; a TV playing |
| `household_nzbget` | NZBGet does not answer, until `/_watch/step` |
| `household_disk` | The films disk cannot be read since 21:38, until `/_watch/step` |
| `household_plex` | Plex does not answer, until `/_watch/step` |
| `household_failed` | What came of The Tin Lighthouse cannot be added |
| `household_near` | Films short of room with eviction off, so switching it on would evict |
| `household_new` | Set up today: amy alone, and nothing in it |
| **Several disks** | Media, Archive, Passport and Flash, shared by every library; each a real folder |
| `disks_four`, `disks_small` | All four in use; `disks_small` has disks of a household's size |
| `disks_one` | One disk, as before there could be more |
| `disks_away_moving` | Passport away, and a film moving from Flash |
| `disks_asked`, `disks_restart` | Passport away for an hour, and asked about; only Plex can read it |
| `disks_gone` | Passport counted as gone after a week |
| `disks_emptying`, `disks_empty`, `disks_left` | Passport being emptied; empty; all moved but what cannot be |
| `disks_full` | Stopping Media would evict |
| `disks_errors` | Archive is giving errors |
| `disks_errors_emptying`, `disks_errors_empty` | Passport giving errors while it is being emptied; once it is empty |
| `disks_add` | Garage and Shoebox to add, and a disk that cannot be written to |
| `disks_add_working`, `disks_add_nzbget`, `disks_add_paused` | Adding Garage waits for Plex; for NZBGet's downloads; for somebody to resume NZBGet |
| `disks_add_plex_fails` | Plex has Garage under `/mnt/Garage` |
| `disks_add_no_leave` | mediaman may not delete on Garage |
| `title_away` | As bob: a film and a show on the disk that is away |
| **Signing in** | |
| `sign_in_first` | amy has no passkey yet |
| `sign_in_passkeys` | amy has three passkeys, eight recovery codes and one Claude; bob has none |
| `sign_in_two_step` | bob has the authenticator app and recovery codes |

## Signing in

In a `sign_in_*` state, open `http://localhost:<port>`, not 127.0.0.1: a passkey belongs to a name.

```sh
.venv/bin/python -m tests.e2e.watch sign_in_passkeys
```

| To see | Do |
|---|---|
| amy's recovery codes | `AMY2-2222`, `AMY3-3333`, up to `AMY9-9999`; her three passkeys are not in your browser, so use one of these |
| bob's second step, in `sign_in_two_step` | `BBB2-2222` up to `BBB9-9999`; an app shows today's codes, not the state's, so use one of these |
| "Confirm it's you" | sign in as amy, then `/_watch/later?minutes=1500` and delete bob |
| the ten minutes over | press Connect Claude, then `/_watch/later?minutes=11` |
| a sign-in left too long | stop at the second step, then `/_watch/later?minutes=11` |

The `fresh` states work only at start: `python -m tests.e2e.watch fresh`. The others switch in any order.

## Use it in a test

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

```sh
.venv/bin/pytest -m e2e tests/e2e/watch -n 2
```

| Use | For |
|---|---|
| `watch_state` | The app, put in a state. It has `state`, `step`, `download`, `play`, `get_json` and `post` |
| `viewport=` | `390`, `768`, `1280`, `1920` or `tv` |
| `capture.tv_context` | A TV already paired |
| `capture.step_frames` | Evenly spaced frames of an animation |
| `capture.timed_frames` | Frames in real time, for motion driven by script |
| `WATCH_FRAMES_DIR` | Where frames are saved, if not the test's own folder |
| `E2E_TRACES_DIR` | Where each page a failed test had open leaves its recording, for `playwright show-trace`. CI keeps them with the run, under Artifacts |

Two things are not real here: disk sizes come from the state, and, in the states with no folders on disk, a path is checked against `MEDIAMAN_DELETE_ROOTS` by name only. `tests/unit/domain/eviction` tests the real check. `server.py` explains every stand-in.
