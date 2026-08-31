# Чек-лист реалізації

Відповідає розділу 10 технічного завдання. Оновлюється при закритті кожної задачі,
а не перед здачею.

Кожен позначений пункт має під собою команду, якою його перевірено, або файл і адресу,
де він реалізований. Позначка без такого рядка нічого не означає: наступна людина має
могти перевірити пункт сама, не переглядаючи весь проєкт.

Стан перевірки: 31.08.2026, гілка `feature/readme-and-checklist`, 988 тестів,
покриття 99.22%.

## Обов'язкові пункти

- [x] Проєкт запускається командою `docker compose up` на чистій системі

  Перевірено на порожньому стані: `docker compose down -v` (тому томи з базою та MinIO
  видалено), потім `docker compose up -d --build`. Усі сім сервісів піднялися,
  `docker compose ps` показує `healthy` для `db`, `redis`, `minio`, `mailpit`, `web`,
  `worker`. Лог `docker compose logs web` показує 95 застосованих міграцій та
  скомпільовані каталоги `uk` і `ru`. Далі:
  `curl -o /dev/null -w "%{http_code}" http://localhost:8000/uk/` — 200,
  `/admin/` — 302 на `/admin/login/`, звідки 200,
  `/api/docs/` — 200, `/api/schema/` — 200.
  Три групи персоналу створює міграція `core.0003_staff_roles`; після старту
  `Group.objects.order_by("name")` дає Catalogue (20 дозволів), Support (11),
  Warehouse (9). Жодного ручного кроку між `git clone` і працездатним магазином немає:
  Compose читає `.env.example` як запасний файл.

- [x] Використовується PostgreSQL

  `docker-compose.yml` — сервіс `db` на `postgres:17-alpine`;
  `src/config/settings/base.py` — `DATABASES = {"default": env.db("DATABASE_URL")}`,
  драйвер psycopg 3. Тести теж ідуть проти PostgreSQL, а не проти SQLite:
  `pyproject.toml`, `DJANGO_SETTINGS_MODULE = "config.settings.test"`.
  Повнотекстовий пошук і `pg_trgm` роблять заміну СУБД неможливою непомітно:
  `src/catalog/migrations/0003_search_extensions.py`.

- [x] Каталог: реалізовано фільтри, пошук, пагінацію

  `src/catalog/filters.py` — `ProductFilter`: `price_min`, `price_max`, бренд,
  `in_stock`, `sort` (ціна, популярність, новизна). Категорія має власну адресу
  `/category/<slug>/`, а не поле фільтра, і звужує вибірку до гілки дерева до того, як
  фільтр її отримає.
  `src/catalog/views.py` — `ProductListView.paginate_by`, `SearchResultsView`.
  Перевірено на живому стенді після `seed_catalog` (200 товарів):
  `/uk/products/?page=2`, `/uk/products/?price_min=500&price_max=2000`,
  `/uk/products/?sort=price`, `/uk/products/?in_stock=true`,
  `/uk/category/spinning-rods/`, `/uk/search/?q=спін` — усі 200.
  Тести: `pytest src/catalog/tests/test_catalog_listing.py src/catalog/tests/test_search.py
  src/catalog/tests/test_search_view.py`.

- [x] Сторінка товару: є деталі, відгуки, кнопка додавання в кошик

  `src/catalog/views.py:ProductDetailView`, шаблон
  `src/templates/catalog/product_detail.html`.
  `curl http://localhost:8000/uk/product/carp-zoom-method-feeder/` повертає сторінку з
  описом, галереєю, блоком відгуків і кнопкою додавання.
  Відгук можна залишити лише після доставленого замовлення на цей товар:
  `src/reviews/services.py:can_review` і `NotEligible`.
  Тести: `pytest src/catalog/tests/test_product_detail.py src/reviews/tests/`.

