"""Official source directory and federated movie search for G4films."""
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from flask import jsonify, request

SOURCES = [
    {
        "id": "archive",
        "name": "Internet Archive",
        "description": "Поиск фильмов и видео в открытом архиве.",
        "url": "https://archive.org/details/feature_films",
    },
    {
        "id": "wikimedia",
        "name": "Wikimedia Commons",
        "description": "Поиск видеофайлов в медиахранилище Wikimedia.",
        "url": "https://commons.wikimedia.org/wiki/Category:Films",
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

NOTICE = (
    "Результаты собираются из подключённых каталогов. "
    "Доступность встраивания зависит от конкретного видео и настроек источника."
)


def _get_json(url, user_agent="G4films/1.0 (movie search)"):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": user_agent, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=9) as response:
        return json.loads(response.read(4 * 1024 * 1024).decode("utf-8"))


def search_archive(query, limit=12):
    params = {
        "q": 'mediatype:movies AND "' + query.replace('"', ' ') + '"',
        "fl[]": ["identifier", "title", "year", "creator", "description"],
        "rows": str(limit),
        "page": "1",
        "output": "json",
        "sort[]": "downloads desc",
    }
    encoded = urllib.parse.urlencode(params, doseq=True)
    data = _get_json("https://archive.org/advancedsearch.php?" + encoded)
    docs = data.get("response", {}).get("docs", [])
    results = []
    for doc in docs:
        identifier = str(doc.get("identifier") or "")
        if not identifier:
            continue
        title = str(doc.get("title") or identifier).strip()
        description = doc.get("description") or ""
        if isinstance(description, list):
            description = " ".join(str(x) for x in description[:2])
        results.append({
            "id": "ia:" + identifier,
            "title": title[:180],
            "description": re.sub(r"<[^>]*>", " ", str(description))[:350],
            "genre": "Internet Archive",
            "poster": "https://archive.org/services/img/" + urllib.parse.quote(identifier),
            "url": "https://archive.org/embed/" + urllib.parse.quote(identifier),
            "source": "Internet Archive",
            "source_url": "https://archive.org/details/" + urllib.parse.quote(identifier),
            "playable": "embed",
            "year": str(doc.get("year") or ""),
        })
    return results


def search_commons(query, limit=12):
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": "filetype:video " + query,
        "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|extmetadata",
        "iiurlwidth": "360",
        "format": "json",
        "formatversion": "2",
    }
    data = _get_json("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params))
    pages = data.get("query", {}).get("pages", [])
    results = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        media_url = info.get("url", "")
        if not media_url:
            continue
        title = str(page.get("title") or "Видео Wikimedia").replace("File:", "")
        meta = info.get("extmetadata") or {}
        desc = (meta.get("ImageDescription") or {}).get("value", "")
        desc = re.sub(r"<[^>]*>", " ", str(desc))
        thumb = info.get("thumburl") or ""
        results.append({
            "id": "commons:" + str(page.get("pageid", title)),
            "title": title[:180],
            "description": desc[:350],
            "genre": "Wikimedia Commons",
            "poster": thumb,
            "url": media_url,
            "source": "Wikimedia Commons",
            "source_url": page.get("canonicalurl") or ("https://commons.wikimedia.org/wiki/" + urllib.parse.quote(page.get("title", "").replace(" ", "_"))),
            "playable": "direct",
            "year": "",
        })
    return results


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
        if len(query) < 2:
            return jsonify({"results": [], "errors": []})

        tasks = [("Internet Archive", search_archive), ("Wikimedia Commons", search_commons)]
        results, errors = [], []
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(fn, query): name for name, fn in tasks}
            for future, name in [(f, futures[f]) for f in futures]:
                try:
                    results.extend(future.result(timeout=12))
                except Exception as exc:
                    errors.append(name + ": " + type(exc).__name__)

        # Deduplicate by normalized title.
        unique, seen = [], set()
        for item in results:
            key = re.sub(r"[^a-zа-я0-9]", "", item["title"].lower())
            if key and key not in seen:
                seen.add(key)
                unique.append(item)
        return jsonify({"results": unique[:24], "errors": errors})
