"""AnimeTosho.net: releases of the episode first, and what was found in time."""
import threading
import time

from subhunter.core import anime

Language = anime.Language  # the engine's own language class


class FakeVideo:
    series_anidb_id = 100
    series_anidb_episode_no = 1
    season = 1
    episode = 1
    anidb_special = None

    def __repr__(self):
        return "<FakeVideo S01E01>"


def _detail(torrent_id, filename, lang="spa"):
    return {"anidb_aid": 100, "files": [{"filename": filename, "attachments": [
        {"type": "subtitle", "url": f"https://example.invalid/{torrent_id}.ass",
         "info": {"lang": lang, "name": "Spanish (Latin America)"}}]}]}


def _provider(monkeypatch, entries, slow_ids, delay):
    p = anime.AnimeToshoNetProvider()
    asked = []
    lock = threading.Lock()
    monkeypatch.setattr(p, "_entries", lambda aid: entries)

    def detail(torrent_id):
        with lock:
            asked.append(torrent_id)
        if torrent_id in slow_ids:
            time.sleep(delay)
        name = next(e["title"] for e in entries if e["id"] == torrent_id)
        files = "Show - 01 [1080p].mkv" if "Batch" not in name else "Show - 01 [BD].mkv"
        return _detail(torrent_id, files)

    monkeypatch.setattr(p, "_detail", detail)
    return p, asked


ENTRIES = [
    {"id": 1, "title": "[Group] Show (Batch) [BD 1080p]", "num_files": 12},
    {"id": 2, "title": "[Group] Show - 02 [1080p].mkv", "num_files": 1, "anidb_eid": 10},  # another episode
    {"id": 3, "title": "[Sub] Show - 01 [1080p].mkv", "num_files": 1, "anidb_eid": 9},
]


def test_releases_of_the_episode_are_looked_into_first(monkeypatch):
    monkeypatch.setattr(anime, "DETAIL_WORKERS", 1)  # one at a time: the order shows
    p, asked = _provider(monkeypatch, ENTRIES, set(), 0)
    subs = p.list_subtitles(FakeVideo(), {Language("spa", "MX")})
    assert asked == [3, 1]  # the episode's own release, then the batch; not episode 2
    assert len(subs) == 2


def test_out_of_time_returns_what_was_found(monkeypatch):
    p, asked = _provider(monkeypatch, ENTRIES, {1}, 2.0)
    video = FakeVideo()
    video.search_deadline = time.monotonic() + 0.5
    started = time.monotonic()
    subs = p.list_subtitles(video, {Language("spa", "MX")})
    assert time.monotonic() - started < 1.5          # did not wait for the batches
    assert [s.download_url for s in subs] == ["https://example.invalid/3.ass"]
    time.sleep(2.2)
    assert set(asked) == {1, 3}                      # the batch still finished (cache)


def test_without_a_deadline_it_waits_for_all(monkeypatch):
    p, _ = _provider(monkeypatch, ENTRIES, {1}, 0.3)
    subs = p.list_subtitles(FakeVideo(), {Language("spa", "MX")})
    assert len(subs) == 2
