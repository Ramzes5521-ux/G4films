"""Official source directory for G4films.

These are discovery pages, not guaranteed playable streams.
Check rights, territory, free access and embedding permission per title.
"""
from flask import jsonify

SOURCES = [
    {
        "id": "mosfilm",
        "name": "Мосфильм",
        "description": "Официальный сайт киностудии. Используйте только фильмы, для которых явно разрешён бесплатный просмотр и распространение.",
        "url": "https://www.mosfilm.ru/",
    },
    {
        "id": "culture",
        "name": "Культура.РФ — кино",
        "description": "Государственный культурный портал. Условия просмотра и повторного встраивания уточняйте на странице каждого фильма.",
        "url": "https://www.culture.ru/live/cinema/movies",
    },
    {
        "id": "archive",
        "name": "Internet Archive — Feature Films",
        "description": "Архив художественных фильмов. Публикация в архиве сама по себе не подтверждает общественное достояние или право на ретрансляцию.",
        "url": "https://archive.org/details/feature_films",
    },
    {
        "id": "wikimedia",
        "name": "Wikimedia Commons",
        "description": "Медиахранилище свободно лицензированных материалов. Проверяйте лицензию, автора и условия атрибуции каждого видео.",
        "url": "https://commons.wikimedia.org/wiki/Category:Films",
    },
]

NOTICE = (
    "Это площадки для поиска, а не список автоматически разрешённых фильмов. "
    "Для каждой позиции отдельно подтвердите правообладателя, территорию, "
    "бесплатность и разрешение на встраивание/совместный показ. "
    "Если встраивание не разрешено, открывайте официальный источник отдельно."
)


def register_source_routes(app, require_user):
    @app.get("/api/sources")
    def list_sources():
        user, error = require_user()
        if error:
            return error
        return jsonify({"sources": SOURCES, "notice": NOTICE})
