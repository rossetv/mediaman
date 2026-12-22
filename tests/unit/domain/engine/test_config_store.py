"""The config store: profile bounds, encrypted secrets bound to their row, status, mappings."""

from __future__ import annotations

import socket
import sqlite3
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from cryptography.exceptions import InvalidTag

from mediaman.domain.engine import config_store as cs
from mediaman.platform.crypto import decrypt_value

KEY = "k" * 64
OTHER_KEY = "z" * 64
NOW = "2026-01-01T12:00:00+00:00"
LADDER = {"sd": 1, "hd": 2, "uhd": 3}


def rank(name):
    return LADDER.get(name)


@pytest.fixture(autouse=True)
def _no_profiles_yet(conn):
    """Without the two a new database starts with: these tests are of what is added."""
    conn.execute("DELETE FROM engine_quality_profiles")
    conn.commit()


def _profile(conn, **kw):
    args = {"name": "Std", "kind": "movie", "min_quality": "sd", "cutoff_quality": "hd"}
    args |= {"max_quality": "uhd", "rank": rank} | kw
    return cs.add_profile(conn, **args)


def _indexer(conn, key="plain-api-key", **kw):
    return cs.add_indexer(
        conn, KEY, name="Example", base_url="https://idx.example", api_key=key, now=NOW, **kw
    )


def _stored(conn, table, column, row_id):
    return conn.execute(f"SELECT {column} FROM {table} WHERE id = ?", (row_id,)).fetchone()[0]


# --- profiles and library settings ---


def test_a_profile_round_trips_with_its_options(conn):
    pid = _profile(conn, refused_terms=["cam"], upgrades_allowed=False, min_mb_per_min=1.0)
    got = cs.get_profile(conn, pid)
    assert got["refused_terms"] == ["cam"]
    assert got["upgrades_allowed"] == 0
    assert [p["id"] for p in cs.list_profiles(conn)] == [pid]


@pytest.mark.parametrize(
    "bounds",
    [
        {"min_quality": "uhd", "cutoff_quality": "hd", "max_quality": "uhd"},
        {"min_quality": "sd", "cutoff_quality": "hd", "max_quality": "sd"},
        {"min_quality": "sd", "cutoff_quality": "imaginary", "max_quality": "uhd"},
    ],
)
def test_profile_bounds_out_of_order_or_off_the_ladder_are_refused(conn, bounds):
    with pytest.raises(ValueError):
        _profile(conn, **bounds)
    assert cs.list_profiles(conn) == []


def test_update_profile_checks_the_bounds_as_they_would_stand(conn):
    pid = _profile(conn)
    with pytest.raises(ValueError):
        cs.update_profile(conn, pid, rank, max_quality="sd")
    cs.update_profile(conn, pid, rank, cutoff_quality="uhd", refused_terms=["x"])
    got = cs.get_profile(conn, pid)
    assert (got["cutoff_quality"], got["refused_terms"]) == ("uhd", ["x"])


def test_unknown_profile_kind_and_field_are_refused(conn):
    with pytest.raises(ValueError):
        _profile(conn, kind="anime")
    with pytest.raises(ValueError):
        _profile(conn, bogus=1)


def test_library_settings_link_a_library_to_its_root_folder(conn):
    conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at) VALUES ('tv', '/media/tv', ?)",
        (NOW,),
    )
    pid = _profile(conn, kind="tv")
    cs.set_library_settings(conn, "7", kind="tv", profile_id=pid, root_folder_id=1)
    cs.set_library_settings(
        conn, "7", kind="tv", profile_id=pid, root_folder_id=1, monitor_new="none"
    )
    got = cs.get_library_settings(conn, "7")
    assert (got["root_folder_id"], got["monitor_new"]) == (1, "none")
    assert len(cs.list_library_settings(conn)) == 1
    with pytest.raises(ValueError):
        cs.set_library_settings(conn, "8", kind="tv", monitor_new="sometimes")


# --- indexers ---


def test_the_api_key_is_stored_encrypted_and_bound_to_its_row(conn):
    iid = _indexer(conn)
    token = _stored(conn, "engine_indexers", "api_key", iid)
    assert "plain-api-key" not in token
    assert decrypt_value(token, KEY, conn=conn, aad=f"engine_indexers:api_key:{iid}".encode()) == (
        "plain-api-key"
    )


def test_a_row_does_not_show_its_secret_unless_asked(conn):
    iid = _indexer(conn)
    plain = cs.get_indexer(conn, KEY, iid)
    assert "api_key" not in plain
    assert "plain-api-key" not in repr(plain) + repr(cs.list_indexers(conn, KEY))
    assert cs.get_indexer(conn, KEY, iid, with_secret=True)["api_key"] == "plain-api-key"
    assert cs.list_indexers(conn, KEY, with_secret=True)[0]["api_key"] == "plain-api-key"


