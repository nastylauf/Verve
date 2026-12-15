# Verve

Telegram-бот разговорных клубов и языковых занятий. На этапе 01 доступны регистрация, главное меню, личный кабинет, контакт поддержки, админ-панель и планировщик.

## Запуск в Docker Desktop

Откройте PowerShell в `D:\Verve`. Включите Docker Desktop. Для этого рабочего дерева локальный `.env` уже создан. Если файла нет в новой копии, скопируйте `.env.example` и заполните `BOT_TOKEN` и `ADMIN_IDS` (JSON-массив Telegram ID, например `[123456]`). Ключи OpenAI, TTS и ЮKassa можно оставить пустыми.

```powershell
docker compose -p verve-foundation up -d --wait postgres redis
docker compose -p verve-foundation build bot webhook
docker compose -p verve-foundation run --rm bot alembic upgrade head
docker compose -p verve-foundation up -d --wait bot webhook
docker compose -p verve-foundation logs -f bot
```

Запускайте один polling-процесс на токен. Для polling нужен доступ к `api.telegram.org:443` и свободный токен без активного webhook. Статус `healthy` означает, что контейнер подключается к PostgreSQL, видит миграцию и получает ответ Redis. Доступность Telegram проверяйте командой `/start` в чате.

```powershell
docker compose -p verve-foundation down
```

Данные в именованных томах сохраняются при этой остановке.

## Ручная проверка в Telegram

1. Отправьте `/start`. Внизу должна появиться постоянная клавиатура 2×2. Нажмите все четыре кнопки. Клубы открывают выбор языка. Бесплатные материалы и занятия показывают сообщения о подготовке разделов.
2. Отправьте `/cabinet` и сравните карточку с личным кабинетом из меню. Проверьте имя, ID, дату регистрации и FREE. Проверьте обе кнопки в одном ряду. Поддержка открывает менеджера, подписка открывает меню покупки и, если доступен, триал.
3. Повторите `/start` после изменения имени в Telegram. В кабинете обновится имя и сохранится дата регистрации.
4. Проверьте `/club`, `/study`, `/settings`, `/support`, `/cancel`. Для клуба язык профиля можно оставить ненастроенным.
5. С учётной записи администратора отправьте `/start`, затем выберите `/admin` в списке команд. Нажмите «число пользователей» и «найти по ID». Найдите зарегистрированный аккаунт, проверьте ответ на неизвестный ID и отмените повторный поиск через `/cancel`. С аккаунта вне `ADMIN_IDS` проверьте ответ «доступ закрыт».
6. Проверьте фоновую задачу. Команда запишет задание в БД. В логах бота через несколько секунд появится `scheduler smoke job completed`.

```powershell
docker compose -p verve-foundation exec bot python -m app.job_smoke
docker compose -p verve-foundation logs --tail 30 bot
```

Для ручной проверки восстановления остановите контейнер `bot`, поставьте задание командой `docker compose -p verve-foundation run --rm bot python -m app.job_smoke`, затем запустите `bot` снова и проверьте логи.

## Локальные тесты

В командах ниже `python` должен указывать на Python 3.12. Тестовые контейнеры привязаны к loopback, используют отдельную БД `verve_test` и отдельный Redis.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\ruff check
.\.venv\Scripts\ruff format --check

docker run --name verve-foundation-test-db --rm -d -e POSTGRES_USER=verve -e POSTGRES_PASSWORD=verve-test -e POSTGRES_DB=verve_test -p 127.0.0.1:55439:5432 postgres:17-alpine
docker run --name verve-foundation-test-redis --rm -d -p 127.0.0.1:56399:6379 redis:7-alpine
docker exec verve-foundation-test-db pg_isready -h 127.0.0.1 -U verve -d verve_test

$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55439'
$env:POSTGRES_DB='verve_test'
$env:POSTGRES_USER='verve'
$env:POSTGRES_PASSWORD='verve-test'
$env:VERVE_TEST_REDIS_URL='redis://127.0.0.1:56399/0'
$env:REDIS_URL=$env:VERVE_TEST_REDIS_URL

