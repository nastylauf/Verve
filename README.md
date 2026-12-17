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
2. Отправьте фотографию, затем тетрадку текстом до 3500 символов либо файлом до 5 МБ. Добавьте HTTPS-ссылку на встречу и проверьте предпросмотр перед публикацией.
3. Откройте /club. Выберите язык и проверьте ближайшие семь дней. При пустом расписании нажмите кнопку листа ожидания дважды. Для проверки переноса и отмены используйте раздел «клубы» в /admin.
4. Для проверки оплаты на отдельном тестовом магазине задайте YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY и BASE_URL (внешний HTTPS-адрес без завершающего пути) в .env. Пересоздайте сервисы bot и webhook через Compose. Проксируйте /clubs/webhook и /clubs/return по HTTPS на 127.0.0.1:18083. В ЮKassa зарегистрируйте POST /clubs/webhook для payment.succeeded, payment.canceled и refund.succeeded. GET /clubs/return лишь возвращает подсказку покупателю.
5. На тестовой встрече проверьте повторное открытие оплаты, получение одной тетрадки после подтверждения и напоминание со ссылкой без подборки слов за 15 минут. Создайте встречу менее чем за 15 минут до начала для проверки немедленного напоминания. Заказы с payments.status = 'review' требуют ручной сверки. Для возврата используйте кабинет магазина. Проверьте получение события возврата и прекращение выдачи материалов.
6. Для сверки спорных случаев в PostgreSQL выполните запросы:

```sql
SELECT provider_id, order_id, details FROM payments WHERE status='review';
SELECT id, dedupe_key, status FROM notification_jobs
WHERE type='club' AND (status='failed' OR payload->>'delivery'='uncertain');
```

До приёма реальных платежей согласуйте с магазином фискализацию, договор и возвраты. Без настроек ЮKassa расписание и лист ожидания доступны, при попытке оплаты бот направляет в поддержку.

## Этап 04 · проверка через Telegram

Для проверки с демонстрационными статьями используйте отдельный тестовый токен и проект verve04-demo. В новом окне PowerShell из D:\Verve задайте TEST_DB_PASSWORD один раз для этого стенда и сохраните его в локальном менеджере секретов для последующих запусков. Введите DEMO_BOT_TOKEN только для выделенного бота без другого polling-процесса. Не используйте основной токен. Команды сохраняют тома и не передают ключи платных API в demo.

```powershell
$env:TEST_DB_PASSWORD = [System.Net.NetworkCredential]::new('',(Read-Host 'Пароль demo-БД' -AsSecureString)).Password
$env:DEMO_BOT_TOKEN = [System.Net.NetworkCredential]::new('',(Read-Host 'Токен demo-бота' -AsSecureString)).Password
$env:TEST_PG_PORT='55448'
$env:TEST_REDIS_PORT='56448'
docker compose -p verve04-demo -f compose.test.yaml up -d --wait postgres redis
docker compose -p verve04-demo -f compose.test.yaml build demo
docker compose -p verve04-demo -f compose.test.yaml run --rm demo alembic upgrade head
docker compose -p verve04-demo -f compose.test.yaml up -d demo
docker compose -p verve04-demo -f compose.test.yaml ps
```