def test_a_ciphertext_moved_to_another_row_does_not_decrypt(conn):
    first, second = _indexer(conn, "key-one"), _indexer(conn, "key-two")
    conn.execute(
        "UPDATE engine_indexers SET api_key = (SELECT api_key FROM engine_indexers WHERE id = ?)"
        " WHERE id = ?",
        (first, second),
    )
    with pytest.raises(InvalidTag):
        cs.get_indexer(conn, KEY, second, with_secret=True)


def test_a_wrong_key_does_not_decrypt(conn):
    iid = _indexer(conn)
    with pytest.raises(InvalidTag):
        cs.get_indexer(conn, OTHER_KEY, iid, with_secret=True)


def test_updating_without_a_new_key_keeps_the_old_one(conn):
    iid = _indexer(conn)
    cs.update_indexer(conn, KEY, iid, name="Renamed", categories=[5030], enabled=False)
    got = cs.get_indexer(conn, KEY, iid, with_secret=True)
    assert (got["name"], got["categories"], got["enabled"]) == ("Renamed", [5030], 0)
    assert got["api_key"] == "plain-api-key"
    cs.update_indexer(conn, KEY, iid, api_key="new-key")
    assert cs.get_indexer(conn, KEY, iid, with_secret=True)["api_key"] == "new-key"


def test_updating_a_missing_indexer_raises(conn):
    with pytest.raises(KeyError):
        cs.update_indexer(conn, KEY, 99, name="x")
    with pytest.raises(KeyError):
        cs.update_indexer(conn, KEY, 99, api_key="x")


def test_a_failed_add_leaves_no_row(conn):
    with pytest.raises(sqlite3.IntegrityError):
        _indexer(conn, priority=None)
    assert cs.list_indexers(conn, KEY) == []


def test_indexer_status_defaults_then_round_trips(conn):
    iid = _indexer(conn)
    assert cs.get_indexer_status(conn, iid)["failure_count"] == 0
    cs.put_indexer_status(conn, iid, failure_count=3, disabled_until=NOW, query_count=5)
    got = cs.get_indexer_status(conn, iid)
    assert (got["failure_count"], got["disabled_until"], got["query_count"]) == (
        3,
        datetime(2026, 1, 1, 12, tzinfo=UTC),
        5,
    )
    cs.put_indexer_status(conn, iid, grab_count=1)
    assert cs.get_indexer_status(conn, iid)["failure_count"] == 0
    with pytest.raises(ValueError):
        cs.put_indexer_status(conn, iid, bogus=1)


def test_indexer_status_times_are_stored_as_utc_iso_text_and_read_back_as_times(conn):
    iid = _indexer(conn)
    local = datetime(2026, 3, 4, 15, 30, tzinfo=timezone(timedelta(hours=2)))
    cs.put_indexer_status(
        conn,
        iid,
        disabled_until=local,
        last_rss_at=datetime(2026, 3, 4, 1, 2, 3),
        count_day=date(2026, 3, 4),
    )
    raw = conn.execute(
        "SELECT disabled_until, last_rss_at, count_day FROM engine_indexer_status"
    ).fetchone()
    assert tuple(raw) == ("2026-03-04T13:30:00+00:00", "2026-03-04T01:02:03+00:00", "2026-03-04")
    got = cs.get_indexer_status(conn, iid)
    assert got["disabled_until"] == local
    assert got["disabled_until"].utcoffset() == timedelta(0)
    assert got["last_rss_at"] == datetime(2026, 3, 4, 1, 2, 3, tzinfo=UTC)
    assert got["count_day"] == date(2026, 3, 4) and not isinstance(got["count_day"], datetime)
    assert got["last_search_at"] is None


# --- download clients and mappings ---


def test_the_client_password_is_encrypted_bound_and_hidden(conn):
    cid = cs.add_client(
        conn, KEY, kind="nzbget", name="Local", url="http://dl:6789", password="pw-1"
    )
    token = _stored(conn, "engine_download_clients", "password", cid)
    assert "pw-1" not in token
    assert "password" not in cs.get_client(conn, KEY, cid)
    assert cs.get_client(conn, KEY, cid, with_secret=True)["password"] == "pw-1"
    cs.update_client(conn, KEY, cid, username="user")
    assert cs.get_client(conn, KEY, cid, with_secret=True)["password"] == "pw-1"
    other = cs.add_client(conn, KEY, kind="nzbget", name="B", url="http://b", password="pw-2")
    conn.execute("UPDATE engine_download_clients SET password = ? WHERE id = ?", (token, other))
    with pytest.raises(InvalidTag):
        cs.get_client(conn, KEY, other, with_secret=True)


def test_a_client_without_a_password_reads_back_none(conn):
    cid = cs.add_client(conn, KEY, kind="nzbget", name="Open", url="http://dl")
    assert cs.get_client(conn, KEY, cid, with_secret=True)["password"] is None