- [x] Кошик: можна керувати вмістом, розраховується сума, є перевірка залишків

  `src/cart/services.py` — додавання, зміна кількості, видалення;
  `src/cart/selectors.py:get_cart_contents` рахує суму в `Decimal` через
  `core.money.Money`.
  Перевірка залишків показана на живому стенді: `POST /api/cart/` з
  `{"sku": ..., "quantity": 100000}` повертає 409
  `{"code": "insufficient_stock", "detail": "only 8 available", "available": 8}`.
  Тести: `pytest src/cart/tests/`.

- [x] Оформлення замовлення: створюється замовлення, надсилається email, є валідація

  `src/orders/services.py:place_order` — резервування залишків під
  `select_for_update()` в одній транзакції зі створенням замовлення.
  Перевірено наскрізно на живому стенді: `POST /api/orders/` створив замовлення
  WVNGP-VHSRX (201), після чого Mailpit (`http://localhost:8025/api/v1/messages`)
  показав два листи — «Замовлення WVNGP-VHSRX отримано» покупцеві та
  «Нове замовлення WVNGP-VHSRX» адміністратору. Листи йдуть через таблицю outbox у тій
  самій транзакції (ADR 0004), а не напряму з в'юшки.
  Валідація: форма `src/orders/forms.py`, серіалізатор `src/orders/api/serializers.py`;
  без заголовка `Idempotency-Key` створення замовлення відхиляється (400
  `idempotency_key_required`).
  Тести: `pytest src/orders/tests/`.

- [x] Особистий кабінет: працює реєстрація, вхід, історія замовлень, редагування профілю

  Перевірено сесійним входом на живому стенді (`/uk/account/login/`), далі 200 на
  `/uk/account/`, `/uk/account/orders/`, `/uk/account/profile/`,
  `/uk/account/addresses/`, `/uk/account/password/change/`. Для неавторизованого ті самі
  адреси дають 302 на форму входу.
  Код: `src/users/views.py`, `src/users/forms.py`, `src/users/services.py`.
  Тести: `pytest src/users/tests/`.

- [x] REST API: працює авторизація через JWT, є документація, налаштовані права доступу

  Перевірено наскрізно: `POST /api/users/register/` — 201;
  `POST /api/users/login/` — 200 з парою `access`/`refresh`;
  `GET /api/orders/` без токена — 401, з токеном — 200;
  `POST /api/users/refresh/` — 200 з новою парою, той самий refresh удруге — 401
  (ротація з чорним списком); `POST /api/users/logout/` — 200.
  Налаштування: `SIMPLE_JWT` у `src/config/settings/base.py` (access 5 хвилин,
  `ROTATE_REFRESH_TOKENS`, `BLACKLIST_AFTER_ROTATION`).
  Права: `src/orders/api/permissions.py:IsOrderOwner`, `IsAuthenticated` на кошику й
  замовленнях, `IsAuthenticatedOrReadOnly` на відгуках — кожен бачить і змінює лише
  своє.
  Тести: `pytest src/core/tests/test_api_permissions.py src/users/tests/test_api_auth.py`.

- [x] Адмін-панель: є аналітика, фільтри, зручне керування даними

  Перевірено сесійним входом персоналу: 200 на `/admin/`, `/admin/analytics/`,
  `/admin/catalog/product/`, `/admin/orders/order/`, `/admin/inventory/stockitem/`,
  `/admin/reviews/review/`, `/admin/users/user/`.
  Аналітика — `src/core/admin_site.py:ShopAdminSite.analytics_view` поверх селекторів
  `src/orders/selectors.py`: `get_analytics_summary` (виторг, кількість замовлень,
  середній чек), `list_top_products`, `list_daily_order_figures`. Усе рахується
  агрегаціями в базі, а не в Python.
  Ролі замість одного суперкористувача: `src/core/migrations/0003_staff_roles.py`.
  Тести: `pytest src/core/tests/test_admin_registry.py src/core/tests/test_admin_roles.py`
  — кожна зареєстрована модель відповідає 200 і жодна не робить запит на рядок.

