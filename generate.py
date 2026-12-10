#!/usr/bin/env python3
"""
Genera un addon estático de Stremio/Nuvio con el Top 10 de FlixPatrol España
para Netflix, Prime Video, Disney+, Apple TV+, HBO Max y SkyShowtime.

Salida en dist/:
  manifest.json
  catalog/{type}/{catalog_id}.json
  meta/{type}/{id}.json
  posters/{catalog_id}/{rank}.jpg
  status.json
  logo.png
  background.jpg
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import shutil
import sys
import time
import traceback
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"

FLIXPATROL_BASE = "https://flixpatrol.com/top10"
FLARESOLVERR_URL = os.environ.get("FLARESOLVERR_URL", "http://127.0.0.1:8191/v1")
TMDB_API_KEY = os.environ.get("TMDB_API_KEY", "").strip()
SITE_URL = os.environ.get("SITE_URL", "").strip().rstrip("/")

NOW = datetime.now(timezone.utc).replace(microsecond=0)
NOW_ISO = NOW.isoformat().replace("+00:00", "Z")
BUILD_ID = NOW.strftime("%Y%m%d%H%M")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMG = "https://image.tmdb.org/t/p/w600_and_h900_bestv2"
TMDB_BACKDROP = "https://image.tmdb.org/t/p/w1280"

FILMAFFINITY_SEARCH = "https://www.filmaffinity.com/es/search.php"
FILMAFFINITY_CACHE_FILE = ROOT / "data" / "filmaffinity.json"
FILMAFFINITY_TTL = 14 * 24 * 3600
FILMAFFINITY_MISS_TTL = 3 * 24 * 3600
FILMAFFINITY_MAX_FETCHES = 12
FILMAFFINITY_DELAY = 2.5

PLATFORMS: list[dict[str, str]] = [
    {"key": "netflix", "name": "Netflix", "slug": "netflix", "accent": "#E50914"},
    {"key": "prime-video", "name": "Prime Video", "slug": "amazon-prime", "accent": "#00A8E1"},
    {"key": "disney-plus", "name": "Disney+", "slug": "disney", "accent": "#113CCF"},
    {"key": "apple-tv-plus", "name": "Apple TV+", "slug": "apple-tv", "accent": "#A2AAAD"},
    {"key": "hbo-max", "name": "HBO Max", "slug": "hbo-max", "accent": "#002BE7"},
    {"key": "skyshowtime", "name": "SkyShowtime", "slug": "skyshowtime", "accent": "#FF6B00"},
]

KINDS = [
    {"key": "movie", "label": "Películas"},
    {"key": "series", "label": "Series"},
]

CHALLENGE_MARKERS = (
    "just a moment",
    "security verification",
    "enable javascript and cookies",
    "checking your browser",
    "cf-chl",
    "attention required",
)

RANK_FONT_CANDIDATES = (
    str(ROOT / "assets" / "Oswald-Variable.ttf"),
    "/usr/share/fonts/truetype/oswald/Oswald-Regular.ttf",
    str(ROOT / "assets" / "DejaVuSans.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

FONT_CANDIDATES = (
    str(ROOT / "assets" / "DejaVuSans-Bold.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)

HTTP = requests.Session()
HTTP.headers.update({"User-Agent": USER_AGENT})
FONT_CACHE: dict[int, ImageFont.FreeTypeFont] = {}
RANK_FONT_CACHE: dict[int, ImageFont.FreeTypeFont] = {}

FA_CACHE: dict[str, Any] | None = None
FA_DIRTY = False
FA_FETCHES = 0
FA_BLOCKED = False
FA_RATED = 0
FA_TOTAL = 0


def log(message: str) -> None:
    print(message, flush=True)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def safe_filename(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    return value[:100] or "item"


def looks_blocked(text: str) -> bool:
    if not text or len(text) < 4096:
        return True
    lowered = text.lower()
    return any(marker in lowered for marker in CHALLENGE_MARKERS)


def get_font(size: int) -> ImageFont.FreeTypeFont:
    if size in FONT_CACHE:
        return FONT_CACHE[size]
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            font = ImageFont.truetype(candidate, size)
            FONT_CACHE[size] = font
            return font
    font = ImageFont.load_default(size=size)
    FONT_CACHE[size] = font
    return font


def get_rank_font(size: int) -> ImageFont.FreeTypeFont:
    """Fuente regular y ligera para el número del puesto."""
    if size in RANK_FONT_CACHE:
        return RANK_FONT_CACHE[size]
    for candidate in RANK_FONT_CANDIDATES:
        if Path(candidate).exists():
            font = ImageFont.truetype(candidate, size)
            # Oswald es variable; peso 300 conserva el aspecto fino y estilizado.
            if "Oswald" in Path(candidate).name:
                try:
                    font.set_variation_by_axes([300])
                except (AttributeError, OSError, ValueError):
                    pass
            RANK_FONT_CACHE[size] = font
            return font
    font = get_font(size)
    RANK_FONT_CACHE[size] = font
    return font


# ---------------------------------------------------------------------------
# FilmAffinity
# ---------------------------------------------------------------------------


def load_filmaffinity_cache() -> dict[str, Any]:
    global FA_CACHE
    if FA_CACHE is None:
        try:
            data = json.loads(FILMAFFINITY_CACHE_FILE.read_text(encoding="utf-8"))
            FA_CACHE = data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            FA_CACHE = {}
    return FA_CACHE


def save_filmaffinity_cache() -> None:
    global FA_DIRTY
    if FA_CACHE is not None and FA_DIRTY:
        write_json(FILMAFFINITY_CACHE_FILE, FA_CACHE)
        FA_DIRTY = False


def filmaffinity_key(item_id: str, title: str, year: str, kind: str) -> str:
    if item_id.startswith("tt"):
        return item_id
    return f"{kind}:{normalize(title)}:{year}"


def fa_parse_rating(text: str) -> float | None:
    match = re.search(r"(\d[,.]\d)", text or "")
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except ValueError:
        return None


def fa_parse_year(text: str) -> int | None:
    match = re.search(r"\((\d{4})\)", text or "")
    if match:
        return int(match.group(1))
    match = re.search(r"\b(\d{4})\b", text or "")
    return int(match.group(1)) if match else None


def fa_title_score(candidate: str, target: str) -> int:
    left = normalize(candidate)
    right = normalize(target)
    if not left or not right:
        return 0
    if left == right:
        return 100
    if right in left or left in right:
        return 75
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    if left_tokens and right_tokens:
        overlap = len(left_tokens & right_tokens) / max(1, len(right_tokens))
        if overlap >= 0.8:
            return 60
    return 0


def fa_year_score(candidate_year: int | None, target_year: int | None) -> int:
    if candidate_year is None or target_year is None:
        return 0
    if candidate_year == target_year:
        return 40
    if abs(candidate_year - target_year) <= 1:
        return 20
    return -40


def fetch_filmaffinity(title: str, year: str, kind: str) -> dict[str, Any] | None:
    global FA_BLOCKED
    if FA_BLOCKED:
        return None
    target_year = int(year) if year and year.isdigit() else None
    queries = [title]
    if year:
        queries.append(f"{title} {year}")

    for query in queries:
        try:
            response = HTTP.get(
                FILMAFFINITY_SEARCH,
                params={"stext": query},
                timeout=35,
            )
        except requests.RequestException as exc:
            log(f"    FilmAffinity: {exc}")
            return None
        if response.status_code in (403, 429):
            log("    FilmAffinity: límite de peticiones; se reintentará otro día")
            FA_BLOCKED = True
            return None
        if response.status_code != 200:
            log(f"    FilmAffinity: HTTP {response.status_code}")
            return None

        soup = BeautifulSoup(response.text, "html.parser")
        page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if "demasiadas peticiones" in page_title.lower() or "too many requests" in page_title.lower():
            log("    FilmAffinity: bloqueo temporal; se reintentará otro día")
            FA_BLOCKED = True
            return None
        if re.search(r"/film\d+\.html", response.url):
            short_title = re.split(r"\s*\(", page_title, maxsplit=1)[0].strip()
            page_year = fa_parse_year(page_title)
            rating_el = soup.select_one("#movie-rat-avg") or soup.select_one("[itemprop='ratingValue']")
            rating = fa_parse_rating(rating_el.get_text(" ", strip=True)) if rating_el else None
            title_score = fa_title_score(short_title, title)
            year_score = fa_year_score(page_year, target_year)
            season_page = re.search(r"\bT\d{1,2}\b", short_title) is not None
            if (
                rating is not None
                and title_score >= 75
                and not (kind == "movie" and season_page)
                and (
                    page_year is None
                    or target_year is None
                    or abs(page_year - target_year) <= 1
                )
            ):
                return {
                    "rating": rating,
                    "url": response.url,
                    "matched_title": short_title,
                    "matched_year": page_year,
                    "score": title_score + year_score,
                    "query": query,
                }
            continue

        best: dict[str, Any] | None = None
        for card in soup.select(".movie-card"):
            title_link = card.select_one(".mc-title a")
            if title_link:
                card_title = title_link.get_text(" ", strip=True)
            else:
                title_el = card.select_one(".mc-title")
                card_title = title_el.get_text(" ", strip=True) if title_el else ""
            year_el = card.select_one(".mc-year")
            card_year = (
                fa_parse_year(year_el.get_text(" ", strip=True))
                if year_el
                else fa_parse_year(card.get_text(" ", strip=True))
            )
            rating_el = card.select_one(".ratings-wrap .avg")
            rating = fa_parse_rating(rating_el.get_text(" ", strip=True)) if rating_el else None
            if rating is None:
                continue
            season_page = re.search(r"\bT\d{1,2}\b", card_title) is not None
            if kind == "movie" and season_page:
                continue
            link = card.select_one("a[href*='/film']")
            url = link.get("href") if link else None
            title_score = fa_title_score(card_title, title)
            score = title_score + fa_year_score(card_year, target_year)
            if best is None or score > best["score"]:
                best = {
                    "rating": rating,
                    "url": url,
                    "matched_title": card_title,
                    "matched_year": card_year,
                    "score": score,
                    "title_score": title_score,
                    "query": query,
                }
        if best and best["score"] >= 100 and best["title_score"] >= 75:
            return best

    return {}


def filmaffinity_rating(item_id: str, title: str, year: str, kind: str) -> float | None:
    global FA_DIRTY, FA_FETCHES
    cache = load_filmaffinity_cache()
    key = filmaffinity_key(item_id, title, year, kind)
    now = time.time()
    entry = cache.get(key)
    stale_rating = None
    if isinstance(entry, dict):
        # Coincidencias verificadas a mano (título distinto en FilmAffinity).
        if entry.get("pinned"):
            return entry.get("rating")
        checked = float(entry.get("checked_at") or 0)
        age = now - checked
        ttl = FILMAFFINITY_TTL if entry.get("rating") is not None else FILMAFFINITY_MISS_TTL
        if age < ttl:
            return entry.get("rating")
        stale_rating = entry.get("rating")

    if FA_FETCHES >= FILMAFFINITY_MAX_FETCHES or FA_BLOCKED:
        return stale_rating

    FA_FETCHES += 1
    log(f"    FilmAffinity: {title} ({year or 's/f'})")
    result = fetch_filmaffinity(title, year, kind)
    if result is None:
        return stale_rating

    cache[key] = {
        "title": title,
        "year": year,
        "kind": kind,
        "checked_at": int(now),
        "rating": result.get("rating"),
        "url": result.get("url"),
        "matched_title": result.get("matched_title"),
        "matched_year": result.get("matched_year"),
    }
    FA_DIRTY = True
    save_filmaffinity_cache()
    if not FA_BLOCKED:
        time.sleep(FILMAFFINITY_DELAY)
    return cache[key]["rating"]


# ---------------------------------------------------------------------------
# Descarga de FlixPatrol
# ---------------------------------------------------------------------------


def fetch_curl_cffi(url: str) -> str:
    response = curl_requests.get(
        url,
        impersonate="chrome",
        timeout=35,
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
            "Cache-Control": "no-cache",
        },
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}")
    if looks_blocked(response.text):
        raise RuntimeError("Cloudflare o página vacía")
    return response.text


def fetch_flaresolverr(url: str) -> str:
    payload = {
        "cmd": "request.get",
        "url": url,
        "maxTimeout": 60000,
    }
    response = HTTP.post(FLARESOLVERR_URL, json=payload, timeout=75)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "ok":
        raise RuntimeError(f"FlareSolverr: {data.get('message') or data.get('status')}")
    solution = data.get("solution") or {}
    try:
        status = int(solution.get("status") or 200)
    except (TypeError, ValueError):
        status = 0
    text = solution.get("response") or ""
    if status >= 400:
        raise RuntimeError(f"FlareSolverr HTTP {status}")
    if looks_blocked(text):
        raise RuntimeError("Cloudflare no resuelto")
    return text


def fetch_page(url: str) -> str:
    errors: list[str] = []
    for attempt in range(1, 3):
        for name, fetcher in (("curl_cffi", fetch_curl_cffi), ("FlareSolverr", fetch_flaresolverr)):
            try:
                log(f"    intento {attempt} · {name}")
                text = fetcher(url)
                if "TOP 10" not in text:
                    raise RuntimeError("la página no contiene 'TOP 10'")
                return text
            except Exception as exc:  # noqa: BLE001 - se guarda para el error final
                errors.append(f"{name}: {exc}")
                log(f"    {name} falló: {exc}")
        if attempt < 2:
            time.sleep(4)
    raise RuntimeError(f"No se pudo descargar {url}. " + " | ".join(errors[-4:]))


def parse_page(html: str) -> dict[str, list[dict[str, Any]]]:
    soup = BeautifulSoup(html, "html.parser")
    parsed: dict[str, list[dict[str, Any]]] = {}

    for heading in soup.find_all("h3"):
        heading_text = heading.get_text(" ", strip=True)
        upper = heading_text.upper()
        if not upper.startswith("TOP 10"):
            continue
        if "MOVIE" in upper:
            kind = "movie"
        elif "TV" in upper or "SHOW" in upper:
            kind = "series"
        else:
            continue
        if kind in parsed:
            continue

        table = heading.find_next("table")
        if table is None:
            continue

        items: list[dict[str, Any]] = []
        for row in table.find_all("tr"):
            cells = row.find_all("td")
            if len(cells) < 3:
                continue
            rank_text = cells[0].get_text(" ", strip=True).rstrip(".")
            if not rank_text.isdigit():
                continue
            link = cells[2].find("a", href=True)
            if link is None:
                continue
            title = link.get_text(" ", strip=True)
            if not title:
                continue
            match = re.search(r"/title/([^/?#]+)/?", link["href"])
            slug = match.group(1) if match else ""
            items.append({"rank": int(rank_text), "title": title, "slug": slug})

        items.sort(key=lambda item: item["rank"])
        if items:
            parsed[kind] = items[:10]

    return parsed


def validate_items(items: list[dict[str, Any]], label: str) -> None:
    ranks = [int(item["rank"]) for item in items]
    if ranks != list(range(1, 11)):
        raise RuntimeError(f"{label}: se esperaban los puestos 1-10, se recibió {ranks}")


# ---------------------------------------------------------------------------
# TMDB
# ---------------------------------------------------------------------------


def tmdb_get(path: str, **params: Any) -> dict[str, Any] | None:
    if not TMDB_API_KEY:
        raise RuntimeError("Falta la variable TMDB_API_KEY")
    query = dict(params)
    query["api_key"] = TMDB_API_KEY
    query.setdefault("language", "es-ES")
    url = TMDB_BASE + path
    last_error: Exception | None = None

    for attempt in range(4):
        try:
            response = HTTP.get(url, params=query, timeout=30)
            if response.status_code == 429:
                wait = int(response.headers.get("Retry-After", "2"))
                log(f"    TMDB 429; esperando {wait}s")
                time.sleep(wait)
                continue
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(f"TMDB {path}: {last_error}")


def year_from_slug(slug: str) -> int | None:
    match = re.search(r"(19\d{2}|20\d{2})$", slug or "")
    return int(match.group(1)) if match else None


def candidate_year(candidate: dict[str, Any], kind: str) -> int | None:
    date = candidate.get("release_date") if kind == "movie" else candidate.get("first_air_date")
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


def score_candidate(candidate: dict[str, Any], title: str, year: int | None, kind: str) -> float:
    names = [
        candidate.get("title"),
        candidate.get("original_title"),
        candidate.get("name"),
        candidate.get("original_name"),
    ]
    normalized_names = {normalize(name) for name in names if name}
    target = normalize(title)
    score = 0.0

    segments = [segment.strip() for segment in re.split(r"[:–—]", title) if segment.strip()]
    last_segment = normalize(segments[-1]) if len(segments) > 1 else ""
    original_names = {
        normalize(candidate.get("original_title") or candidate.get("original_name"))
    }

    if target in normalized_names:
        score += 100.0
    elif last_segment and len(last_segment) >= 4 and last_segment in original_names:
        # "The Divergent Series: Allegiant" -> el título original es "Allegiant".
        score += 100.0
    else:
        target_tokens = set(target.split())
        best_overlap = 0.0
        for name in normalized_names:
            tokens = set(name.split())
            if not tokens:
                continue
            overlap = len(target_tokens & tokens) / max(1, len(target_tokens))
            best_overlap = max(best_overlap, overlap)
        score += 45.0 * best_overlap

    found_year = candidate_year(candidate, kind)
    if year and found_year:
        if found_year == year:
            score += 30.0
        elif abs(found_year - year) <= 1:
            score += 12.0

    if candidate.get("poster_path"):
        score += 15.0
    if (candidate.get("vote_count") or 0) > 5:
        score += 5.0
    score += min(float(candidate.get("popularity") or 0), 100.0) / 100.0
    return score


def search_tmdb(title: str, kind: str, slug: str) -> tuple[dict[str, Any] | None, float]:
    year = year_from_slug(slug)
    path = "/search/movie" if kind == "movie" else "/search/tv"
    cleaned = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", title).strip() or title
    segments = [segment.strip() for segment in re.split(r"\s*[:–—]\s*", cleaned) if segment.strip()]
    queries = [cleaned]
    if len(segments) > 1:
        for extra in (segments[0], segments[-1]):
            if extra and all(normalize(extra) != normalize(existing) for existing in queries):
                queries.append(extra)

    candidates: dict[int, dict[str, Any]] = {}

    for language in ("es-ES", "en-US"):
        for query_text in queries:
            params: dict[str, Any] = {
                "query": query_text,
                "include_adult": "false",
                "language": language,
            }
            if year:
                if kind == "movie":
                    params["year"] = year
                else:
                    params["first_air_date_year"] = year

            data = tmdb_get(path, **params)
            results = (data or {}).get("results") or []
            if not results and year:
                params.pop("year", None)
                params.pop("first_air_date_year", None)
                data = tmdb_get(path, **params)
                results = (data or {}).get("results") or []

            for candidate in results:
                candidates[int(candidate["id"])] = candidate

    if not candidates:
        return None, 0.0

    ranked = sorted(
        ((score_candidate(candidate, cleaned, year, kind), candidate) for candidate in candidates.values()),
        key=lambda pair: pair[0],
        reverse=True,
    )
    return ranked[0][1], ranked[0][0]


def tmdb_details(tmdb_id: int, kind: str) -> dict[str, Any] | None:
    path = f"/movie/{tmdb_id}" if kind == "movie" else f"/tv/{tmdb_id}"
    return tmdb_get(path, append_to_response="external_ids")


def enrich_item(entry: dict[str, Any], kind: str, platform: dict[str, str]) -> dict[str, Any]:
    title = entry["title"]
    slug = entry.get("slug") or ""
    candidate, relevance = search_tmdb(title, kind, slug)

    if candidate is None or relevance < 55.0:
        reason = "sin resultados" if candidate is None else f"coincidencia débil ({relevance:.1f})"
        log(f"    AVISO: {title!r} ({slug}) {reason}")
        return {
            "id": f"local-{platform['key']}-{kind}-{safe_filename(slug or title)}",
            "name": title,
            "description": (
                f"Título del Top 10 de {platform['name']} en España. "
                "No se encontró una ficha fiable en TMDB."
            ),
            "releaseInfo": "",
            "genres": [],
            "rating": None,
            "poster_source": None,
            "backdrop_source": None,
            "tmdb_id": None,
            "relevance": relevance,
            "warning": reason,
        }

    tid = int(candidate["id"])
    details = tmdb_details(tid, kind) or candidate
    name = (
        details.get("title")
        or details.get("name")
        or candidate.get("title")
        or candidate.get("name")
        or title
    )
    overview = details.get("overview") or candidate.get("overview") or ""
    poster_path = details.get("poster_path") or candidate.get("poster_path")
    backdrop_path = details.get("backdrop_path") or candidate.get("backdrop_path")
    date = (
        details.get("release_date")
        or details.get("first_air_date")
        or candidate.get("release_date")
        or candidate.get("first_air_date")
        or ""
    )
    external_ids = details.get("external_ids") or {}
    imdb_id = external_ids.get("imdb_id")
    item_id = imdb_id if imdb_id else f"tmdb-{tid}"

    genres = [
        genre.get("name")
        for genre in (details.get("genres") or [])
        if isinstance(genre, dict) and genre.get("name")
    ]
    rating = details.get("vote_average")
    if rating in (0, 0.0, None):
        rating = None

    return {
        "id": item_id,
        "name": name,
        "description": overview or f"Top 10 de {platform['name']} en España.",
        "releaseInfo": str(date)[:4] if date else "",
        "genres": genres,
        "rating": float(rating) if rating is not None else None,
        "poster_source": f"{TMDB_IMG}{poster_path}" if poster_path else None,
        "backdrop_source": f"{TMDB_BACKDROP}{backdrop_path}" if backdrop_path else None,
        "tmdb_id": tid,
        "relevance": relevance,
        "warning": None,
    }


# ---------------------------------------------------------------------------
# Imágenes
# ---------------------------------------------------------------------------


def download_image(url: str | None) -> bytes | None:
    if not url:
        return None
    for attempt in range(3):
        try:
            response = HTTP.get(url, timeout=60)
            if response.status_code == 200 and response.content:
                return response.content
            if response.status_code == 404:
                return None
        except requests.RequestException as exc:
            log(f"    imagen: {exc}")
        time.sleep(1 + attempt)
    return None


def placeholder_image(title: str, platform: dict[str, str]) -> Image.Image:
    image = Image.new("RGB", (600, 900), (10, 11, 16))
    draw = ImageDraw.Draw(image)
    top = (24, 26, 38)
    bottom = (6, 7, 11)
    for y in range(900):
        ratio = y / 899
        color = tuple(int(top[i] * (1 - ratio) + bottom[i] * ratio) for i in range(3))
        draw.line([(0, y), (600, y)], fill=color)

    draw.rectangle([0, 0, 16, 900], fill=platform["accent"])

    platform_font = get_font(26)
    platform_width = draw.textlength(platform["name"].upper(), font=platform_font)
    draw.text((564 - platform_width, 34), platform["name"].upper(), font=platform_font, fill=(205, 205, 220))

    title_font = get_font(44)
    words = title.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=title_font) <= 520:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    lines = lines[:5]
    line_height = 54
    y = 760 - len(lines) * line_height
    for line in lines:
        draw.text((36, y), line, font=title_font, fill=(255, 255, 255))
        y += line_height
    return image


def draw_filmaffinity_badge(image: Image.Image, rating: float) -> None:
    draw = ImageDraw.Draw(image, "RGBA")
    text = f"FA {rating:.1f}".replace(".", ",")
    font = get_font(32)
    box = draw.textbbox((0, 0), text, font=font)
    pad_x, pad_y = 15, 10
    star_radius = 11
    gap = 9
    text_width = box[2] - box[0]
    width = pad_x * 2 + star_radius * 2 + gap + text_width
    height = max(box[3] - box[1], star_radius * 2) + pad_y * 2
    x = (image.width - width) // 2
    y = image.height - 22 - height
    draw.rounded_rectangle(
        [x, y, x + width, y + height],
        radius=10,
        fill=(0, 0, 0, 190),
        outline=(255, 255, 255, 70),
        width=1,
    )
    # Estrella amarilla de valoración.
    cx = x + pad_x + star_radius
    cy = y + height / 2
    points = []
    for index in range(10):
        angle = -math.pi / 2 + index * math.pi / 5
        radius = star_radius if index % 2 == 0 else star_radius * 0.45
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    draw.polygon(points, fill=(255, 196, 0, 255))
    draw.text(
        (x + pad_x + star_radius * 2 + gap - box[0], y + pad_y - box[1]),
        text,
        font=font,
        fill=(255, 255, 255, 255),
    )


def make_poster(
    source_url: str | None,
    rank: int,
    title: str,
    platform: dict[str, str],
    output_path: Path,
    fa_rating: float | None = None,
) -> None:
    image: Image.Image | None = None
    data = download_image(source_url)
    if data:
        try:
            image = Image.open(io.BytesIO(data)).convert("RGB")
            image = ImageOps.fit(
                image,
                (600, 900),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.4),
            )
        except Exception as exc:  # noqa: BLE001 - se usa el placeholder
            log(f"    no se pudo abrir la imagen: {exc}")
            image = None
    if image is None:
        image = placeholder_image(title, platform)

    number = str(rank)
    font_size = 220 if rank < 10 else 180
    # Contorno hueco fino: negro discreto alrededor y un perfil blanco ligero.
    black_edge = 6
    white_edge = 3
    measure = ImageDraw.Draw(image)

    while font_size > 70:
        font = get_rank_font(font_size)
        box = measure.textbbox((0, 0), number, font=font)
        if box[2] - box[0] + black_edge * 2 <= 280:
            break
        font_size -= 10

    font = get_rank_font(font_size)
    box = measure.textbbox((0, 0), number, font=font)
    x = 34 + black_edge - box[0]
    y = 24 + black_edge - box[1]
    width = box[2] - box[0] + black_edge * 2

    # Capa transparente para dibujar solo los contornos.
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    layer_draw = ImageDraw.Draw(layer, "RGBA")
    layer_draw.text(
        (x, y),
        number,
        font=font,
        fill=(0, 0, 0, 0),
        stroke_width=black_edge * 2,
        stroke_fill=(0, 0, 0, 255),
    )
    layer_draw.text(
        (x, y),
        number,
        font=font,
        fill=(0, 0, 0, 0),
        stroke_width=white_edge * 2,
        stroke_fill=(255, 255, 255, 255),
    )

    # Recorta el cuerpo del glifo: el interior queda transparente.
    glyph_mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(glyph_mask).text((x, y), number, font=font, fill=255)
    layer.putalpha(ImageChops.subtract(layer.getchannel("A"), glyph_mask))
    image = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")

    if fa_rating is not None:
        draw_filmaffinity_badge(image, fa_rating)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, "JPEG", quality=90, optimize=True, progressive=True)


def make_brand_assets() -> None:
    logo = Image.new("RGB", (512, 512), (10, 11, 16))
    draw = ImageDraw.Draw(logo)
    draw.rectangle([0, 0, 512, 10], fill="#E50914")
    draw.text((40, 50), "TOP", font=get_font(64), fill=(225, 225, 235))
    draw.text((28, 112), "10", font=get_font(250), fill=(255, 255, 255))
    draw.text((40, 404), "ESPAÑA", font=get_font(52), fill=(255, 255, 255))
    x = 40
    for platform in PLATFORMS:
        draw.rounded_rectangle([x, 468, x + 52, 480], radius=4, fill=platform["accent"])
        x += 68
    logo.save(DIST / "logo.png", "PNG", optimize=True)

    background = Image.new("RGB", (1920, 1080), (8, 9, 14))
    draw = ImageDraw.Draw(background)
    for y in range(1080):
        ratio = y / 1079
        color = (int(12 + 10 * ratio), int(12 + 8 * ratio), int(20 + 14 * ratio))
        draw.line([(0, y), (1920, y)], fill=color)
    draw.text((110, 280), "TOP 10", font=get_font(220), fill=(255, 255, 255))
    draw.text((120, 548), "ESPAÑA", font=get_font(110), fill=(255, 255, 255))
    draw.rectangle([120, 710, 520, 720], fill="#E50914")
    draw.text(
        (120, 770),
        "Netflix · Prime Video · Disney+ · Apple TV+ · HBO Max · SkyShowtime",
        font=get_font(34),
        fill=(190, 190, 205),
    )
    background.save(DIST / "background.jpg", "JPEG", quality=88, optimize=True, progressive=True)


# ---------------------------------------------------------------------------
# Construcción del addon
# ---------------------------------------------------------------------------


def build_catalog(
    platform: dict[str, str],
    kind: str,
    label: str,
    entries: list[dict[str, Any]],
    manifest_catalogs: list[dict[str, Any]],
    written_meta: set[tuple[str, str]],
    warnings: list[dict[str, Any]],
    status_catalogs: dict[str, Any],
) -> None:
    global FA_RATED, FA_TOTAL
    catalog_id = f"{platform['key']}-{kind}-es"
    catalog_path = DIST / "catalog" / kind / f"{catalog_id}.json"
    poster_dir = DIST / "posters" / catalog_id
    poster_dir.mkdir(parents=True, exist_ok=True)

    metas: list[dict[str, Any]] = []
    for entry in entries:
        rank = int(entry["rank"])
        enriched = enrich_item(entry, kind, platform)
        fa_rating = filmaffinity_rating(
            enriched["id"],
            enriched["name"],
            enriched["releaseInfo"],
            kind,
        )
        FA_TOTAL += 1
        if fa_rating is not None:
            FA_RATED += 1
        poster_name = f"{rank:02d}.jpg"
        poster_path = poster_dir / poster_name
        make_poster(
            enriched["poster_source"],
            rank,
            enriched["name"],
            platform,
            poster_path,
            fa_rating=fa_rating,
        )
        poster_url = f"{SITE_URL}/posters/{catalog_id}/{poster_name}?v={BUILD_ID}"

        meta: dict[str, Any] = {
            "id": enriched["id"],
            "type": kind,
            "name": enriched["name"],
            "poster": poster_url,
            "posterShape": "poster",
            "description": enriched["description"],
            "releaseInfo": enriched["releaseInfo"],
            "genres": enriched["genres"],
        }
        if enriched["rating"] is not None:
            meta["imdbRating"] = f"{enriched['rating']:.1f}"
        background_url = enriched["backdrop_source"] or f"{SITE_URL}/background.jpg"
        meta["background"] = background_url

        item = dict(meta)
        metas.append(item)

        meta_key = (kind, enriched["id"])
        if meta_key not in written_meta:
            write_json(
                DIST / "meta" / kind / f"{safe_filename(enriched['id'])}.json",
                {"meta": meta},
            )
            written_meta.add(meta_key)

        if enriched["warning"]:
            warnings.append(
                {
                    "platform": platform["name"],
                    "type": kind,
                    "rank": rank,
                    "title": entry["title"],
                    "reason": enriched["warning"],
                }
            )

    write_json(catalog_path, {"metas": metas})
    manifest_catalogs.append(
        {
            "type": kind,
            "id": catalog_id,
            "name": f"{platform['name']} · Top 10",
        }
    )
    status_catalogs[catalog_id] = {
        "name": f"{platform['name']} · {label}",
        "count": len(metas),
        "first": metas[0]["name"] if metas else None,
        "updatedAt": NOW_ISO,
    }


def main() -> int:
    if not SITE_URL:
        raise RuntimeError("Falta la variable SITE_URL")
    if not TMDB_API_KEY:
        raise RuntimeError("Falta la variable TMDB_API_KEY")

    log(f"Build {BUILD_ID} · {SITE_URL}")
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)

    make_brand_assets()

    scraped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for index, platform in enumerate(PLATFORMS, start=1):
        url = f"{FLIXPATROL_BASE}/{platform['slug']}/spain/"
        log(f"[{index}/{len(PLATFORMS)}] {platform['name']}: {url}")
        html = fetch_page(url)
        parsed = parse_page(html)
        for kind in ("movie", "series"):
            items = parsed.get(kind, [])
            validate_items(items, f"{platform['name']} {kind}")
            log(f"    {kind}: {len(items)} títulos")
        scraped[platform["key"]] = parsed

    manifest_catalogs: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    status_catalogs: dict[str, Any] = {}
    written_meta: set[tuple[str, str]] = set()

    for platform in PLATFORMS:
        for kind_info in KINDS:
            kind = kind_info["key"]
            label = kind_info["label"]
            log(f"[TMDB] {platform['name']} · {label}")
            build_catalog(
                platform=platform,
                kind=kind,
                label=label,
                entries=scraped[platform["key"]][kind],
                manifest_catalogs=manifest_catalogs,
                written_meta=written_meta,
                warnings=warnings,
                status_catalogs=status_catalogs,
            )

    manifest = {
        "id": "com.projectosgit.top10es",
        "version": "1.0.0",
        "name": "Top 10 España · FlixPatrol",
        "description": (
            "Top 10 diario de Netflix, Prime Video, Disney+, Apple TV+, HBO Max y "
            "SkyShowtime en España, con carátulas numeradas."
        ),
        "logo": f"{SITE_URL}/logo.png",
        "background": f"{SITE_URL}/background.jpg",
        "resources": ["catalog", "meta"],
        "types": ["movie", "series"],
        "catalogs": manifest_catalogs,
        "idPrefixes": ["tt", "tmdb-", "local-"],
    }

    status = {
        "source": "flixpatrol",
        "country": "ES",
        "updatedAt": NOW_ISO,
        "build": BUILD_ID,
        "site": SITE_URL,
        "catalogs": status_catalogs,
        "filmaffinity": {"rated": FA_RATED, "total": FA_TOTAL},
        "warnings": warnings,
    }

    write_json(DIST / "manifest.json", manifest)
    write_json(DIST / "status.json", status)

    log("")
    log(f"Catálogos: {len(manifest_catalogs)}")
    log(f"FilmAffinity: {FA_RATED}/{FA_TOTAL} con nota")
    log(f"Avisos TMDB: {len(warnings)}")
    if warnings:
        for warning in warnings:
            log(
                f"  - {warning['platform']} {warning['type']} #{warning['rank']}: "
                f"{warning['title']} ({warning['reason']})"
            )
    log(f"Listo: {DIST}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - se muestra el error completo en Actions
        log(f"ERROR: {exc}")
        traceback.print_exc()
        raise SystemExit(1)
