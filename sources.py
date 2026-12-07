"""Google-grounded movie search routes for G4films."""
import json
import os
import re
import urllib.parse
import urllib.request
import urllib.error
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import jsonify, request

SOURCES = [
    {
        "id": "mosfilm",
        "name": "Мосфильм",
        "description": "Официальный каталог киностудии.",
        "url": "https://www.mosfilm.ru/",
    },
    {
        "id": "culture",
        "name": "Культура.РФ — кино",
        "description": "Каталог фильмов на культурном портале.",
        "url": "https://www.culture.ru/live/cinema/movies",
    },
]

NOTICE = "Поиск фильмов выполняется через Google Search. Доступность просмотра зависит от сайта-источника."

# Cache repeated movie searches to reduce external API calls and latency.
_SEARCH_CACHE = {}
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE_TTL = 600
_SEARCH_COOLDOWN_SECONDS = 1800
_SEARCH_INFLIGHT = {}
_SEARCH_COOLDOWN_UNTIL = 0


def _get_json(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "G4films/1.0 (film catalogue; contact: support@g4films.app)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read(4 * 1024 * 1024).decode("utf-8"))


def _normalise(value):
    value = str(value or "").lower().replace("ё", "е")
    return re.sub(r"[^a-zа-я0-9]+", " ", value).strip()


def _has_title_match(title, query):
    wanted = [part for part in _normalise(query).split() if len(part) >= 2]
    actual = _normalise(title).split()
    if not wanted or not actual:
        return False
    # Every meaningful query word must occur in the film title, not only its description.
    return all(any(word in title_word or title_word in word for title_word in actual) for word in wanted)


def search_google_movies(query, limit=8):
    """Use Gemini + Google Search grounding; return only cited, title-matched film pages."""
    import os
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return [], ""

    prompt = (
        "Найди в Google Search фильмы по запросу: " + query + ".\n"
        "Верни только JSON-массив максимум из " + str(limit) + " объектов без Markdown.\n"
        "Каждый объект: title (официальное название фильма), year (год или пустая строка), "
        "description (короткое описание до 180 символов), source_url (точный URL страницы источника).\n"
        "Ищи только страницы конкретных фильмов на официальных сайтах киностудий, "
        "официальных телеканалов, лицензированных видеосервисов, государственных киноархивов "
        "или публичных архивов с законно доступным видео. Не включай трейлеры, новости, "
        "обзоры, списки, торрент-сайты, пиратские онлайн-кинотеатры, соцсети и страницы "
        "с неопределённым правом показа. Не выдумывай URL. Если подходящих страниц нет, верни []."
    )
    payload = {
        "model": "gemini-3.8-flash",
        "input": prompt,
        "tools": [{"type": "google_search"}],
    }
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
            "Api-Revision": "2026-05-20",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=18) as response:
        data = json.loads(response.read(3 * 1024 * 1024).decode("utf-8"))

    text_parts = []
    cited_urls = set()
    suggestions = ""
    for step in data.get("steps") or []:
        step_type = step.get("type")
        if step_type == "google_search_result":
            for item in step.get("result") or []:
                snippet = item.get("search_suggestions")
                if isinstance(snippet, str) and snippet.strip():
                    suggestions = snippet[:30000]
        elif step_type == "model_output":
            for part in step.get("content") or []:
                if part.get("type") == "text":
                    text_parts.append(str(part.get("text") or ""))
                    for annotation in part.get("annotations") or []:
                        if annotation.get("type") == "url_citation":
                            url = str(annotation.get("url") or "").strip()
                            parsed = urllib.parse.urlparse(url)
                            if parsed.scheme == "https" and parsed.netloc:
                                cited_urls.add(url)

    output = "\n".join(text_parts).strip()
    start, end = output.find("["), output.rfind("]")
    if start < 0 or end < start:
        return [], suggestions
    try:
        candidates = json.loads(output[start:end + 1])
    except Exception:
        return [], suggestions
    if not isinstance(candidates, list):
        return [], suggestions

    results = []
    seen = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:180]
        url = str(item.get("source_url") or "").strip()
        parsed = urllib.parse.urlparse(url)
        if (
            not title or url not in cited_urls
            or parsed.scheme != "https" or not parsed.netloc
            or not _has_title_match(title, query)
            or any(term in parsed.netloc.lower() for term in (
                "torrent", "rutracker", "1337x", "thepiratebay"
            ))
        ):
            continue
        key = (title.casefold(), url)
        if key in seen:
            continue
        seen.add(key)
        results.append({
            "id": "google:" + str(abs(hash(url))),
            "title": title,
            "description": str(item.get("description") or "Страница фильма найдена через Google Search.")[:350],
            "genre": "Фильм",
            "poster": "",
            "url": url,
            "source": "Google Search",
            "source_url": url,
            "playable": "external",
            "year": str(item.get("year") or "")[:4],
        })
        if len(results) >= limit:
            break
    return results, suggestions


