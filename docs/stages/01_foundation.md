# Этап 01. Фундамент

Оценка: 6–8 ч. Предыдущий этап должен быть принят пользователем.

## Реализация и проверки

Создай модульный монолит Python 3.12, aiogram 3, SQLAlchemy async, asyncpg, Alembic, RedisStorage, APScheduler (зафиксируй совместимую версию), Pydantic Settings, pytest, Ruff. Docker Compose: bot, postgres, redis; healthchecks, volumes, закрытые порты, graceful shutdown, миграции отдельным шагом. .env.example с BOT_TOKEN, ADMIN_IDS, POSTGRES_*, REDIS_URL, DEFAULT_TIMEZONE, SUPPORT_USERNAME, OPENAI_API_KEY, TTS_PROVIDER, ELEVENLABS_API_KEY, YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY, BASE_URL. Внешние ключи кроме токена необязательны. Не перезаписывай .env.
Создай users, subscriptions, user_languages, user_settings, app_settings, admin_logs, notification_jobs. Регистрация /start атомарно создаёт профиль, FREE и настройки; повторный вход обновляет имя, username, активность без сброса данных. Не требуй настройки языка для клубов. Главное Reply-меню 2×2 по §5 ТЗ, команды /start /club /study /cabinet /settings /support /cancel; /admin только для ADMIN_IDS. Кабинет показывает реальные ID, имя, дату регистрации, тариф; строго две inline-кнопки поддержки и подписки. Разделы будущих этапов обозначь заглушками. Админка: защищённое меню, реальное число пользователей, поиск ID. Middleware: DB session, user, throttling, безопасные логи; проверка прав каждого callback. Планировщик: устойчивые задания из БД, блокировка, retry, восстановление после рестарта; тестовая задача. Не реализуй платежи или ИИ.
Проверки: миграция upgrade/downgrade на отдельной БД; конкурентный /start, сохранение PRO при повторном входе, запрет admin callback, меню, восстановление фоновой задачи, запуск без внешних ключей. Ручная проверка всех кнопок и команд.

## Сдача
Обнови PROGRESS.md, DATABASE.md, DECISIONS.md и README.md по факту. Запусти pytest, Ruff, миграции и доступные smoke tests. Перечисли изменённые файлы, команды, результаты, ручные проверки и блокеры. Не переходи дальше без подтверждения.