1. В личном чате отправьте /start и /study. На первом экране сравните тарифы и проверьте две кнопки. Выберите бесплатный тариф, английский, b1. Введите сначала `25:00 Europe/Moscow`, затем время через две минуты по Москве в формате `ЧЧ:ММ Europe/Moscow`. Ожидаются ошибка ввода и затем подтверждение с меню 2×2. Время в прошлом запускает ближайший цикл планировщика в тот же день.
2. Дождитесь сообщения «твои задания на сегодня». Проверьте одну статью без PRO-аудио. Повторите /start и убедитесь, что профиль сохранён. Откройте статью дважды. Текст с пометкой [демо] и жирными словами совпадает. На втором FREE-аккаунте с теми же датой, языком и уровнем доступна общая статья. Демо фиксировано, изоляцию ключей проверяют тесты БД.
3. Подождите 3 секунды после генерации. Нажмите «✍️ ответить на задание», напишите ответ одним сообщением. Проверьте фидбек и ✅ в навигаторе. Свайпом ответьте на исходную статью ещё раз. Ожидается ранее сохранённый результат. Ответ на постороннее сообщение не засчитывается. В другой день старая кнопка недоступна.
4. Откройте /settings, попробуйте изменить язык в тот же день. Сохранение блокируется. Повторите после локальной полуночи. Для смены только времени сохраните тот же язык и те же интересы. /cancel прерывает ввод.
5. На новом тестовом аккаунте откройте /study → полный тариф. Проверьте ссылку на @ryuwork без отправки сообщения. Активируйте одноразовый триал и проверьте /cabinet. Выберите первый язык и уровень, отметьте темы на страницах 1 и 3. С двумя темами «готово» не проходит, с тремя проходит. Выберите вторым китайский, hsk 2 и микс. Сохраните время. Убедитесь, что третьего языка нет. В течение семи дней попытка сохранить другие темы отклоняется.
6. В PRO-навигаторе откройте обе статьи с интервалом более трёх секунд. Проверьте тоны пиньиня и заглушку аудио. Ответьте через Reply на первую статью после открытия второй. Галочка должна появиться у первого языка. Через /study вернитесь к заданиям дня.
7. Для ручной проверки паузы нужен PRO дольше пяти дней, например существующая ручная выдача на отдельном стенде с администратором. Не открывайте задания пять дней подряд. На шестой день проверьте кнопку возобновления и возврат навигатора. В стандартном demo без админа 96 часов триала недостаточно. Автотест использует пять подготовленных записей.
8. Для проверки отключения выполните `docker compose -p verve04-demo -f compose.test.yaml exec -T redis redis-cli -n 1 SET verve:ai:off 1 EX 60`. Откройте ещё не созданное задание. В течение минуты новая генерация недоступна, кэш и /cabinet продолжают работать. После минуты повторите. В конце выполните `docker compose -p verve04-demo -f compose.test.yaml stop`.

### Подключение OpenAI

В рабочем .env оставьте APP_ENV=production, AI_MOCK=false и AI_ENABLED=true. Введите OPENAI_API_KEY и доступную AI_MODEL с Chat Completions, поддержкой строгой JSON Schema и max_completion_tokens. Укажите AI_INPUT_PRICE и AI_OUTPUT_PRICE в миллионных долях USD за миллион соответствующих токенов. AI_DAILY_BUDGET задаётся в миллионных долях USD за день UTC. Для пересчёта умножайте сумму в долларах на 1 000 000. Согласуйте сумму до включения. Все три параметра по умолчанию нулевые и закрывают реальные вызовы. Резерв одной попытки равен округлённой вверх сумме произведений токенных лимитов и цен, делённой на миллион. При отсутствии ключа генерация закрыта только в тренажёре.

После обновления кода примените миграции по инструкции запуска в начале файла. При последующей смене только ключа и параметров достаточно `docker compose -p verve-foundation up -d --no-deps --force-recreate bot`. Для экстренной остановки новых вызовов в основной Redis DB 0 используйте `docker compose -p verve-foundation exec -T redis redis-cli SET verve:ai:off 1`. Для снятия блокировки удалите только этот флаг командой `docker compose -p verve-foundation exec -T redis redis-cli DEL verve:ai:off`. Уже отправленный запрос может завершиться. Для постоянного отключения задайте AI_ENABLED=false и пересоздайте bot.

До коммерческого запуска отдельно проверьте качество i+1, C2/HSK6, пиньинь, длительность чтения, Anti-Pedant и соответствие фактического расхода статистике провайдера. Проверки магазина описаны в разделе клубов. Подключение ElevenLabs относится к этапу 05.

### Повтор автоматических тестов

Используйте отдельное окно PowerShell и отдельный проект verve04-test. Используйте TEST_DB_PASSWORD своего изолированного PostgreSQL. При первом запуске задайте собственный пароль. Не запускайте demo на этой базе.

```powershell
$env:TEST_DB_PASSWORD = [System.Net.NetworkCredential]::new('',(Read-Host 'Пароль тестовой БД' -AsSecureString)).Password
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55447'
$env:POSTGRES_DB='verve_test'
$env:POSTGRES_USER='verve'
$env:POSTGRES_PASSWORD=$env:TEST_DB_PASSWORD
$env:VERVE_TEST_REDIS_URL='redis://127.0.0.1:56447/0'
$env:REDIS_URL=$env:VERVE_TEST_REDIS_URL
docker compose -f compose.test.yaml up -d --wait postgres redis
.venv/Scripts/python -m alembic upgrade head
.venv/Scripts/python -m alembic check
.venv/Scripts/python -m pytest -q -p no:cacheprovider
.venv/Scripts/ruff check
.venv/Scripts/ruff format --check app migrations tests
docker compose -f compose.test.yaml stop
```

Перед запуском обновлённых клубов примените миграции до 0005 включительно. OPENAI_API_KEY и доступ к ИИ для клубов не нужны. После тетрадки бот сразу запрашивает ссылку.
