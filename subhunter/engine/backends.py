"""What the engine needs from the subtitle world, behind one small interface,
so the protocol logic can be tested without network (FakeBackend)."""
import threading
import time


class SubtitleBackend:
    """Interface. One instance per search (it may hold provider logins)."""

    def languages(self, codes):
        """alpha3 codes -> whatever list()/rank() expect."""
        raise NotImplementedError

    def scan(self, path):
        """Identify the video. Returns an opaque video object."""
        raise NotImplementedError

    def list(self, provider, video, languages):
        """Raw candidates from one provider (may block). Raises on failure."""
        raise NotImplementedError

    def rank(self, video, candidates, languages):
        """[(subtitle, percent, provider)] best first."""
        raise NotImplementedError

    def describe(self, subtitle, video):
        """Display fields of a result: name, language, matchedBy, hearingImpaired, format."""
        raise NotImplementedError

    def download(self, subtitle):
        """Returns (content: bytes, format: str). Raises on failure."""
        raise NotImplementedError

    def close(self):
        pass


def _friendly(provider, error):
    """One readable line for the user: what failed and, when known, why."""
    name = type(error).__name__
    text = str(error).strip()
    if name == "DownloadLimitExceeded":
        return f"{provider}: daily download limit reached" + (f" ({text})" if text else "")
    if name in ("AuthenticationError", "ConfigurationError"):
        return f"{provider}: account needed or rejected ({text or name})"
    if name in ("TooManyRequests", "ServiceUnavailable"):
        return f"{provider}: busy, try again later"
    return f"{provider}: {text or name}"


class SubliminalBackend(SubtitleBackend):
    """The real thing: Bazarr's subliminal_patch provider pool."""

    def __init__(self, providers, provider_configs):
        from subliminal_patch.core import SZAsyncProviderPool

        from ..core.providers import register_custom_providers

        register_custom_providers()
        self._providers = list(providers)
        self._errors = {}
        self._lock = threading.Lock()

        def throttled(provider, error, ids=None, language=None):
            with self._lock:
                self._errors[provider] = f"{type(error).__name__}: {str(error)[:200]}"

        self._pool = SZAsyncProviderPool(providers=self._providers, provider_configs=provider_configs,
                                         throttle_callback=throttled)

    def languages(self, codes):
        from ..core.matching import expand_languages
        return expand_languages(codes)

    def scan(self, path):
        from ..core.matching import scan
        return scan(path, self._providers)

    def list(self, provider, video, languages):
        _, subs = self._pool.list_subtitles_provider(provider, video, languages)
        if subs is None:
            with self._lock:
                raise RuntimeError(self._errors.get(provider, "provider failed"))
        return subs

    def rank(self, video, candidates, languages):
        from ..core.matching import rank
        return rank(video, candidates, languages)

    def describe(self, subtitle, video):
        from ..core.matching import match_kind
        name = (getattr(subtitle, "release_info", None) or getattr(subtitle, "filename", None)
                or getattr(subtitle, "page_link", None) or str(subtitle.id))
        return {
            "name": str(name).strip().splitlines()[0] if name else str(subtitle.id),
            "language": str(subtitle.language.alpha3) + (f"-{subtitle.language.country.alpha2}"
                                                        if getattr(subtitle.language, "country", None) else ""),
            "matchedBy": match_kind(subtitle, video),
            "hearingImpaired": bool(getattr(subtitle, "hearing_impaired", False)),
            "format": (getattr(subtitle, "format", None) or "srt").lower(),
        }

    def download(self, subtitle):
        provider = subtitle.provider_name
        # Straight to the provider (the pool would swallow the exception):
        # the user gets the real reason, e.g. a daily download limit.
        try:
            self._pool[provider].download_subtitle(subtitle)
        except Exception as e:
            raise RuntimeError(_friendly(provider, e)) from e
        if not subtitle.content:
            raise RuntimeError(f"{provider} returned an empty subtitle")
        return subtitle.content, (getattr(subtitle, "format", None) or "srt").lower()

    def close(self):
        self._pool.terminate()


# --- Test double -------------------------------------------------------------

FAKE_SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHola\n"


class _FakeSub:
    def __init__(self, provider, n, score, language="spa"):
        self.provider_name = provider
        self.id = f"{provider}-{n}"
        self.score = score
        self.language = language


class FakeBackend(SubtitleBackend):
    """Deterministic providers for the contract tests (no network):
    fake_fast   two results at once
    fake_slow   one result after 1.5 s
    fake_broken raises
    fake_hang   never answers within any sane timeout (30 s)
    fake_dup    returns the same result as fake_fast (dedup check)
    """

    def languages(self, codes):
        return set(codes)

    def scan(self, path):
        return {"path": path}

    def list(self, provider, video, languages):
        if provider == "fake_fast":
            return [_FakeSub(provider, 1, 100), _FakeSub(provider, 2, 71)]
        if provider == "fake_slow":
            time.sleep(1.5)
            return [_FakeSub(provider, 1, 84)]
        if provider == "fake_broken":
            raise RuntimeError("ConnectionError: fake outage")
        if provider == "fake_hang":
            time.sleep(30)
            return []
        if provider == "fake_dup":
            sub = _FakeSub("fake_fast", 1, 100)
            sub.provider_name = "fake_dup"
            sub.id = "fake_fast-1"
            return [sub]
        raise RuntimeError(f"unknown fake provider {provider}")

    def rank(self, video, candidates, languages):
        ranked = [(s, s.score, s.provider_name) for s in candidates if s.language in languages]
        return sorted(ranked, key=lambda x: x[1], reverse=True)

    def describe(self, subtitle, video):
        return {"name": f"Fake.Release.{subtitle.id}", "language": subtitle.language,
                "matchedBy": "hash" if subtitle.score == 100 else "release",
                "hearingImpaired": False, "format": "srt"}

    def download(self, subtitle):
        return FAKE_SRT, "srt"