.\.venv\Scripts\python -m alembic upgrade head
.\.venv\Scripts\python -m alembic downgrade base
.\.venv\Scripts\python -m alembic upgrade head
.\.venv\Scripts\python -m alembic check
.\.venv\Scripts\python -m app.health
.\.venv\Scripts\python -m pytest -q

docker stop verve-foundation-test-db verve-foundation-test-redis
'POSTGRES_HOST','POSTGRES_PORT','POSTGRES_DB','POSTGRES_USER','POSTGRES_PASSWORD','VERVE_TEST_REDIS_URL','REDIS_URL' | ForEach-Object { Remove-Item "Env:$_" }
```

Если PostgreSQL ещё запускается, повторите `pg_isready` перед миграцией. Откат начальной миграции разрешён для пустых таблиц. Полный тестовый прогон использует подмену Telegram API. Без настроек для тестовой БД и Redis часть тестов пропускается. Фактические результаты проверок указаны в [PROGRESS.md](PROGRESS.md).


## Этап 02. Подписки

После обновления запустите в PowerShell из корня проекта:

```powershell
docker compose -p verve-foundation build bot webhook
docker compose -p verve-foundation run --rm bot alembic upgrade head
docker compose -p verve-foundation up -d --wait bot webhook
```

В кабинете откройте подписку. Триал активируется отдельной кнопкой один раз на 96 часов. Покупатель пишет владелице @ryuwork. После подтверждения оплаты администратор находит пользователя по Telegram ID или однозначному @username и вручную выдаёт PRO на 30 дней. Для ручной выдачи откройте /admin, найдите пользователя по Telegram ID или @username и нажмите «подключить полный тариф на 30 дней». Проверьте обновлённый срок в кабинете получателя. Вопросы по платежам принимает /paysupport.
Чтобы отключить подписку, найдите пользователя через /admin и нажмите «отключить полный тариф» в карточке активного PRO. Доступ сразу переключится на FREE, а бот поставит уведомление пользователю в очередь.


## Этап 03. Разговорные клубы

1. В /admin выберите «клубы» → «создать встречу». Заполните язык, тему, описание, дату с часовым поясом (например, 25.12.2026 19:00 Europe/Moscow), уровни, цену в рублях и число мест. Для неограниченной вместимости введите дефис.
2. Отправьте фотографию, затем тетрадку текстом до 3500 символов либо файлом до 5 МБ. Для PDF и UTF-8 текста при наличии OPENAI_API_KEY доступна подсказка. Проверьте её и отправьте + либо введите пять строк вида «слово – объяснение – перевод». Добавьте HTTPS-ссылку на встречу и проверьте предпросмотр перед публикацией.
3. Откройте /club. Выберите язык и проверьте ближайшие семь дней. При пустом расписании нажмите кнопку листа ожидания дважды. Для проверки переноса и отмены используйте раздел «клубы» в /admin.
4. Для проверки оплаты на отдельном тестовом магазине задайте YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY и BASE_URL (внешний HTTPS-адрес без завершающего пути) в .env. Пересоздайте сервисы bot и webhook через Compose. Проксируйте /clubs/webhook и /clubs/return по HTTPS на 127.0.0.1:18083. В ЮKassa зарегистрируйте POST /clubs/webhook для payment.succeeded, payment.canceled и refund.succeeded. GET /clubs/return лишь возвращает подсказку покупателю.
5. На тестовой встрече проверьте повторное открытие оплаты, получение одной тетрадки после подтверждения и напоминание со ссылкой за 15 минут. Создайте встречу менее чем за 15 минут до начала для проверки немедленного напоминания. Заказы с payments.status = 'review' требуют ручной сверки. Для возврата используйте кабинет магазина. Проверьте получение события возврата и прекращение выдачи материалов.
6. Для сверки спорных случаев в PostgreSQL выполните запросы:

```sql
SELECT provider_id, order_id, details FROM payments WHERE status='review';
SELECT id, dedupe_key, status FROM notification_jobs
WHERE type='club' AND (status='failed' OR payload->>'delivery'='uncertain');
```

До приёма реальных платежей согласуйте с магазином фискализацию, договор и возвраты. Без настроек ЮKassa расписание и лист ожидания доступны, при попытке оплаты бот направляет в поддержку.