def test_an_unknown_client_kind_is_refused(conn):
    with pytest.raises(ValueError):
        cs.add_client(conn, KEY, kind="sabnzbd", name="X", url="http://x")
    cid = cs.add_client(conn, KEY, kind="nzbget", name="X", url="http://x")
    with pytest.raises(ValueError):
        cs.update_client(conn, KEY, cid, kind="sabnzbd")


def test_path_mappings_list_add_remove(conn):
    a = cs.add_client(conn, KEY, kind="nzbget", name="A", url="http://a")
    b = cs.add_client(conn, KEY, kind="nzbget", name="B", url="http://b")
    m1 = cs.add_path_mapping(conn, a, "/downloads", "/mnt/dl")
    cs.add_path_mapping(conn, b, "/d", "/mnt/d")
    assert [m["remote_prefix"] for m in cs.list_path_mappings(conn, a)] == ["/downloads"]
    assert len(cs.list_path_mappings(conn)) == 2
    cs.remove_path_mapping(conn, m1)
    assert cs.list_path_mappings(conn, a) == []
    cs.delete_client(conn, b)
    assert cs.list_path_mappings(conn) == []


@pytest.mark.parametrize(
    ("url", "inside"),
    [("http://192.168.1.20:9696", 1), ("http://127.0.0.1", 1), ("https://idx.example", 0)],
)
def test_an_indexer_is_noted_as_inside_or_not_when_its_address_is_saved(conn, url, inside):
    iid = cs.add_indexer(conn, KEY, name="Example", base_url=url, api_key="k", now=NOW)
    assert cs.get_indexer(conn, KEY, iid)["inside_address"] == inside


def _lookups(monkeypatch, *answers):
    """Give each lookup in turn the next of *answers*, the last one from then on; None fails."""
    left = list(answers)

    def resolve(host, port, *args, **kwargs):
        ip = left.pop(0) if len(left) > 1 else left[0]
        if ip is None:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


def _inside(conn, iid):
    return cs.get_indexer(conn, KEY, iid)["inside_address"]


def test_an_indexer_saved_while_its_name_is_not_found_is_not_known_yet(conn, monkeypatch):
    _lookups(monkeypatch, None, "93.184.216.34")
    iid = _indexer(conn)
    assert _inside(conn, iid) is None


@pytest.mark.parametrize("answer", ["192.168.1.20", None])
def test_saving_the_same_address_keeps_what_is_known_of_it(conn, monkeypatch, answer):
    iid = _indexer(conn)
    _lookups(monkeypatch, answer)
    cs.update_indexer(conn, KEY, iid, base_url="https://idx.example", priority=3)
    assert _inside(conn, iid) == 0


def test_saving_the_same_address_settles_what_is_not_known_yet(conn, monkeypatch):
    _lookups(monkeypatch, None)
    iid = _indexer(conn)
    _lookups(monkeypatch, "192.168.1.20")
    cs.update_indexer(conn, KEY, iid, base_url="https://idx.example")
    assert _inside(conn, iid) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://box.example",
        "http://idx.example",
        "https://idx.example:8443",
        "https://idx.example/nzb",
    ],
)
@pytest.mark.parametrize(("answer", "inside"), [("192.168.1.20", 1), (None, None)])
def test_an_edited_address_is_settled_afresh(conn, monkeypatch, url, answer, inside):
    iid = _indexer(conn)
    _lookups(monkeypatch, answer)
    cs.update_indexer(conn, KEY, iid, base_url=url)
    assert _inside(conn, iid) == inside


def test_a_change_that_leaves_the_address_out_looks_nothing_up(conn, monkeypatch):
    iid = _indexer(conn)
    _lookups(monkeypatch, "192.168.1.20")
    cs.update_indexer(conn, KEY, iid, name="Renamed")
    assert _inside(conn, iid) == 0


def test_a_bare_name_with_a_public_answer_is_not_settled(conn, monkeypatch):
    # A stopped container's name can be answered by a wildcard of the DNS search domain.
    _lookups(monkeypatch, "93.184.216.34")
    iid = cs.add_indexer(conn, KEY, name="Box", base_url="http://box", api_key="k", now=NOW)
    assert _inside(conn, iid) is None


def test_what_a_request_found_is_noted_only_for_the_address_it_asked(conn, monkeypatch):
    _lookups(monkeypatch, None)
    iid = _indexer(conn)
    cs.note_inside_address(conn, iid, "http://old.example", True)
    assert _inside(conn, iid) is None
    cs.note_inside_address(conn, iid, "https://idx.example", False)
    assert _inside(conn, iid) == 0
    cs.note_inside_address(conn, iid, "https://idx.example", True)
    assert _inside(conn, iid) == 0
