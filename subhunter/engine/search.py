"""One search: every provider queried in parallel, results streamed as each
provider answers, a time limit per provider, cancellable."""
import threading
import time

from ..core.logger import log


class SearchSession:
    def __init__(self, search_id, path, lang_codes, providers, backend, notify, timeout_s):
        self.id = search_id
        self._path = path
        self._lang_codes = lang_codes
        self._providers = list(dict.fromkeys(providers))
        self._backend = backend
        self._notify = notify
        self._timeout_s = timeout_s
        self._cancelled = threading.Event()
        self._finished = threading.Event()
        self._lock = threading.Lock()
        self._results = {}      # result id -> subtitle object
        self._seen = set()      # provider-independent subtitle ids (dedup)
        self._open = set()      # providers whose answer still counts
        self._video = None
        self._next_result = 0

    def start(self):
        threading.Thread(target=self._run, name=f"search-{self.id}", daemon=True).start()

    def cancel(self):
        self._cancelled.set()

    def wait(self, timeout=None):
        return self._finished.wait(timeout)

    def subtitle(self, result_id):
        with self._lock:
            return self._results.get(result_id)

    def close(self):
        self.cancel()
        self._backend.close()

    # -- worker side ---------------------------------------------------------

    def _status(self, provider, state, **extra):
        self._notify("search.providerStatus", {"searchId": self.id, "provider": provider, "state": state, **extra})

    def _run(self):
        total = 0
        error = None
        try:
            for p in self._providers:
                self._status(p, "searching")
            languages = self._backend.languages(self._lang_codes)
            self._video = self._backend.scan(self._path)
            if self._cancelled.is_set():
                raise _Cancelled()
            # Providers that look into many things (AnimeTosho) return what
            # they have by then instead of nothing; the margin leaves time to
            # rank and send it.
            try:
                self._video.search_deadline = time.monotonic() + self._timeout_s * 0.85
            except AttributeError:
                pass  # a fake backend's plain video

            with self._lock:
                self._open = set(self._providers)
            threads = {}
            for p in self._providers:
                t = threading.Thread(target=self._query, args=(p, languages), name=f"search-{self.id}-{p}",
                                     daemon=True)
                threads[p] = t
                t.start()

            deadline = time.monotonic() + self._timeout_s
            for p, t in threads.items():
                while t.is_alive() and not self._cancelled.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    t.join(min(remaining, 0.1))
                if t.is_alive():
                    # The thread cannot be killed; its late answer is ignored.
                    with self._lock:
                        still_open = p in self._open
                        self._open.discard(p)
                    if still_open:
                        self._status(p, "cancelled" if self._cancelled.is_set() else "timeout")
            with self._lock:
                total = len(self._results)
        except _Cancelled:
            for p in self._providers:
                self._status(p, "cancelled")
        except Exception as e:
            log.error(f"engine: search {self.id} failed: {e}")
            error = str(e) or type(e).__name__
            for p in self._providers:
                self._status(p, "failed", error=error)
        done = {"searchId": self.id, "total": total, "cancelled": self._cancelled.is_set()}
        if error:
            done["error"] = error
        self._notify("search.done", done)
        self._finished.set()

    def _query(self, provider, languages):
        try:
            candidates = self._backend.list(provider, self._video, languages)
            ranked = self._backend.rank(self._video, candidates, languages)
        except Exception as e:
            with self._lock:
                counts = provider in self._open
                self._open.discard(provider)
            if counts:
                self._status(provider, "failed", error=str(e)[:300] or type(e).__name__)
            return

        results = []
        with self._lock:
            if provider not in self._open:
                return  # timed out or cancelled meanwhile
            self._open.discard(provider)
            for sub, score, provider_name in ranked:
                key = str(getattr(sub, "id", id(sub)))
                if key in self._seen:
                    continue
                self._seen.add(key)
                self._next_result += 1
                result_id = f"{self.id}:{self._next_result}"
                self._results[result_id] = sub
                results.append({"id": result_id, "provider": provider_name, "score": score,
                                **self._backend.describe(sub, self._video)})
        if results:
            self._notify("search.result", {"searchId": self.id, "results": results})
        self._status(provider, "done", count=len(results))


class _Cancelled(Exception):
    pass
