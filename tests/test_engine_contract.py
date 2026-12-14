"""Contract of the engine protocol (PROTOCOL.md), against the real process
with the offline fake providers."""
import os

FAKE_SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHola\n"


def collect_search(engine, search_id, timeout=20):
    """All notifications of one search until search.done."""
    done = engine.wait_for("search.done", lambda p: p["searchId"] == search_id, timeout)
    events = [m for m in engine.seen if m["params"].get("searchId") == search_id]
    results = [r for m in events if m["method"] == "search.result" for r in m["params"]["results"]]
    final = {}
    for m in events:
        if m["method"] == "search.providerStatus":
            final[m["params"]["provider"]] = m["params"]
    return done, results, final, events


# -- lifecycle --------------------------------------------------------------

def test_initialize_reports_version_and_capabilities(engine):
    r = engine.result("initialize", {"protocolVersion": 1, "client": "tests"})
    assert r["protocolVersion"] == 1
    assert r["engineVersion"]
    assert set(r["capabilities"]) >= {"sync", "audioSync"}
    assert r["providers"]


def test_unsupported_protocol_version_is_refused(engine):
    r = engine.call("initialize", {"protocolVersion": 999})
    assert r["error"]["code"] == -32003
    assert r["error"]["data"]["supported"] == [1]


def test_methods_need_initialize(engine):
    assert engine.call("search.start", {"path": "/x.mkv"})["error"]["code"] == -32002


def test_ping_works_any_time(engine):
    assert engine.result("ping") == {}


def test_shutdown_ends_the_process(ready):
    assert ready.result("shutdown") == {}
    assert ready.proc.wait(10) == 0


def test_closing_stdin_ends_the_process(ready):
    ready.proc.stdin.close()
    assert ready.proc.wait(10) == 0


# -- JSON-RPC errors --------------------------------------------------------

def test_parse_error(engine):
    # The error has "id": null, so it is filed as the response to id None.
    engine.send_raw("{not json")
    assert engine.wait_response(None)["error"]["code"] == -32700


def test_unknown_method(ready):
    assert ready.call("no.such.method")["error"]["code"] == -32601


def test_invalid_params(ready):
    assert ready.call("search.start", {})["error"]["code"] == -32602


# -- providers --------------------------------------------------------------

def test_providers_list(ready):
    providers = ready.result("providers.list")["providers"]
    names = {p["name"] for p in providers}
    assert {"fake_fast", "fake_slow", "fake_broken"} <= names
    assert set(providers[0]) >= {"name", "label", "description", "fields", "needsConfig", "languages", "default"}


# -- search -----------------------------------------------------------------

def test_search_streams_results_per_provider(ready):
    sid = ready.result("search.start", {"path": "/videos/Show.S01E01.mkv"})["searchId"]
    done, results, final, events = collect_search(ready, sid)

    # Results arrive as each provider answers: the fast one before the slow one.
    order = [m["params"]["results"][0]["provider"] for m in events if m["method"] == "search.result"]
    assert order.index("fake_fast") < order.index("fake_slow")

    assert final["fake_fast"]["state"] == "done" and final["fake_fast"]["count"] == 2
    assert final["fake_slow"]["state"] == "done"
    assert final["fake_broken"]["state"] == "failed" and "fake outage" in final["fake_broken"]["error"]
    # fake_dup only repeats a fake_fast result: deduplicated.
    assert final["fake_dup"]["count"] == 0

    assert done == {"searchId": sid, "total": 3, "cancelled": False}
    assert len(results) == 3 and len({r["id"] for r in results}) == 3
    first = results[0]
    assert set(first) >= {"id", "provider", "score", "name", "language", "matchedBy", "hearingImpaired", "format"}
    assert first["score"] == 100 and first["matchedBy"] == "hash"


def test_every_provider_reports_searching_first(ready):
    sid = ready.result("search.start", {"path": "/v.mkv"})["searchId"]
    collect_search(ready, sid)
    states = [m["params"]["state"] for m in ready.seen
              if m["method"] == "search.providerStatus" and m["params"]["provider"] == "fake_slow"]
    assert states == ["searching", "done"]


def test_slow_provider_times_out(ready):
    sid = ready.result("search.start", {"path": "/v.mkv", "providers": ["fake_fast", "fake_hang"],
                                        "timeoutMs": 500})["searchId"]
    done, results, final, _ = collect_search(ready, sid, timeout=5)
    assert final["fake_hang"]["state"] == "timeout"
    assert done["total"] == 2


def test_cancel_stops_a_search(ready):
    sid = ready.result("search.start", {"path": "/v.mkv", "providers": ["fake_slow"]})["searchId"]
    assert ready.result("cancel", {"id": sid}) == {}
    done, results, final, _ = collect_search(ready, sid, timeout=5)
    assert done["cancelled"] is True
    assert final["fake_slow"]["state"] == "cancelled"
    assert results == []


def test_cancel_unknown_id(ready):
    assert ready.call("cancel", {"id": "s999"})["error"]["code"] == -32004


# -- download ---------------------------------------------------------------

def test_download_writes_next_to_the_requested_name(ready, tmp_path):
    sid = ready.result("search.start", {"path": "/v.mkv", "providers": ["fake_fast"]})["searchId"]
    _, results, _, _ = collect_search(ready, sid)
    r = ready.result("download", {"resultId": results[0]["id"], "directory": str(tmp_path),
                                  "videoPath": "/videos/Show S01E01.mkv"})
    assert r["path"] == os.path.join(str(tmp_path), "Show S01E01.spa.srt")
    assert r["format"] == "srt" and r["language"] == "spa"
    with open(r["path"], "rb") as f:
        assert f.read() == FAKE_SRT


def test_download_unknown_result(ready, tmp_path):
    r = ready.call("download", {"resultId": "s42:1", "directory": str(tmp_path)})
    assert r["error"]["code"] == -32004


# -- sync -------------------------------------------------------------------

def test_sync_checks_its_inputs(ready, tmp_path):
    r = ready.call("sync.start", {"videoPath": str(tmp_path / "none.mkv"), "subtitlePath": str(tmp_path / "x.srt")})
    assert r["error"]["code"] == -32004


# -- data folder ------------------------------------------------------------

def test_data_dir_follows_the_environment(tmp_path, monkeypatch):
    from conftest import EngineProcess, engine_command
    monkeypatch.setenv("SUBHUNTER_DATA_DIR", str(tmp_path / "engine-data"))
    e = EngineProcess(engine_command())
    try:
        e.result("initialize", {"protocolVersion": 1})
        assert (tmp_path / "engine-data" / "logs" / "subhunter.log").exists()
    finally:
        e.close()
