# База данных Verve

## Реализовано на этапе 01

Миграция `0001_foundation` создаёт семь таблиц в PostgreSQL. Идентификаторы Telegram хранятся как `BIGINT`, моменты времени как `TIMESTAMPTZ`, время рассылки как локальное `TIME`.

| Таблица | Поля и ограничения |
|---|---|
| `users` | `id` PK, `telegram_id` unique, `name`, `username`, `timezone`, `created_at`, `last_active_at` |
| `subscriptions` | `user_id` PK/FK, `plan` FREE/PRO, `source`, `status`, `starts_at`, nullable `expires_at` после начала периода |
| `user_languages` | `id` PK, `user_id` FK, уникальная пара пользователь–язык, EN/FR/DE/ES/ZH, `level` 1–6, `active` |
| `user_settings` | `user_id` PK/FK, nullable `notification_time`, `enabled` (по умолчанию false) |
| `app_settings` | `key` PK, `value` JSONB, `updated_at` |
| `admin_logs` | `id` PK, индекс по `actor` (Telegram ID), `action`, nullable `target`, `details` JSONB, `created_at` |
| `notification_jobs` | `id` PK, `type`, `payload` JSONB, `scheduled_at`, `status`, `attempts`, `lease_until`, `lease_token`, уникальный `dedupe_key`. Индексы по статусу и сроку запуска или аренды |

Регистрация выполняет upsert профиля и вставляет FREE и настройки в той же транзакции. При конфликте ключа подписка и настройки сохраняются. Миграция в `base` блокирует таблицы и отменяет откат при наличии данных.

## План следующих этапов
Все таблицы с PK, FK, индексами по запросам, UTC timestamps; Telegram ID BIGINT. Уточнять фактические поля после миграций.
| Этап | Таблицы и ключевые ограничения |
|---|---|
| 2 | trial_claimed_at в users; usage_counters(unique user/feature/period); subscription history |
| 3 | club_slots(language, time, capacity, price, workbook, meeting_url, status); bookings(slot,user,order,reserved_until,status); waitlist(unique user/language); outbox(dedupe_key, payload, status) |
| 4 | user_topics(user,language,topic); daily_content(scope,date,language,level,owner,JSONB, unique scope key); user_tasks(user,content,status); task_messages(chat_id,message_id unique pair); user_analytics_logs(user,language,task,category,status,JSONB) |
| 5 | user_vocabulary(user,language,normalized_word,meaning,translation,example,pinyin,source,next_review_at,known_count); audio_cache(unique text/language/voice/version,file_id) |
| 6 | flashcard_sessions, flashcard_queue, exercises, attempts; уникальные ключи выдачи/оценки |
| 7 | dialog_sessions, dialog_messages, error practice progress |
| 8 | streak_days(unique user/local_date); streak_state(user unique); monthly_freezes(unique user/month); promo_codes(unique code, user, threshold, status, reservation) |
| 9 | free_materials, broadcasts, broadcast_recipients(unique broadcast/user) |
Не создавать все таблицы заранее. Не использовать create_all в production. Alembic upgrade/downgrade проверять на отдельной БД. Деньги, лимиты, места и промокоды защищать транзакциями и уникальными ограничениями. Не удалять историю при downgrade.

## Ручная подписка
Уникальный operation_id для ручной выдачи, source=manual, аудит администратора, UTC expires_at. Уникальный dedupe_key уведомления об окончании по периоду; при продлении старое задание отменяется.


## Миграция 0002

Одноразовый триал отмечается в users.trial_claimed_at. subscription_history хранит уникальную операцию выдачи, источник, время выдачи, границы периода. usage_counters использует составной ключ пользователя, функции и начала локального месяца. Срок и источник текущего доступа находятся в subscriptions. Уведомления используют существующую очередь notification_jobs.

## Миграция 0003

club_slots содержит расписание, цену в копейках, вместимость, материалы и закрытую ссылку. waitlist уникален по пользователю и языку. bookings хранит срок резерва и статус. orders использует UUID бронирования как первичный ключ и фиксирует сумму в RUB. payments связывает идентификатор ЮKassa с единственным заказом. В notification_jobs хранятся задания типа club и уникальный ключ каждой доставки. Откат возможен при пустых таблицах клубов.

## План учёта ресурсов

В этапе 04 предусмотреть миграции для устойчивого учёта оценочного и фактического расхода, резервирования бюджета и дедупликации генераций. Этап 05 расширяет учёт на озвучку. Текущая проверенная ревизия этапа 03 — 0003.