- [x] Swagger/OpenAPI документація доступна і працює коректно

  `http://localhost:8000/api/docs/` — 200, заголовок сторінки «KLEV API»;
  `http://localhost:8000/api/schema/` — 200.
  Схема будується без жодного попередження:
  `docker compose exec -T web python manage.py spectacular --fail-on-warn --file /dev/null`
  — код виходу 0. Той самий виклик стоїть у CI.
  Тести: `pytest src/core/tests/test_api_schema.py`.

- [x] Код містить типізацію та докстрінги

  `uv run mypy src` — `Success: no issues found in 221 source files`, режим strict
  (`pyproject.toml`, `[tool.mypy] strict = true`).
  Правило щодо докстрінгів — розділ 5 `docs/CONVENTIONS.md`: докстрінг пишеться для
  публічного сервісу, селектора з неочевидним запитом і функції, коректність якої не
  видно з тіла, і не пишеться там, де він переказував би сигнатуру.

- [x] Лінтери проходять без критичних помилок

  `uv run ruff check src tests manage.py` — `All checks passed!`;
  `uv run ruff format --check src tests manage.py` — `224 files already formatted`.
  Жодного придушеного правила по файлах, окрім `F403`/`F405` для модулів налаштувань,
  де `import *` між середовищами навмисний.
  Замість flake8 — ruff; обґрунтування нижче.

- [x] Базові тести реалізовані та проходять успішно

  `docker compose exec -T web pytest -q` — `988 passed in 64.40s`, покриття 99.22% при
  порозі 95 (`pyproject.toml`, `fail_under = 95`).
  Покрито не лише щасливі шляхи: інваріанти складу перевіряються справжньою
  конкурентністю — `src/inventory/tests/test_reservation.py`,
  `src/orders/tests/test_checkout.py`, `src/core/tests/test_outbox.py` запускають
  справжні потоки проти справжньої бази, а не довіряють коду.

- [x] README є повним та зрозумілим

  `README.md`: що це, стек, запуск, демодані, адреси вітрини, адмінки, документації API
  та перехоплювача пошти, приклади роботи з API разом із JWT, команди перевірок,
  розкладка модулів, куди дивитися по рішення (`docs/adr/`) і два відхилення від тексту
  завдання з посиланням на ADR для кожного.

- [x] Коміти змістовні, гілки використовуються правильно

  `git log --oneline develop | wc -l` — 103 коміти, з них 35 злиття гілок
  `feature/<модуль>-<слаг>` у `develop`; `main` отримує лише релізи.
  Формат — Conventional Commits, без трейлерів: `docs/CONVENTIONS.md`, розділ 12.

- [x] Цей чек-ліст доданий до проєкту

  `docs/CHECKLIST.md`, цей файл.

## Рекомендовані покращення

- [ ] GraphQL-аналітика

  Не реалізовано, і це рішення, а не пропуск: `docs/adr/0018-graphql-analytics-is-not-
  built.md`. Ендпоінта `/graphql/` немає, жодної з бібліотек не встановлено. Кожне
  питання, яке перелічує пункт 3.9, уже відповідає звіт адмінки з тих самих селекторів
  (задача 6.2), тож схема над `orders.selectors` була б другим інтерфейсом до тих самих
  функцій без другого споживача. Пункт 3.9 дозволяє замінити GraphQL іншими
  покращеннями — заміною стали покриття тестами і CI, обидва нижче, і обидва зроблені,
  а не обіцяні.

- [x] Покриття тестами не менше 80%

  99.22% при порозі 95: `docker compose exec -T web pytest -q`, останній рядок —
  `Required test coverage of 95.0% reached. Total coverage: 99.22%`.
  Поріг стоїть біля справжнього значення навмисно (`pyproject.toml`, коментар до
  `fail_under`): поріг на дев'ятнадцять пунктів нижче реального нічого не ловить.

