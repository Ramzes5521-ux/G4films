"""Strict movie-title search for G4films using Internet Archive's public API."""
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import jsonify, request

SOURCES = [
    {
        "id": "archive",
        "name": "Internet Archive",
        "description": "Поиск художественных фильмов с доступным видеофайлом.",
        "url": "https://archive.org/details/feature_films",
    },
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

NOTICE = "Поиск выполняется по названиям фильмов; в выдачу попадают только записи с доступным видеофайлом."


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


def _has_playable_video(identifier):
    data = _get_json("https://archive.org/metadata/" + urllib.parse.quote(identifier, safe=""))
    metadata = data.get("metadata") or {}
    if metadata.get("mediatype") not in ("movies", "video"):
        return False
    video_formats = (
        "mpeg4", "h.264", "h264", "ogg video", "webm", "matroska", "mpeg2",
        "quicktime", "windows media",
    )
    for file_info in data.get("files") or []:
        name = str(file_info.get("name") or "").lower()
        fmt = str(file_info.get("format") or "").lower()
        if file_info.get("private") == "true":
            continue
        if fmt in video_formats or name.endswith((".mp4", ".m4v", ".webm", ".ogv", ".ogg", ".mkv", ".mov", ".mpg", ".mpeg", ".avi", ".wmv")):
            return True
    return False


def search_archive(query, limit=30):
    params = {
        "q": 'mediatype:movies AND title:"' + query.replace('"', " ").replace(":", " ") + '"',
        "fl[]": ["identifier", "title", "year", "description"],
        "rows": str(limit),
        "page": "1",
        "output": "json",
        "sort[]": "downloads desc",
    }
    data = _get_json("https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params, doseq=True))
    docs = data.get("response", {}).get("docs", [])
    candidates = []
    for doc in docs:
        identifier = str(doc.get("identifier") or "").strip()
        title = str(doc.get("title") or "").strip()
        if not identifier or not title or not _has_title_match(title, query):
            continue
        candidates.append((identifier, title, doc))

    results = []
    # Verify actual video files before showing a result. Limit metadata lookups to keep search fast.
    with ThreadPoolExecutor(max_workers=5) as pool:
        checks = {pool.submit(_has_playable_video, item[0]): item for item in candidates[:15]}
        for future in as_completed(checks):
            identifier, title, doc = checks[future]
            try:
                if not future.result():
                    continue
            except Exception:
                continue
            description = doc.get("description") or ""
            if isinstance(description, list):
                description = " ".join(str(x) for x in description[:2])
            results.append({
                "id": "ia:" + identifier,
                "title": title[:180],
                "description": re.sub(r"<[^>]*>", " ", str(description))[:350],
                "genre": "Фильм",
                "poster": "https://archive.org/services/img/" + urllib.parse.quote(identifier),
                "url": "https://archive.org/embed/" + urllib.parse.quote(identifier),
                "source": "Internet Archive",
                "source_url": "https://archive.org/details/" + urllib.parse.quote(identifier),
                "playable": "embed",
                "year": str(doc.get("year") or ""),
            })
    results.sort(key=lambda item: int(item.get("year") or 0) if str(item.get("year") or "").isdigit() else 0, reverse=True)
    return results[:limit]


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
        user, error = require_user()
        if error:
            return error
        query = request.args.get("q", "").strip()[:100]
        if len(query) < 3 or not any(ch.isalnum() for ch in query):
            return jsonify({"results": [], "errors": [], "suggestions": ""})

        results = []
        errors = []
        suggestions = ""
        try:
            results.extend(search_archive(query))
        except Exception as exc:
            app.logger.warning("Internet Archive search failed: %s", type(exc).__name__)
            errors.append("Internet Archive")

        try:
            google_results, suggestions = search_google_movies(query)
            results.extend(google_results)
        except Exception as exc:
            app.logger.warning("Google movie search failed: %s", type(exc).__name__)
            errors.append("Google Search")

        unique = []
        seen = set()
        for item in results:
            key = _normalise(item.get("title", ""))
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return jsonify({
            "results": unique[:30],
            "errors": errors,
            "suggestions": suggestions,
        })