def register_source_routes(app, require_user):
    @app.get("/api/sources")
    def list_sources():
        user, error = require_user()
        if error:
            return error
        return jsonify({"sources": SOURCES, "notice": NOTICE})

    @app.get("/api/search")
    def federated_search():
        global _SEARCH_COOLDOWN_UNTIL
        user, error = require_user()
        if error:
            return error
        query = request.args.get("q", "").strip()[:100]
        if len(query) < 3 or not any(ch.isalnum() for ch in query):
            return jsonify({"results": [], "errors": [], "suggestions": ""})

        cache_key = _normalise(query)
        generic_terms = {"фильм", "кино", "смотреть", "онлайн", "видео", "найти", "поиск"}
        meaningful_terms = [word for word in cache_key.split() if word not in generic_terms]
        if not meaningful_terms:
            return jsonify({
                "results": [], "errors": [],
                "suggestions": "Введи название конкретного фильма, а не общий запрос."
            })

        now = time.time()
        with _SEARCH_CACHE_LOCK:
            cached = _SEARCH_CACHE.get(cache_key)
            if cached and now - cached["time"] < _SEARCH_CACHE_TTL:
                return jsonify(cached["payload"])
            if cached:
                _SEARCH_CACHE.pop(cache_key, None)
            if now < _SEARCH_COOLDOWN_UNTIL:
                return jsonify({
                    "results": [],
                    "errors": ["Поиск Google временно ограничен квотой. Попробуй позже."],
                    "suggestions": "Каталог G4films продолжает работать. Внутренний каталог доступен."
                })
            wait_event = _SEARCH_INFLIGHT.get(cache_key)
            is_owner = wait_event is None
            if is_owner:
                wait_event = threading.Event()
                _SEARCH_INFLIGHT[cache_key] = wait_event

        if not is_owner:
            wait_event.wait(timeout=25)
            with _SEARCH_CACHE_LOCK:
                cached = _SEARCH_CACHE.get(cache_key)
                if cached and time.time() - cached["time"] < _SEARCH_CACHE_TTL:
                    return jsonify(cached["payload"])
            return jsonify({
                "results": [], "errors": ["Поиск временно не завершился"],
                "suggestions": "Попробуй повторить запрос немного позже."
            })

        results = []
        errors = []
        suggestions = ""
        if not os.getenv("GEMINI_API_KEY", "").strip():
            errors.append("Внешний поиск не настроен: отсутствует API-ключ.")
        else:
            try:
                google_results, suggestions = search_google_movies(" ".join(meaningful_terms))
                results.extend(google_results)
            except urllib.error.HTTPError as exc:
                try:
                    raw_error = exc.read(2000).decode("utf-8", "replace")
                    try:
                        parsed_error = json.loads(raw_error)
                        provider_message = str(
                            (parsed_error.get("error") or {}).get("message") or raw_error
                        )[:500]
                    except Exception:
                        provider_message = raw_error[:500]
                except Exception:
                    provider_message = "response body unavailable"
                app.logger.warning(
                    "Google movie search HTTP %s: %s", exc.code, provider_message
                )
                if exc.code == 429:
                    errors.append("Поиск Google временно ограничен квотой. Попробуй позже.")
                    with _SEARCH_CACHE_LOCK:
                        _SEARCH_COOLDOWN_UNTIL = time.time() + _SEARCH_COOLDOWN_SECONDS
                else:
                    errors.append("Внешний поиск временно недоступен.")
            except Exception as exc:
                app.logger.warning("Google movie search failed: %s", type(exc).__name__)
                errors.append("Внешний поиск временно недоступен.")

        unique = []
        seen = set()
        for item in results:
            key = _normalise(item.get("title", ""))
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(item)
        payload = {
            "results": unique[:30],
            "errors": errors,
            "suggestions": suggestions,
        }
        with _SEARCH_CACHE_LOCK:
            if len(_SEARCH_CACHE) >= 100:
                oldest = min(_SEARCH_CACHE, key=lambda key: _SEARCH_CACHE[key]["time"])
                _SEARCH_CACHE.pop(oldest, None)
            _SEARCH_CACHE[cache_key] = {"time": time.time(), "payload": payload}
            _SEARCH_INFLIGHT.pop(cache_key, None)
            wait_event.set()
        return jsonify(payload)
