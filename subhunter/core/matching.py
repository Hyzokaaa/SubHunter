"""Video identification and subtitle ranking, shared by the GUI downloader and
the engine (subhunter.engine)."""
import os

import subliminal_patch  # noqa: F401  (registers Bazarr's providers)
from subliminal.video import Episode
from subliminal_patch.core import scan_video
from subliminal_patch.score import MAX_SCORES, compute_score
from subzero.language import Language

from .anime import refine_anime
from .logger import log
from .metadata import fix_country_title, normalize_episode_name, refine_ids

# Regional variants some providers report separately (e.g. Latin American Spanish)
LANGUAGE_VARIANTS = {
    "spa": [("spa", "MX"), ("spa", "ES")],
    "por": [("por", "BR")],
}

SUBTITLE_EXTENSIONS = {"ass": ".ass", "ssa": ".ssa", "vtt": ".vtt"}


def expand_languages(lang_codes):
    """alpha3 codes -> set of Language, including regional variants."""
    languages = set()
    for code in lang_codes:
        languages.add(Language(code))
        for alpha3, country in LANGUAGE_VARIANTS.get(code, []):
            languages.add(Language(alpha3, country))
    return languages


def scan(path, providers):
    """Identify the video: name parsing, hash, external ids, anime ids."""
    guess_name = normalize_episode_name(os.path.basename(path))
    if guess_name:
        # Parse the rewritten name alone (with the folder, guessit would
        # take the series from the folder name), but hash the real file
        video = scan_video(guess_name, hints={},
                           providers=providers, dont_use_actual_file=True,
                           hash_from=path)
    else:
        video = scan_video(path, hints={}, providers=providers)
    fix_country_title(video)
    refine_ids(video)
    refine_anime(video)
    return video


def _matches(sub, video):
    try:
        return set(sub.get_matches(video))
    except Exception as e:
        log.debug(f"Matching failed for {sub!r}: {e}")
        return None


def rank(video, candidates, languages):
    """Score candidates, dropping ones for a different episode or language.
    Returns [(subtitle, percent, provider_name)], best first."""
    kind = "episode" if isinstance(video, Episode) else "movie"
    max_score = MAX_SCORES[kind]
    scored = []
    for sub in candidates:
        if sub.language not in languages:
            continue
        matches = _matches(sub, video)
        if matches is None:
            continue

        hash_ok = "hash" in matches and sub.hash_verifiable
        if kind == "episode" and not hash_ok \
                and not {"series", "season", "episode"} <= matches:
            log.debug(f"Skipping {sub!r}: other episode ({sorted(matches)})")
            continue

        score, _ = compute_score(matches, sub, video)
        pct = 100 if hash_ok else min(100, round(score / max_score * 100))
        scored.append((sub, pct, sub.provider_name))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def match_kind(sub, video):
    """What a result matched on, for display: "hash", "release" or "title"."""
    matches = _matches(sub, video) or set()
    if "hash" in matches and sub.hash_verifiable:
        return "hash"
    if "release_group" in matches:
        return "release"
    return "title"


def subtitle_extension(fmt):
    return SUBTITLE_EXTENSIONS.get((fmt or "srt").lower(), ".srt")
