"""Official source directory for G4films.

This registry lists discovery pages, not guaranteed playable streams.
Rights and embedding permissions must be checked per individual title.
"""
from flask import jsonify

SOURCES = [
    {
        "id": "mosfilm",
        "name": "Мосфильм",
        "description": "Официальный сайт киностудии. Используйте только те фильмы и публикации, для которых студия явно разрешает бесплатный просмотр и распространение.",
        "url": "https://www.mosfilm.ru/",
        "kind": "rightsholder",
        "playback": "official_page",
        "region_note": "Доступность в России проверяется при добавлении фильма."
    },
    {
        "id": "culture",
        "name": "Культура.РФ — кино",
        "description": "Государственный культурный портал с подборками кино. Условия просмотра и повторного встраивания уточняются на странице каждого фильма.",
        "url": "https://www.culture.ru/live/cinema/movies",
        "kind": "cultural_catalog",
        "playback": "official_page",
        "region_note": "Доступность в России проверяется при добавлении фильма."
    },
    {
        "id": "archive",
        "name": "Internet Archive — Feature Films",
        "description": "Архив художественных фильмов. Публикация в архиве сама по себе не подтверждает общественное достояние или право на повторную трансляцию: проверяйте лицензию конкретной записи.",
        "url": "https://archive.org/details/feature_films",
        "kind": "archive",
        "playback": "item_page_after_rights_review",
        "region_note": "Проверяйте доступность и лицензию каждого объекта."
    },
    {
        "id": "wikimedia",
        "name": "Wikimedia Commons",
        "description": "Медиахранилище свободно лицензированных и общественно-доступных материалов. Проверяйте лицензию, автора и условия атрибуции каждого видео.",
        "url": "https://commons.wikimedia.org/wiki/Category:Films",
        "kind": "open_media",
        "playback": "file_page_after_license_review",
        "region_note": "Проверяйте доступность и лицензию каждого файла."
    }
]

NOTICE = (
    "Это каталог площадок для поиска, а не список автоматически разрешённых "
    "фильмов. Для каждой позиции отдельно подтвердите правообладателя, "
    "территорию, бесплатность и разрешение на встраивание/совместный показ. "
    "Если встраивание не разрешено, открывайте официальный источник отдельно."
)


def register_source_routes(app, require_user):
    @app.get("/api/sources")
    def list_sources():
        user, error = require_user()
        if error:
            return error
        return jsonify({
            "sources": SOURCES,
            "notice": NOTICE
        })