- [x] CI/CD: автоматичний запуск тестів, лінтерів, збірка образу

  `.github/workflows/ci.yml` визначає це так: завдання `quality` на push у `main` чи
  `develop` і на кожен pull request запускає `ruff check`, `ruff format --check`,
  `mypy`, `pytest`, `makemigrations --check` і `spectacular --fail-on-warn` проти
  PostgreSQL 17 і Redis. Завдання `image` (задача 8.1) збирає `--target runtime`,
  застосовує міграції і піднімає зібраний образ, після чого перевіряє три речі, яких
  не бачить жоден модульний тест: вітрина відповідає 200, сторінка українською, а не
  англійською, і статичний файл віддається під хешованим іменем із маніфесту, а
  окремим кроком — що контейнер без жодної змінної оточення ВІДМОВЛЯЄТЬСЯ стартувати,
  а не працює з `DEBUG=True`. Завдання `publish` (задача 8.4) збирає той самий образ і
  публікує його в `ghcr.io/klev-shop/web` з тегом за SHA коміту, лише з `main`;
  завдання `deploy` розкочує його в кластер за послідовністю з
  `deploy/base/migrate-job.yaml`, а за відсутності `secrets.KUBE_CONFIG_PRODUCTION`
  пропускає розкочення й пише причину в лог, а не падає і не мовчить.

  Репозиторій не має віддаленого `origin` (`git remote -v` порожній) і жодного разу
  ще не бачив push, тож жоден із цих запусків насправді не відбувся ні разу. Що
  встановлено: файл — валідний YAML, кожен `needs` і крок посилається на те, що
  справді існує. Що не встановлено: чи workflow проходить на GitHub Actions — це
  підтвердить лише перший реальний push у цей репозиторій.

- [x] Сучасний менеджер залежностей

  `uv` із залоченим `uv.lock`; `pyproject.toml` замість `requirements.txt`.
  У Dockerfile — `uv sync --frozen`, у CI — `astral-sh/setup-uv` і `uv sync --frozen`,
  тож локально, в образі й у CI встановлюється рівно один набір версій.

## Відхилення від тексту завдання

Кожне відхилення обґрунтоване в `docs/adr/` і повторене в README.

**Кошик зберігається в базі даних, а не у вмісті сесії.** Сесія містить лише токен
кошика, тобто кошик і далі прив'язаний до сесії, як вимагає пункт 3.3. Причина: кошик
у сесії не переживає зміну пристрою і не дозволяє повернути покупця листом. Деталі —
`docs/adr/0002-database-backed-cart.md`.

**Залишки на складі ведуться журналом рухів, а не одним числовим полем.** Пункт 3.3
вимагає перевірки залишків; проста перевірка без блокування рядка допускає продаж
останньої одиниці двічі за одночасних замовлень. Деталі —
`docs/adr/0003-stock-as-append-only-ledger.md`.

**Ціна і залишок належать варіанту товару, а не самому товару.** Розділ 4 завдання
кладе `price` і `stock` на `Product`. Котушка відрізняється розміром шпулі, волосінь —
діаметром і метражем, гачки — номером: це різні ціни й різні залишки, але один товар з
одним описом і одними фотографіями. У списку каталогу показується найнижча ціна товару,
тож поведінка, яку перевіряє чек-лист, збережена. Деталі —
`docs/adr/0009-the-variant-is-the-sellable-unit.md`.

**Email надсилається через чергу, а не синхронно під час оформлення.** Пункт 3.4
вимагає сповіщення; синхронне надсилання затримує відповідь і втрачає лист при відкаті
транзакції. Деталі — `docs/adr/0004-transactional-outbox.md`.

**Замість flake8 використовується ruff.** Пункт 6.2 допускає аналог. Ruff замінює
flake8, isort і black одним інструментом і працює значно швидше.

**Замість drf-yasg використовується drf-spectacular.** Пункт 3.8 допускає обидва;
drf-spectacular підтримує OpenAPI 3.1 і активно розвивається.

**Маніфести Kubernetes — остання стадія роботи, а не перша.** Завдання вимагає, щоб
`docker compose up` працював на чистій машині, і він працює. Дороге в горизонтальному
масштабуванні — не маніфести, а припущення про стан усередині процесу, тому застосунок
з першого коміту написаний без такого стану: сесії в Redis, медіа в об'єктному
сховищі. Деталі — `docs/adr/0007-stateless-application.md`.
