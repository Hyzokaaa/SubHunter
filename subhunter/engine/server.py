"""The engine's methods (see PROTOCOL.md)."""
import os
import shutil
import threading
from importlib import metadata

from ..core.logger import log
from . import PROTOCOL_VERSION
from .backends import FakeBackend, SubliminalBackend
from .protocol import (FAILED, INVALID_PARAMS, NOT_FOUND, NOT_INITIALIZED, UNSUPPORTED_VERSION, Peer, Reply,
                       RpcError)
from .search import SearchSession

DEFAULT_TIMEOUT_MS = 8000
KEEP_SEARCHES = 4  # older ones are closed (provider sessions released)

FAKE_PROVIDERS = ["fake_fast", "fake_slow", "fake_broken", "fake_dup"]


def _engine_version():
    try:
        return metadata.version("subhunter")
    except metadata.PackageNotFoundError:
        return "dev"


def _require(params, key, kind=str):
    value = params.get(key)
    if not isinstance(value, kind) or (kind is str and not value):
        raise RpcError(INVALID_PARAMS, f"'{key}' is required")
    return value


class Engine:
    def __init__(self, reader, writer, fake=False):
        self.peer = Peer(reader, writer)
        self._fake = fake
        self._initialized = False
        self._stopping = False
        self._languages = ["spa"]
        self._providers = []
        self._provider_configs = {}
        self._timeout_ms = DEFAULT_TIMEOUT_MS
        self._lock = threading.Lock()
        self._searches = {}  # id -> SearchSession, oldest first
        self._next_id = 0

        on = self.peer.on
        on("initialize", self.initialize)
        on("ping", lambda p: {})
        on("providers.list", self._initialized_only(self.providers_list))
        on("search.start", self._initialized_only(self.search_start))
        on("download", self._initialized_only(self.download), blocking=True)
        on("sync.start", self._initialized_only(self.sync_start))
        on("cancel", self._initialized_only(self.cancel))
        on("shutdown", self.shutdown)

    def run(self):
        self.peer.serve(should_stop=lambda: self._stopping)
        with self._lock:
            sessions = list(self._searches.values())
            self._searches.clear()
        for s in sessions:
            s.close()

    def _initialized_only(self, handler):
        def wrapped(params):
            if not self._initialized:
                raise RpcError(NOT_INITIALIZED, "call initialize first")
            return handler(params)
        return wrapped

    def _new_id(self, prefix):
        with self._lock:
            self._next_id += 1
            return f"{prefix}{self._next_id}"

    def _backend(self, providers):
        if self._fake:
            return FakeBackend()
        return SubliminalBackend(providers, self._provider_configs)

    # -- methods -------------------------------------------------------------

    def initialize(self, params):
        version = params.get("protocolVersion")
        if version != PROTOCOL_VERSION:
            raise RpcError(UNSUPPORTED_VERSION, f"protocol {version} not supported",
                           {"supported": [PROTOCOL_VERSION]})
        languages = params.get("languages") or ["spa"]
        if not isinstance(languages, list) or not all(isinstance(l, str) and l for l in languages):
            raise RpcError(INVALID_PARAMS, "'languages' must be a list of ISO 639-2 codes")
        configs = params.get("providerConfigs") or {}
        if not isinstance(configs, dict):
            raise RpcError(INVALID_PARAMS, "'providerConfigs' must be an object")
        timeout = params.get("timeoutMs", DEFAULT_TIMEOUT_MS)
        if not isinstance(timeout, int) or timeout <= 0:
            raise RpcError(INVALID_PARAMS, "'timeoutMs' must be a positive integer")

        self._languages = languages
        self._timeout_ms = timeout
        self._provider_configs = self._default_configs()
        for name, cfg in configs.items():
            if isinstance(cfg, dict):
                self._provider_configs.setdefault(name, {}).update({k: v for k, v in cfg.items() if v})
        requested = params.get("providers")
        self._providers = list(requested) if isinstance(requested, list) and requested else self._default_providers()
        self._initialized = True
        if not self._fake:
            self._warm_up()
        log.info(f"engine: initialized (client {params.get('client', '?')}), providers: {', '.join(self._providers)}")
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "engineVersion": _engine_version(),
            "providers": self._providers,
            "capabilities": {"sync": self._can_sync(), "audioSync": self._can_audio_sync()},
        }

    def providers_list(self, params):
        if self._fake:
            return {"providers": [{"name": n, "label": n, "description": "", "fields": [], "needsConfig": False,
                                   "languages": [], "default": True} for n in FAKE_PROVIDERS + ["fake_hang"]]}
        from ..core.providers import provider_catalog
        return {"providers": [{
            "name": p["name"], "label": p["label"], "description": p["description"], "fields": p["fields"],
            "needsConfig": p["needs_config"], "languages": sorted(p["languages"]), "default": p["default"],
        } for p in provider_catalog()]}

    def search_start(self, params):
        path = _require(params, "path")
        languages = params.get("languages") or self._languages
        providers = params.get("providers") or self._providers
        timeout = params.get("timeoutMs", self._timeout_ms)
        if not isinstance(providers, list) or not providers:
            raise RpcError(INVALID_PARAMS, "'providers' must be a non-empty list")
        if not self._fake and not os.path.isfile(path):
            raise RpcError(NOT_FOUND, f"no such file: {path}")

        session = SearchSession(self._new_id("s"), path, languages, providers, self._backend(providers),
                                self.peer.notify, timeout / 1000)
        old = []
        with self._lock:
            self._searches[session.id] = session
            while len(self._searches) > KEEP_SEARCHES:
                old.append(self._searches.pop(next(iter(self._searches))))
        for s in old:
            s.close()
        return Reply({"searchId": session.id}, session.start)

    def download(self, params):
        result_id = _require(params, "resultId")
        directory = _require(params, "directory")
        video_path = params.get("videoPath") or ""
        search_id = result_id.split(":", 1)[0]
        with self._lock:
            session = self._searches.get(search_id)
        sub = session.subtitle(result_id) if session else None
        if sub is None:
            raise RpcError(NOT_FOUND, f"unknown or expired result {result_id}")
        try:
            content, fmt = session._backend.download(sub)
        except Exception as e:
            raise RpcError(FAILED, f"download failed: {e}")

        from ..core.matching import subtitle_extension
        base = os.path.splitext(os.path.basename(video_path))[0] if video_path else result_id.replace(":", "-")
        language = session._backend.describe(sub, session._video)["language"]
        os.makedirs(directory, exist_ok=True)
        out = os.path.join(directory, f"{base}.{language}{subtitle_extension(fmt)}")
        tmp = out + ".part"
        with open(tmp, "wb") as f:
            f.write(content)
        os.replace(tmp, out)
        log.info(f"engine: downloaded {result_id} -> {out}")
        return {"path": out, "format": fmt, "language": language}

    def sync_start(self, params):
        video = _require(params, "videoPath")
        subtitle = _require(params, "subtitlePath")
        output = params.get("outputPath") or subtitle
        use_audio = bool(params.get("useAudio", True))
        for p in (video, subtitle):
            if not os.path.isfile(p):
                raise RpcError(NOT_FOUND, f"no such file: {p}")
        if not self._can_sync():
            raise RpcError(FAILED, "sync needs ffmpeg and ffprobe, which were not found")
        sync_id = self._new_id("y")

        def work():
            self.peer.notify("sync.progress", {"syncId": sync_id, "stage": "running"})
            result = {"syncId": sync_id, "result": "failed"}
            try:
                from ..core.sync import IN_SYNC, SYNCED, resync
                with open(subtitle, "rb") as f:
                    content = f.read()
                fmt = os.path.splitext(subtitle)[1].lstrip(".").lower() or "srt"
                status, new_content = resync(video, content, fmt, use_audio and self._can_audio_sync())
                if status == SYNCED:
                    tmp = output + ".part"
                    with open(tmp, "wb") as f:
                        f.write(new_content)
                    os.replace(tmp, output)
                    result = {"syncId": sync_id, "result": "synced", "path": output}
                elif status == IN_SYNC:
                    result = {"syncId": sync_id, "result": "inSync", "path": subtitle}
            except Exception as e:
                log.error(f"engine: sync {sync_id} failed: {e}")
                result["error"] = str(e)
            self.peer.notify("sync.done", result)

        return Reply({"syncId": sync_id},
                     threading.Thread(target=work, name=f"sync-{sync_id}", daemon=True).start)

    def cancel(self, params):
        target = _require(params, "id")
        with self._lock:
            session = self._searches.get(target)
        if session is None:
            raise RpcError(NOT_FOUND, f"nothing to cancel with id {target}")
        session.cancel()
        return {}

    def shutdown(self, params):
        self._stopping = True
        return {}

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _warm_up():
        """Load the anime title databases in the background now, so the first
        search does not wait for their download (once a week)."""
        def work():
            try:
                from ..core.anime import AnimeMapper
                AnimeMapper.get()._load()
            except Exception as e:
                log.warning(f"engine: anime databases not ready: {e}")
        threading.Thread(target=work, name="warm-up", daemon=True).start()

    def _default_providers(self):
        if self._fake:
            return list(FAKE_PROVIDERS)
        from ..core.constants import DEFAULT_PROVIDERS
        return sorted(DEFAULT_PROVIDERS)

    def _default_configs(self):
        if self._fake:
            return {}
        from ..core.providers import DEFAULT_OPTIONS
        return {name: dict(opts) for name, opts in DEFAULT_OPTIONS.items()}

    @staticmethod
    def _can_sync():
        from ..core.sync import _tool
        return bool(_tool("ffmpeg") and _tool("ffprobe"))

    @classmethod
    def _can_audio_sync(cls):
        from ..core.sync import _tool
        return cls._can_sync() and bool(_tool("alass-cli"))
