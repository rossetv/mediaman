"""Full schema for a fresh mediaman database.

A single script applied by mediaman.platform.db.init_db on every open. Its
``CREATE … IF NOT EXISTS`` statements leave an already-populated
database as it is; its one ``INSERT OR IGNORE`` gives each TV page
without a person its owner, and adds nothing once every one has one.
"""

from __future__ import annotations

SCHEMA = """
-- === Settings / encrypted KV ===
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

-- === Authentication (users, sessions, login attempts, lockouts) ===
CREATE TABLE IF NOT EXISTS admin_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    email TEXT,
    role TEXT NOT NULL DEFAULT 'admin',
    -- 1 while this person lets their searches, ratings, requests and how their plays went go
    -- to the AI. The titles they played, their earlier picks and, of the server's owner, the
    -- stars in Plex go for their picks either way.
    ai_history INTEGER NOT NULL DEFAULT 1,
    -- 1 while search asks the AI on its own once this person pauses typing a request.
    ai_auto_ask INTEGER NOT NULL DEFAULT 1,
    -- The language this person hears first where a title has it (an ISO 639 code); NULL for
    -- the track Plex has selected.
    audio_lang TEXT,
    -- The language of the subtitles this person reads when the audio is in another; NULL for
    -- only the forced signs in the audio's language, 'off' for none at all.
    subtitle_lang TEXT,
    -- 1 while a paired TV playing for this person jumps past intros and credits by itself.
    tv_auto_skip INTEGER NOT NULL DEFAULT 1,
    -- 1 while the player evens out this person's loud and quiet sounds, where the browser can.
    reduce_loud INTEGER NOT NULL DEFAULT 0,
    -- 1 while the search panel shows this person Tonight (how long have you got, and what fits).
    search_tonight INTEGER NOT NULL DEFAULT 1,
    -- 1 or 0 once this person chose whether they get the weekly email; NULL while they never
    -- chose, when they get it unless their address left the newsletter before.
    notify_weekly INTEGER,
    -- 1 while this person is emailed when something they asked for is ready.
    notify_ready INTEGER NOT NULL DEFAULT 1,
    -- 1 while this person is emailed when something they asked for is still being searched
    -- for, or could not be found.
    notify_updates INTEGER NOT NULL DEFAULT 1,
    -- The address this person asked to change to, until the link mailed to it is opened or
    -- the change is cancelled; when they asked, and the nonce the link must carry.
    pending_email TEXT,
    pending_email_at TEXT,
    pending_email_nonce TEXT,
    -- When this person last used mediaman itself (not Plex's own apps), written at most every
    -- few minutes; the AI makes nothing for someone idle for two weeks.
    last_active_at TEXT,
    -- When the taste check-in for someone mediaman does not know yet first opened by itself
    -- for this person: it never does again.
    taste_invite_seen_at TEXT,
    -- Until when this person put the invitation to that check-in aside with its Not now.
    taste_invite_later_until TEXT
);

-- A person's audio and subtitles for a show or movie (title_key), kept until they go back to
-- their defaults. The stream ids are of rating_key, the item they were chosen on; the language
-- and kind carry the choice to the other episodes. subtitle is 'off', 'on' (the track
-- described), or NULL where only the audio was chosen.
CREATE TABLE IF NOT EXISTS user_track_choices (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    rating_key TEXT NOT NULL,
    audio_stream_id TEXT,
    audio_lang TEXT,
    subtitle TEXT CHECK (subtitle IN ('off', 'on')),
    subtitle_stream_id TEXT,
    subtitle_lang TEXT,
    subtitle_forced INTEGER NOT NULL DEFAULT 0,
    subtitle_hearing_impaired INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, title_key)
);

-- The languages (normalised ISO 639 codes) of the audio and subtitle tracks read from Plex: those
-- the library holds, offered first where a person picks a language.
CREATE TABLE IF NOT EXISTS track_languages (
    code TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);

-- A copy of a movie, an episode or a season asked for from Watch for another audio language, by
-- the item it was asked from (rating_key; season_key its season's), until Plex has it. service
-- is "radarr" for a film or "sonarr" for a series, arr_id its id in the engine; parts is JSON
-- {rating key: part id} of the file in Plex of the item, or of each episode of the season, when
-- it was asked for, so a new one is known; lacked lists the items of them that lacked the
-- language then, so one that has it now came, even where Plex kept its file's id. state is
-- "asked", then "ready" where the new file has the language, "lacks" where it does not, or
-- "gone" where it never came.
CREATE TABLE IF NOT EXISTS language_copies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    rating_key TEXT NOT NULL,
    season_key TEXT,
    scope TEXT NOT NULL CHECK (scope IN ('movie', 'episode', 'season')),
    language TEXT NOT NULL,
    service TEXT NOT NULL CHECK (service IN ('radarr', 'sonarr')),
    arr_id INTEGER NOT NULL,
    season_number INTEGER,
    episode_id INTEGER,
    parts TEXT NOT NULL DEFAULT '{}',
    lacked TEXT NOT NULL DEFAULT '[]',
    release_languages TEXT NOT NULL,
    quality TEXT NOT NULL,
    size_bytes INTEGER,
    asked_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'asked' CHECK (state IN ('asked', 'ready', 'lacks', 'gone')),
    done_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_language_copies_item ON language_copies(rating_key);
CREATE INDEX IF NOT EXISTS idx_language_copies_season ON language_copies(season_key);

-- A swap of the file of a film or an episode that cannot play for another copy, one per Plex
-- rating key, asked for by username: what the engine has it as (service and arr_id, as above,
-- and of an episode the one pressed and every one its file holds), the Plex library to scan
-- once it is in, its height and whether it could not play for its Dolby Vision. step is where
-- the swap is, with reason in a person's words; done_count the replacements completed. Of the
-- copy under way: the marks of the releases grabbed for the title or refused for it, the
-- release, its download, when it was grabbed, the file it replaces (as the swap first saw it),
-- the safety link to that file and the import command.
CREATE TABLE IF NOT EXISTS title_swaps (
    rating_key TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    name TEXT NOT NULL,
    media_id TEXT NOT NULL,
    section_id TEXT,
    service TEXT NOT NULL CHECK (service IN ('radarr', 'sonarr')),
    arr_id INTEGER NOT NULL,
    episode_id INTEGER,
    episode_ids TEXT NOT NULL DEFAULT '',
    height INTEGER,
    dolby_vision INTEGER NOT NULL DEFAULT 0,
    step TEXT NOT NULL CHECK (step IN ('looking', 'downloading', 'replacing', 'done',
        'waiting', 'retry', 'limit', 'not_in_arr')),
    reason TEXT,
    done_count INTEGER NOT NULL DEFAULT 0,
    grabbed TEXT NOT NULL DEFAULT '',
    release TEXT,
    download_id TEXT,
    grabbed_at TEXT,
    old_file_id INTEGER,
    old_path TEXT,
    safety_link TEXT,
    command_id INTEGER,
    pressed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_title_swaps_target ON title_swaps(service, arr_id);
CREATE INDEX IF NOT EXISTS idx_title_swaps_step ON title_swaps(step);

-- More of a title swap, by its rating key: old_size is the size of the file it replaces, as the
-- service gives it; sent what the swap sent that may take that file away, until the title is
-- seen with a file again: 'grab', 'import', or 'lost' where it was taken and not put back;
-- mark_pending is 1 while the title is still to be marked to refuse Dolby Vision; sent_at is
-- when the last import was sent.
CREATE TABLE IF NOT EXISTS title_swap_marks (
    rating_key TEXT PRIMARY KEY,
    old_size INTEGER,
    sent TEXT CHECK (sent IN ('grab', 'import', 'lost')),
    mark_pending INTEGER NOT NULL DEFAULT 0,
    sent_at TEXT
);

-- Each safety link a swap made, with the path on mediaman's disk of the library file it links
-- to and the rating key of the swap that made it, written before the link is: a link no swap
-- holds is put back there, where that swap still wants the old file, or let go by it.
CREATE TABLE IF NOT EXISTS title_swap_links (
    link TEXT PRIMARY KEY,
    original TEXT NOT NULL,
    made_at TEXT NOT NULL,
    rating_key TEXT NOT NULL
);

-- Plex's own selection of an item's part, held while a start has other tracks selected on Plex,
-- until it is put back. A NULL id was not changed.
CREATE TABLE IF NOT EXISTS plex_held_selections (
    rating_key TEXT PRIMARY KEY,
    part_id TEXT NOT NULL,
    audio_stream_id TEXT,
    subtitle_stream_id TEXT,
    held_at TEXT NOT NULL
);

-- The avatar a person set; without a row they have a default one. kind is "drawn" (choice) or
-- "upload" (file_name, in the data folder).
CREATE TABLE IF NOT EXISTS user_avatars (
    user_id INTEGER PRIMARY KEY REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    choice INTEGER,
    file_name TEXT UNIQUE,
    updated_at TEXT NOT NULL,
    CHECK ((kind = 'drawn' AND choice IS NOT NULL AND choice >= 1 AND file_name IS NULL)
        OR (kind = 'upload' AND file_name IS NOT NULL AND choice IS NULL))
);

CREATE TABLE IF NOT EXISTS admin_sessions (
    -- token is the primary key and holds the same SHA-256 as token_hash;
    -- lookups read token_hash. The raw session token is never stored.
    token TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    token_hash TEXT,
    last_used_at TEXT,
    fingerprint TEXT,
    issued_ip TEXT,
    device_label TEXT,
    -- Names the session to its owner without its token; random, never derived from it.
    public_id TEXT,
    -- 1 when its owner ticked Keep me signed in: a longer life, and no tie to the network.
    remembered INTEGER NOT NULL DEFAULT 0,
    -- 0 for a session whose cookie was issued SameSite=Strict, which its browser still holds.
    lax_cookie INTEGER NOT NULL DEFAULT 0,
    -- 1 once its owner answered the add-your-email prompt in this session, either way.
    email_prompt_done INTEGER NOT NULL DEFAULT 0
);

-- The TVs to play on. A page is a TV's browser its owner paired with a code; it holds the token
-- token_hash is of. An older one has no owner: an admin added it by address, for everyone.
CREATE TABLE IF NOT EXISTS tvs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT UNIQUE,
    address TEXT,
    udn TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    -- The play a restart may let it go on with: the last begun on it, until it ended.
    resume_play_id TEXT,
    -- That play as the TV last told of it, as JSON: whose, which title, where, which tracks, when.
    resume_state TEXT,
    -- The person chosen on the TV's own app; always one of its people (see tv_people_viewer_left).
    viewer_id INTEGER REFERENCES admin_users(id) ON DELETE SET NULL,
    -- 1 once the person chosen was unpaired from it, until someone is chosen again.
    viewer_gone INTEGER NOT NULL DEFAULT 0,
    -- 0 where the TV is to play SDR pictures and stereo sound, whatever it decodes.
    hdr_surround INTEGER NOT NULL DEFAULT 1,
    -- The quality that last played smoothly on Automatic: "original" or a ladder step.
    adapt_quality TEXT,
    -- The User-Agent HEVC failed on; HEVC is offered again once the TV's User-Agent differs.
    hevc_off_ua TEXT,
    CHECK ((kind = 'page' AND owner_id IS NOT NULL AND token_hash IS NOT NULL)
        OR (kind = 'older' AND owner_id IS NULL AND token_hash IS NULL AND address IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_tvs_owner ON tvs(owner_id);

-- Everyone a page TV is paired with; tvs.owner_id is whoever of them paired it first.
CREATE TABLE IF NOT EXISTS tv_people (
    tv_id INTEGER NOT NULL REFERENCES tvs(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    paired_at TEXT NOT NULL,
    -- The quality this person last chose on this TV; NULL plays the original where it can.
    quality TEXT,
    PRIMARY KEY (tv_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_tv_people_user ON tv_people(user_id);
INSERT OR IGNORE INTO tv_people (tv_id, user_id, paired_at)
    SELECT id, owner_id, created_at FROM tvs WHERE kind = 'page'
    AND NOT EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = tvs.id);
CREATE TRIGGER IF NOT EXISTS tv_people_first
AFTER INSERT ON tvs WHEN NEW.kind = 'page'
BEGIN
    INSERT OR IGNORE INTO tv_people (tv_id, user_id, paired_at)
        VALUES (NEW.id, NEW.owner_id, NEW.created_at);
END;
-- An image from before several people could share a TV hands it over by changing both at once.
CREATE TRIGGER IF NOT EXISTS tv_people_handed_over
AFTER UPDATE OF token_hash, owner_id ON tvs
WHEN NEW.kind = 'page' AND NEW.token_hash IS NOT OLD.token_hash
    AND NEW.owner_id IS NOT OLD.owner_id
BEGIN
    DELETE FROM tv_people WHERE tv_id = NEW.id;
    INSERT INTO tv_people (tv_id, user_id, paired_at)
        VALUES (NEW.id, NEW.owner_id, COALESCE(NEW.last_seen_at, NEW.created_at));
END;

-- Here and not where passwords change, so that none of the ways to change one leaves a TV paired.
CREATE TRIGGER IF NOT EXISTS tvs_end_with_password
AFTER UPDATE OF password_hash, must_change_password ON admin_users
WHEN NEW.password_hash <> OLD.password_hash OR NEW.must_change_password = 1
BEGIN
    DELETE FROM tvs WHERE owner_id = NEW.id;
END;
-- Before it, so that a TV paired with others too passes to them and only this person is unpaired.
CREATE TRIGGER IF NOT EXISTS tv_people_end_with_password
BEFORE UPDATE OF password_hash, must_change_password ON admin_users
WHEN NEW.password_hash <> OLD.password_hash OR NEW.must_change_password = 1
BEGIN
    DELETE FROM tv_people WHERE user_id = NEW.id;
    UPDATE tvs SET owner_id = (
        SELECT p.user_id FROM tv_people p WHERE p.tv_id = tvs.id ORDER BY p.paired_at, p.user_id LIMIT 1)
    WHERE owner_id = NEW.id AND EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = tvs.id);
END;
CREATE TRIGGER IF NOT EXISTS tv_people_outlive_owner
BEFORE DELETE ON admin_users
BEGIN
    DELETE FROM tv_people WHERE user_id = OLD.id;
    UPDATE tvs SET owner_id = (
        SELECT p.user_id FROM tv_people p WHERE p.tv_id = tvs.id ORDER BY p.paired_at, p.user_id LIMIT 1)
    WHERE owner_id = OLD.id AND EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = tvs.id);
END;

-- Per-person playback position for the Watch player. rating_key is the movie
-- or episode; media_item_id is the movie, or the season the episode belongs to.
CREATE TABLE IF NOT EXISTS watch_progress (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    rating_key TEXT NOT NULL,
    media_item_id TEXT,
    show_rating_key TEXT,
    position_s REAL NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0,
    watched INTEGER NOT NULL DEFAULT 0,
    credited_at TEXT,
    updated_at TEXT NOT NULL,
    seen_at TEXT,
    marked_at TEXT,
    PRIMARY KEY (username, rating_key)
);
CREATE INDEX IF NOT EXISTS idx_watch_progress_media_item ON watch_progress(media_item_id);
CREATE INDEX IF NOT EXISTS idx_watch_progress_user_updated ON watch_progress(username, updated_at);

-- The titles a person played here, which outlive the titles' own rows: their picks are
-- made from them.
CREATE TABLE IF NOT EXISTS played_titles (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    media_type TEXT NOT NULL,
    title TEXT NOT NULL,
    tmdb_id INTEGER,
    played_at TEXT NOT NULL,
    PRIMARY KEY (username, media_type, title)
);

-- Titles a person hid from Continue watching; they return when played again.
CREATE TABLE IF NOT EXISTS watch_dismissed (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    dismissed_at TEXT NOT NULL,
    PRIMARY KEY (username, title_key)
);

-- Two people who watch a title together: a play of it on a TV both are paired with saves its
-- place for each. title_key is the show's rating key, or the movie's. One row a pair, the
-- lower id first.
CREATE TABLE IF NOT EXISTS watch_together (
    title_key TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    with_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (title_key, user_id, with_id),
    CHECK (user_id < with_id)
);
CREATE INDEX IF NOT EXISTS idx_watch_together_with ON watch_together(with_id);
-- On tv_people, so that every way a person is unpaired ends the ties they no longer share a TV for,
-- and none comes back with a TV paired later.
CREATE TRIGGER IF NOT EXISTS watch_together_unpaired
AFTER DELETE ON tv_people
BEGIN
    DELETE FROM watch_together WHERE OLD.user_id IN (user_id, with_id)
        AND NOT EXISTS (SELECT 1 FROM tv_people mine
            JOIN tv_people theirs ON theirs.tv_id = mine.tv_id
            WHERE mine.user_id = watch_together.user_id
            AND theirs.user_id = watch_together.with_id);
END;

-- What TMDB says of each library title: media_items has only its ids. id_type is "movie" or
-- "tv" (TMDB ids) or "tvdb" (a show known by that id alone); details is NULL when TMDB has no
-- such title or marks it adult.
CREATE TABLE IF NOT EXISTS title_meta (
    id_type TEXT NOT NULL,
    id INTEGER NOT NULL,
    tmdb_id INTEGER,
    details TEXT,
    cast_json TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (id_type, id)
);

-- === Scanner (media items, scheduled actions, kept shows, audit log) ===
CREATE TABLE IF NOT EXISTS media_items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    show_title TEXT,
    season_number INTEGER,
    plex_library_id INTEGER NOT NULL,
    plex_rating_key TEXT NOT NULL,
    sonarr_id INTEGER,
    radarr_id INTEGER,
    show_rating_key TEXT,
    added_at TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    poster_path TEXT,
    last_watched_at TEXT,
    last_scanned_at TEXT,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    tracked_files TEXT,
    episode_count INTEGER,
    -- JSON [{"key", "number", "path"}]: the season's episodes in Plex.
    episode_keys TEXT,
    -- The movie's, or the first year of a season's show.
    year INTEGER,
    -- What each id last was, for keeps: Plex may lose a match and find it again.
    last_tmdb_id INTEGER,
    last_tvdb_id INTEGER,
    first_listed_at TEXT,
    -- 1 when its library was read and it was not in it; 2 when it was, and none of
    -- its files was on the disk while a title of another library has its ids.
    unlisted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS deleted_media (
    audit_id INTEGER PRIMARY KEY,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    season_number INTEGER,
    title TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL REFERENCES media_items(id),
    action TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    execute_at TEXT,
    -- token is NULL once the row carries its token_hash; lookups read token_hash.
    token TEXT UNIQUE,
    token_used INTEGER NOT NULL DEFAULT 0,
    snoozed_at TEXT,
    snooze_duration TEXT,
    notified INTEGER NOT NULL DEFAULT 0,
    is_reentry INTEGER NOT NULL DEFAULT 0,
    delete_status TEXT NOT NULL DEFAULT 'pending',
    token_hash TEXT,
    -- JSON {"paths": [...], "bytes": n}: what earlier passes of this deletion removed.
    removed_files TEXT
);

-- Booked deletions Radarr/Sonarr was still to be told of when the library moved into the engine,
-- by their audit entry. Read once, to mark their titles evicted, and kept for a rollback.
CREATE TABLE IF NOT EXISTS pending_unmonitors (
    audit_id INTEGER PRIMARY KEY,
    radarr_id INTEGER,
    sonarr_id INTEGER,
    tracked_files TEXT,
    removed_files TEXT
);

-- Keeps of items Plex stopped listing, given back if Plex lists them again.
CREATE TABLE IF NOT EXISTS pruned_keeps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    action TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    execute_at TEXT,
    token_used INTEGER NOT NULL,
    snoozed_at TEXT,
    snooze_duration TEXT,
    -- What finds the new key of a film or season Plex lists with other files.
    tmdb_id INTEGER,
    plex_library_id INTEGER,
    tvdb_id INTEGER,
    -- JSON list of the other libraries where a title with these ids was given the keep.
    given_libraries TEXT,
    -- JSON list of the keys given it there: one that loses it to a person uses the ids up.
    given_to TEXT,
    -- JSON [{"path"}]: its files, which find it under a key with neither its path nor its ids.
    tracked_files TEXT
);
CREATE INDEX IF NOT EXISTS idx_pruned_keeps_media ON pruned_keeps(media_item_id);
CREATE INDEX IF NOT EXISTS idx_pruned_keeps_file_path ON pruned_keeps(file_path);

-- Seasons of kept shows Plex stopped listing: where a show listed under a new key is found.
CREATE TABLE IF NOT EXISTS pruned_show_seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    show_rating_key TEXT NOT NULL,
    media_item_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    -- The show's, and as in pruned_keeps.
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    plex_library_id INTEGER,
    given_libraries TEXT,
    given_to TEXT,
    tracked_files TEXT
);
CREATE INDEX IF NOT EXISTS idx_pruned_show_seasons_show ON pruned_show_seasons(show_rating_key);
CREATE INDEX IF NOT EXISTS idx_pruned_show_seasons_file_path ON pruned_show_seasons(file_path);

-- Watch progress in items Plex stopped listing, given back if Plex lists them again.
CREATE TABLE IF NOT EXISTS pruned_progress (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    rating_key TEXT NOT NULL,
    media_item_id TEXT NOT NULL,
    show_rating_key TEXT,
    position_s REAL NOT NULL,
    duration_s REAL NOT NULL,
    watched INTEGER NOT NULL,
    credited_at TEXT,
    updated_at TEXT NOT NULL,
    seen_at TEXT,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    episode_path TEXT,
    episode_number INTEGER,
    pruned_at TEXT NOT NULL,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    PRIMARY KEY (username, rating_key)
);

-- When items Plex stopped listing were last watched, for the key Plex lists them under next.
CREATE TABLE IF NOT EXISTS pruned_watches (
    media_item_id TEXT PRIMARY KEY,
    file_path TEXT NOT NULL,
    season_number INTEGER,
    show_title TEXT,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    last_watched_at TEXT NOT NULL,
    last_tmdb_id INTEGER,
    last_tvdb_id INTEGER,
    -- As in pruned_keeps.
    tracked_files TEXT
);
CREATE INDEX IF NOT EXISTS idx_pruned_watches_file_path ON pruned_watches(file_path);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    space_reclaimed_bytes INTEGER,
    created_at TEXT NOT NULL,
    actor TEXT,
    -- admin_users.id, which is never reused. No foreign key: rows outlive the account.
    actor_id INTEGER
);

CREATE TABLE IF NOT EXISTS kept_shows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    show_rating_key TEXT NOT NULL UNIQUE,
    show_title TEXT NOT NULL,
    action TEXT NOT NULL,
    execute_at TEXT,
    snooze_duration TEXT,
    created_at TEXT NOT NULL
);

-- === Recommendations (cached suggestions, ratings cache) ===
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    year INTEGER,
    media_type TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'personal',
    tmdb_id INTEGER,
    imdb_id TEXT,
    description TEXT,
    reason TEXT,
    poster_url TEXT,
    trailer_url TEXT,
    rating REAL,
    rt_rating TEXT,
    tagline TEXT,
    runtime INTEGER,
    genres TEXT,
    cast_json TEXT,
    director TEXT,
    trailer_key TEXT,
    imdb_rating TEXT,
    metascore TEXT,
    batch_id TEXT,
    downloaded_at TEXT,
    created_at TEXT NOT NULL,
    backdrop_url TEXT,
    adult_checked INTEGER
);

-- One person's own AI picks. Apart from suggestions, whose rows everyone sees.
CREATE TABLE IF NOT EXISTS user_picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    title TEXT NOT NULL,
    year INTEGER,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    imdb_id TEXT,
    description TEXT,
    reason TEXT,
    -- JSON list of the titles this person played that led to the pick.
    because_of TEXT,
    poster_url TEXT,
    trailer_url TEXT,
    rating REAL,
    rt_rating TEXT,
    tagline TEXT,
    runtime INTEGER,
    genres TEXT,
    cast_json TEXT,
    director TEXT,
    trailer_key TEXT,
    imdb_rating TEXT,
    metascore TEXT,
    backdrop_url TEXT,
    -- 1 when plays in Plex's own apps were among what the batch was made from.
    uses_plex INTEGER NOT NULL DEFAULT 0,
    batch_id TEXT NOT NULL,
    downloaded_at TEXT,
    created_at TEXT NOT NULL,
    adult_checked INTEGER,
    -- How well the pick fits the person, 0 to 10, never shown: fit_parts holds the score and
    -- evidence of each criterion as JSON, fit_at when it was last reviewed.
    fit_score INTEGER,
    fit_parts TEXT,
    fit_at TEXT,
    UNIQUE (username, batch_id, media_type, tmdb_id)
);
CREATE INDEX IF NOT EXISTS idx_user_picks_user_batch ON user_picks(username, batch_id);

-- Each person's visits to their picks: when the last page load began (a load within 30
-- minutes of it is the same sitting), when the picks were last read (picks made after that
-- are new on the next visit), the cut-off this visit uses, and the pick shown large at the
-- top this time.
CREATE TABLE IF NOT EXISTS recommended_visits (
    username TEXT PRIMARY KEY REFERENCES admin_users(username) ON DELETE CASCADE,
    visited_at TEXT NOT NULL,
    seen_at TEXT,
    previous_at TEXT,
    spotlight TEXT
);

-- When each title was last shown large at the top of a person's picks.
CREATE TABLE IF NOT EXISTS recommended_spotlights (
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    shown_at TEXT NOT NULL,
    PRIMARY KEY (username, title_key)
);

-- When a person first opened the card of one of their own picks from Recommended.
CREATE TABLE IF NOT EXISTS user_pick_opens (
    pick_id INTEGER PRIMARY KEY REFERENCES user_picks(id) ON DELETE CASCADE,
    opened_at TEXT NOT NULL
);

-- What the AI makes of one person's taste, shown to them alone. portrait: the model's answer
-- (JSON); summary: its words to them; fingerprint: of what it was made from; with_history: 1
-- when their ratings, searches and how their plays went were among that. note: what the person
-- added or corrected, which counts above the rest. asked_at: the last update a note asked for.
-- prev_shares: each lane's share in the portrait this one replaced (JSON, by key), so what
-- moved can be shown. seen_made_at: the made_at of the portrait the person last looked over.
-- made_by: "scan" or "person", whoever had the portrait made; NULL, from before it was kept,
-- is read as "scan".
CREATE TABLE IF NOT EXISTS taste_portraits (
    user_id INTEGER PRIMARY KEY REFERENCES admin_users(id) ON DELETE CASCADE,
    portrait TEXT,
    summary TEXT,
    made_at TEXT,
    fingerprint TEXT,
    with_history INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    note_at TEXT,
    asked_at TEXT,
    prev_shares TEXT,
    seen_made_at TEXT,
    made_by TEXT
);

-- Each call to make one person's taste portrait, by "scan" or "person": one at a time for each,
-- the daily caps of those a note asked for, and the wait after one that failed.
CREATE TABLE IF NOT EXISTS taste_portrait_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_taste_portrait_runs_user ON taste_portrait_runs(user_id, started_at);
CREATE INDEX IF NOT EXISTS idx_taste_portrait_runs_started ON taste_portrait_runs(started_at);

-- A style a person asked for more (1) or less (-1) of, by the key their portrait gave it. name
-- and anchors (JSON) are kept with it, so the choice outlives a portrait that drops the style.
CREATE TABLE IF NOT EXISTS user_style_choices (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    name TEXT NOT NULL,
    anchors TEXT NOT NULL DEFAULT '[]',
    choice INTEGER NOT NULL CHECK (choice IN (-1, 1)),
    chosen_at TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);

-- What a person and mediaman said to each other of their taste: their last 40 messages.
CREATE TABLE IF NOT EXISTS user_taste_chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('person', 'mediaman')),
    text TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 500),
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_taste_chat_user ON user_taste_chat(user_id, id);
CREATE TRIGGER IF NOT EXISTS user_taste_chat_bound
AFTER INSERT ON user_taste_chat
BEGIN
    DELETE FROM user_taste_chat WHERE user_id = NEW.user_id AND id NOT IN (
        SELECT id FROM user_taste_chat WHERE user_id = NEW.user_id ORDER BY id DESC LIMIT 40);
END;

-- Each try at making one person's picks, for their refresh wait and the daily cap. intro: the
-- line the run wrote to open the person's weekly email.
CREATE TABLE IF NOT EXISTS user_pick_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    intro TEXT
);
CREATE INDEX IF NOT EXISTS idx_user_pick_runs_user ON user_pick_runs(username, started_at);
CREATE INDEX IF NOT EXISTS idx_user_pick_runs_started ON user_pick_runs(started_at);

-- The Plex account a person linked as their own, and their plays in Plex's apps.
CREATE TABLE IF NOT EXISTS plex_links (
    username TEXT PRIMARY KEY REFERENCES admin_users(username) ON DELETE CASCADE,
    plex_account_id INTEGER NOT NULL UNIQUE,
    server_account_id INTEGER NOT NULL UNIQUE,
    plex_name TEXT NOT NULL,
    server_id TEXT NOT NULL,
    linked_at TEXT NOT NULL,
    last_read_at TEXT,
    -- JSON list of the Plex libraries the plays held here cover.
    libraries TEXT,
    last_tried_at TEXT
);

-- When a person's link went to someone else who proved the account theirs, until they dismiss it.
CREATE TABLE IF NOT EXISTS plex_link_moves (
    username TEXT PRIMARY KEY REFERENCES admin_users(username) ON DELETE CASCADE,
    moved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plex_plays (
    username TEXT NOT NULL REFERENCES plex_links(username) ON DELETE CASCADE,
    history_key TEXT NOT NULL,
    media_type TEXT NOT NULL,
    title TEXT NOT NULL,
    show_title TEXT,
    show_rating_key TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    rating_key TEXT,
    viewed_at TEXT NOT NULL,
    library_id TEXT,
    PRIMARY KEY (username, history_key)
);
CREATE INDEX IF NOT EXISTS idx_plex_plays_user_viewed ON plex_plays(username, viewed_at);
CREATE INDEX IF NOT EXISTS idx_plex_plays_user_title ON plex_plays(username, rating_key);

-- How a person rated a title: -2, -1, 1 or 2. The title's name is for the AI, which knows no ids.
CREATE TABLE IF NOT EXISTS user_ratings (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    level INTEGER NOT NULL CHECK (level IN (-2, -1, 1, 2)),
    title TEXT,
    year INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id)
);

-- The films and shows a person marked watched, by TMDB id. A show is marked up to a season: whole
-- seasons, but of those in episodes (JSON, their numbers by season) only these. partly is 1 once
-- some of it was taken back.
CREATE TABLE IF NOT EXISTS user_seen_titles (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    through_season INTEGER CHECK ((media_type = 'tv') = (through_season IS NOT NULL)),
    episodes TEXT,
    partly INTEGER NOT NULL DEFAULT 0,
    in_library INTEGER NOT NULL DEFAULT 0,
    title TEXT,
    year INTEGER,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id)
);

-- The films and seasons a person was asked to rate at the end, each once. season_number is 0
-- for a film: a NULL would let it be stored twice.
CREATE TABLE IF NOT EXISTS user_rating_asks (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL DEFAULT 0,
    asked_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id, season_number)
);

-- === AI in search (recent searches, phrases, answers) ===
-- phrase_key is the phrase trimmed and case-folded, so a search made again moves up.
CREATE TABLE IF NOT EXISTS user_searches (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    phrase_key TEXT NOT NULL,
    phrase TEXT NOT NULL CHECK (length(phrase) BETWEEN 1 AND 200),
    searched_at TEXT NOT NULL,
    PRIMARY KEY (user_id, phrase_key)
);
CREATE INDEX IF NOT EXISTS idx_user_searches_user_searched ON user_searches(user_id, searched_at);
CREATE TRIGGER IF NOT EXISTS user_searches_bound
AFTER INSERT ON user_searches
BEGIN
    DELETE FROM user_searches WHERE user_id = NEW.user_id AND phrase_key NOT IN (
        SELECT phrase_key FROM user_searches WHERE user_id = NEW.user_id
        ORDER BY searched_at DESC, rowid DESC LIMIT 50);
END;

-- The search phrases suggested to a person: a JSON list.
CREATE TABLE IF NOT EXISTS user_ai_phrases (
    user_id INTEGER PRIMARY KEY REFERENCES admin_users(id) ON DELETE CASCADE,
    phrases TEXT NOT NULL,
    made_at TEXT NOT NULL
);

-- Answers kept as JSON. kind says what was asked for; query_key is the request, normalised.
CREATE TABLE IF NOT EXISTS user_ai_answers (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    query_key TEXT NOT NULL,
    answer TEXT NOT NULL,
    made_at TEXT NOT NULL,
    PRIMARY KEY (user_id, kind, query_key)
);
CREATE INDEX IF NOT EXISTS idx_user_ai_answers_user_made ON user_ai_answers(user_id, made_at);
CREATE TRIGGER IF NOT EXISTS user_ai_answers_bound
AFTER INSERT ON user_ai_answers
BEGIN
    DELETE FROM user_ai_answers WHERE user_id = NEW.user_id AND rowid NOT IN (
        SELECT rowid FROM user_ai_answers WHERE user_id = NEW.user_id
        ORDER BY made_at DESC, rowid DESC LIMIT 100);
END;

-- Each try at an AI call for a person's search, for the limits per person and for everyone.
CREATE TABLE IF NOT EXISTS user_ai_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_user_ai_runs_user ON user_ai_runs(user_id, kind, started_at);
CREATE INDEX IF NOT EXISTS idx_user_ai_runs_started ON user_ai_runs(started_at);

CREATE TABLE IF NOT EXISTS ratings_cache (
    tmdb_id INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    imdb_rating TEXT,
    rt_rating TEXT,
    metascore TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (tmdb_id, media_type)
);

-- === Downloads (NZBGet matches, notifications, redownload audits) ===
CREATE TABLE IF NOT EXISTS download_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    service TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    tvdb_id INTEGER,
    claimed_at TEXT,
    season_number INTEGER,
    username TEXT,
    -- When the "still looking" mail was claimed for the row; it goes once.
    looking_sent_at TEXT,
    -- When auto-abandon gave the title up, closing the row; the seasons it gave up, as JSON;
    -- when the "couldn't find it" mail was claimed.
    gave_up_at TEXT,
    gave_up_seasons TEXT,
    gave_up_sent_at TEXT,
    -- Of a note whose ask the engine may not have taken: the seasons asked, as JSON, null for all.
    unread_ask TEXT,
    -- When the "ready" mail was written down as sent, just before it went; it goes once.
    ready_sent_at TEXT
);

-- What a person asked to download, for the top bar to show them their own. done_at: when the
-- title stopped downloading; what downloads of it after that (an upgrade) is not theirs.
CREATE TABLE IF NOT EXISTS user_download_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    requested_at TEXT NOT NULL,
    done_at TEXT,
    -- 1 when this ask is what made something wanted, so that taking it back may stop it:
    -- of a show the seasons in started_seasons (a JSON list), else the whole title.
    started INTEGER NOT NULL DEFAULT 0,
    started_seasons TEXT,
    -- The seasons of a show they asked to have, as a JSON list, -1 for those yet to come;
    -- NULL reads as the whole title.
    asked_seasons TEXT
);
CREATE INDEX IF NOT EXISTS idx_user_download_requests_title
    ON user_download_requests(media_type, tmdb_id);

-- Each ask of a person's, kept when the request above is forgotten, to tell what came of it.
-- seasons: of a show those asked for, as a JSON list, -1 for the whole of it; empty for an ask of
-- another copy. ended_at: when the request was done or taken back; what comes after is not its.
CREATE TABLE IF NOT EXISTS asks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    seasons TEXT NOT NULL,
    asked_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_asks_title ON asks(user_id, media_type, tmdb_id);

-- What a person took back: their asks of the title from before then are no longer theirs.
CREATE TABLE IF NOT EXISTS cancelled_requests (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'tv')),
    tmdb_id INTEGER NOT NULL,
    cancelled_at TEXT NOT NULL,
    PRIMARY KEY (user_id, media_type, tmdb_id)
);

CREATE TABLE IF NOT EXISTS recent_downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dl_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT 'movie',
    poster_url TEXT DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- === Throttles and tokens ===
CREATE TABLE IF NOT EXISTS login_failures (
    username TEXT PRIMARY KEY,
    failure_count INTEGER NOT NULL DEFAULT 0,
    first_failure_at TEXT,
    locked_until TEXT
);

-- Which engine row each Sonarr or Radarr record became when the library moved into the
-- engine, so tables keyed by arr ids can be rebuilt. Not an engine_ table: those are
-- dropped and rebuilt when the engine schema changes.
CREATE TABLE IF NOT EXISTS arr_id_map (
    service TEXT NOT NULL CHECK (service IN ('sonarr', 'radarr')),
    arr_kind TEXT NOT NULL
        CHECK (arr_kind IN ('series', 'episode', 'movie', 'episodefile', 'moviefile')),
    arr_id INTEGER NOT NULL,
    engine_id INTEGER NOT NULL,
    PRIMARY KEY (service, arr_kind, arr_id)
);

CREATE TABLE IF NOT EXISTS keep_tokens_used (
    token_hash TEXT PRIMARY KEY,
    used_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS used_download_tokens (
    token_hash TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL,
    used_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    error TEXT,
    owner_id TEXT,
    heartbeat_at TEXT
);

CREATE TABLE IF NOT EXISTS refresh_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    error TEXT,
    owner_id TEXT,
    heartbeat_at TEXT
);

CREATE TABLE IF NOT EXISTS newsletter_deliveries (
    scheduled_action_id INTEGER NOT NULL,
    recipient TEXT NOT NULL,
    sent_at TEXT,
    error TEXT,
    attempted_at TEXT NOT NULL,
    PRIMARY KEY (scheduled_action_id, recipient)
);

CREATE TABLE IF NOT EXISTS reauth_tickets (
    session_token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delete_intents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_item_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    last_error TEXT,
    confirmed_at TEXT,
    files TEXT
);

-- Bytes evicted from a disk on a day, against what that day allowed.
CREATE TABLE IF NOT EXISTS eviction_days (
    disk_key TEXT NOT NULL,
    day TEXT NOT NULL,
    evicted_bytes INTEGER NOT NULL DEFAULT 0,
    allowed_bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (disk_key, day)
);

-- Why a disk is not being cleared right now; kind is waiting, untrusted, limit, stopped or cannot_tell.
-- reclaimable_bytes is what the disk's line could still free; held lists, as JSON objects of
-- title, kind (waiting or limit) and need, the other downloads the disk leaves waiting; on a
-- stopped notice, every download waiting on the disk. free_bytes is the free space read when
-- eviction stopped. On a limit notice, next_bytes is the size of the next title to go when that
-- is over a whole day's limit.
CREATE TABLE IF NOT EXISTS eviction_notices (
    disk_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    detail TEXT,
    need_bytes INTEGER,
    for_title TEXT,
    updated_at TEXT,
    reclaimable_bytes INTEGER,
    held TEXT,
    free_bytes INTEGER,
    for_key TEXT,
    next_bytes INTEGER
);

-- What an eviction event knew, by its audit entry: the disk, how much room was short when it
-- began, free space before and after the title went, the download the room was for, and the
-- keep-free amount then; on a stop, the title whose eviction freed no space.
CREATE TABLE IF NOT EXISTS eviction_facts (
    audit_id INTEGER PRIMARY KEY,
    disk_key TEXT,
    need_bytes INTEGER,
    free_before_bytes INTEGER,
    free_after_bytes INTEGER,
    for_title TEXT,
    keep_free_bytes INTEGER,
    evicted_title TEXT
);

-- Whether a title could be downloaded again; reason is none_found, hand_picked, not_in_arr or error.
CREATE TABLE IF NOT EXISTS copy_checks (
    media_item_id TEXT PRIMARY KEY,
    checked_at TEXT,
    found INTEGER NOT NULL DEFAULT 0,
    reason TEXT
);

-- The AI calls of each month (YYYY-MM, UTC) by provider, and their estimated cost in US dollars.
CREATE TABLE IF NOT EXISTS ai_usage (
    month TEXT NOT NULL,
    provider TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (month, provider)
);

-- The month's AI budget mails, one row a level (warn at 80% of the cap, cap at all of it): the
-- row is claimed before the mails go, so each is sent once a month whatever runs at once.
-- tries counts the attempts of a mail no admin has taken yet; 0 once one has.
CREATE TABLE IF NOT EXISTS ai_budget_mails (
    month TEXT NOT NULL,
    level TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    tries INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (month, level)
);

-- Each admin's AI budget pop-up dismissed, by month and level, so it is not shown again.
CREATE TABLE IF NOT EXISTS ai_budget_seen (
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    level TEXT NOT NULL,
    PRIMARY KEY (user_id, month, level)
);

CREATE TABLE IF NOT EXISTS eviction_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_scheduled_actions_media ON scheduled_actions(media_item_id);
CREATE INDEX IF NOT EXISTS idx_scheduled_actions_execute ON scheduled_actions(execute_at);
CREATE INDEX IF NOT EXISTS idx_scheduled_actions_token ON scheduled_actions(token);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scheduled_actions_token_hash ON scheduled_actions(token_hash) WHERE token_hash IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_scheduled_actions_unique_active_deletion ON scheduled_actions(media_item_id) WHERE action='scheduled_deletion' AND token_used=0 AND (delete_status IS NULL OR delete_status='pending');
-- === Claude (MCP) connections: an OAuth authorisation server for public clients ===
-- Every token and code is stored only as its SHA-256 hash.
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    metadata TEXT NOT NULL,
    client_name TEXT,
    created_at TEXT NOT NULL,
    -- Set when a code was first exchanged for this client; unapproved clients are purged.
    approved_at TEXT,
    -- The latest code exchange or refresh; approved clients with no connection are purged a
    -- month after it.
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS mcp_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    refresh_hash TEXT NOT NULL UNIQUE,
    prev_refresh_hash TEXT,
    rotated_at TEXT,
    -- The current refresh token, sealed under the previous one, so a retry inside the grace
    -- window gets the same pair back.
    grace_blob TEXT,
    refresh_expires TEXT NOT NULL,
    reauth_until TEXT,
    -- The resource the grant was issued for, if the client named one.
    resource TEXT
);
-- Every refresh token a connection has spent, so replaying any of them revokes it.
CREATE TABLE IF NOT EXISTS mcp_spent_refresh (
    token_hash TEXT PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_access_tokens (
    token_hash TEXT PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    resource TEXT,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mcp_confirmations (
    code_hash TEXT PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    payload TEXT NOT NULL,
    digest TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
-- A release the quality rules refused, one row a title, episode and quality. season and
-- episode are -1 for a film, episode alone for a whole season. Not named engine_: the engine's
-- schema drops such a table from a database it has not stamped yet.
CREATE TABLE IF NOT EXISTS turned_down (
    kind TEXT NOT NULL,
    title_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    episode INTEGER NOT NULL,
    quality TEXT NOT NULL,
    release_title TEXT NOT NULL,
    size_bytes INTEGER,
    minutes REAL,
    dolby_vision INTEGER NOT NULL,
    languages TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (kind, title_id, season, episode, quality)
);
-- The move of files that lie under one show to the other show of its name that they are of. Not
-- named engine_ either, though its ids are the engine's. state is running, stopped, done or
-- closed; back is 1 once what was moved goes back; waiting is why it cannot go on now, as JSON;
-- doubted_since is since when Plex does not say who watches.
CREATE TABLE IF NOT EXISTS show_moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL,
    -- NULL until the other show is in the library.
    other_id INTEGER,
    other_tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    other TEXT NOT NULL,
    state TEXT NOT NULL,
    back INTEGER NOT NULL DEFAULT 0,
    waiting TEXT,
    doubted_since TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_show_moves_open ON show_moves(series_id)
    WHERE state IN ('running', 'stopped');
-- One file of a move. Its step goes from planned over moving and recorded to moved, and the same
-- again with back = 1; or it is left, for the reason. Paths are relative to their show's folder.
-- from_episodes holds [id, monitored] pairs and to_episodes ids; shown_at is the [season, number]
-- of each episode it was to be in the other show, as a person was told; marks is what was known of it.
-- waiting is why it alone cannot go on, as in show_moves, tried so often and again at retry_at.
-- doubted_since is since when it waits for someone who may only be watching it.
CREATE TABLE IF NOT EXISTS show_move_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    move_id INTEGER NOT NULL REFERENCES show_moves(id) ON DELETE CASCADE,
    file_id INTEGER NOT NULL,
    step TEXT NOT NULL DEFAULT 'planned',
    back INTEGER NOT NULL DEFAULT 0,
    source_path TEXT NOT NULL,
    target_path TEXT,
    size_bytes INTEGER,
    from_episodes TEXT NOT NULL,
    to_episodes TEXT,
    shown_at TEXT NOT NULL,
    marks TEXT NOT NULL,
    reason TEXT,
    waiting TEXT,
    tries INTEGER NOT NULL DEFAULT 0,
    retry_at TEXT,
    doubted_since TEXT,
    UNIQUE (move_id, file_id)
);
CREATE INDEX IF NOT EXISTS idx_mcp_connections_user ON mcp_connections(user_id);
CREATE INDEX IF NOT EXISTS idx_mcp_connections_prev ON mcp_connections(prev_refresh_hash);
CREATE INDEX IF NOT EXISTS idx_oauth_access_tokens_connection ON oauth_access_tokens(connection_id);
CREATE INDEX IF NOT EXISTS idx_oauth_codes_user ON oauth_codes(user_id);
CREATE INDEX IF NOT EXISTS idx_mcp_spent_refresh_connection ON mcp_spent_refresh(connection_id);
-- Here and not where passwords change, so that none of the ways to change one, or to demand a
-- new one, leaves a Claude connection alive.
CREATE TRIGGER IF NOT EXISTS mcp_end_with_password
AFTER UPDATE OF password_hash, must_change_password ON admin_users
WHEN NEW.password_hash <> OLD.password_hash OR NEW.must_change_password = 1
BEGIN
    DELETE FROM oauth_access_tokens WHERE connection_id IN
        (SELECT id FROM mcp_connections WHERE user_id = NEW.id);
    DELETE FROM mcp_confirmations WHERE connection_id IN
        (SELECT id FROM mcp_connections WHERE user_id = NEW.id);
    DELETE FROM mcp_connections WHERE user_id = NEW.id;
    DELETE FROM oauth_codes WHERE user_id = NEW.id;
END;

CREATE INDEX IF NOT EXISTS idx_audit_log_media ON audit_log(media_item_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_log_action ON audit_log(action);
CREATE INDEX IF NOT EXISTS idx_audit_log_actor ON audit_log(actor) WHERE actor IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_admin_sessions_expires ON admin_sessions(expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_admin_sessions_token_hash ON admin_sessions(token_hash);
CREATE INDEX IF NOT EXISTS idx_admin_sessions_username ON admin_sessions(username);
CREATE INDEX IF NOT EXISTS idx_media_items_plex_library_id ON media_items(plex_library_id);
CREATE INDEX IF NOT EXISTS idx_media_items_media_type ON media_items(media_type);
CREATE INDEX IF NOT EXISTS idx_media_items_file_path ON media_items(file_path);
CREATE INDEX IF NOT EXISTS idx_media_items_show_rating_key ON media_items(show_rating_key);
CREATE INDEX IF NOT EXISTS idx_used_download_tokens_expires ON used_download_tokens(expires_at);
CREATE INDEX IF NOT EXISTS idx_newsletter_deliveries_action ON newsletter_deliveries(scheduled_action_id);
CREATE INDEX IF NOT EXISTS idx_reauth_tickets_username ON reauth_tickets(username);
CREATE INDEX IF NOT EXISTS idx_delete_intents_completed ON delete_intents(completed_at) WHERE completed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_download_notifications_claimed ON download_notifications(claimed_at) WHERE notified=2;
-- For reading what was asked for and deleted of a few titles, however long the history.
CREATE INDEX IF NOT EXISTS idx_download_notifications_tmdb_id ON download_notifications(tmdb_id);
CREATE INDEX IF NOT EXISTS idx_download_notifications_title ON download_notifications(title);
CREATE INDEX IF NOT EXISTS idx_deleted_media_tmdb_id ON deleted_media(tmdb_id);

-- Tamper-evidence triggers on audit_log. UPDATE and DELETE are forbidden;
-- dropping the trigger to bypass them shows up in sqlite_master and is
-- visible to any operator running .schema. INSERT remains unrestricted.
CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log rows are append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log rows are append-only');
END;
"""
