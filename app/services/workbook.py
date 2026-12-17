from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.clubs import LANGUAGES

MAX_BYTES = 5 * 1024 * 1024
PROMPTS = {
    "language": "введи язык клуба — EN, FR, DE, ES или ZH",
    "topic": "пришли тему встречи (до 100 символов)",
    "description": "пришли описание встречи (до 500 символов)",
    "starts_at": "введи дату, время и часовой пояс, например 25.12.2026 19:00 Europe/Moscow",
    "levels": "укажи уровни через запятую, например a2, b1",
    "price": "введи цену в рублях, например 850 или 850,50",
    "capacity": "введи число мест или — для записи без ограничения",
    "photo": "пришли фото клуба как фотографию",
    "workbook": "пришли тетрадку текстом или документом до 5 МБ",
    "meeting_url": "пришли ссылку на встречу (https://)",
}


def parse_date(value):
    try:
        date, time, zone = value.split()
        local = datetime.strptime(f"{date} {time}", "%d.%m.%Y %H:%M")
        tz = ZoneInfo(zone)
        start = local.replace(tzinfo=tz)
        if start.utcoffset() != start.replace(fold=1).utcoffset() or start <= datetime.now(UTC):
            raise ValueError
        return start.astimezone(UTC), zone
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("проверь дату в будущем и часовой пояс") from None


def parse_step(field, message, data):
    value = (message.text or "").strip()
    if field == "photo":
        if not message.photo:
            raise ValueError(PROMPTS[field])
        return {"photo": message.photo[-1].file_id}
    if field == "workbook":
        doc = message.document
        if doc and (doc.file_size is None or doc.file_size > MAX_BYTES):
            raise ValueError(PROMPTS[field])
        if not doc and not 0 < len(value) <= 3500:
            raise ValueError(PROMPTS[field])
        return {
            "workbook": doc.file_id if doc else value,
            "workbook_kind": "document" if doc else "text",
        }
    if not value:
        raise ValueError(PROMPTS[field])
    if field == "language":
        value = value.upper()
        if value not in LANGUAGES:
            raise ValueError(PROMPTS[field])
    elif field == "starts_at":
        start, zone = parse_date(value)
        return {"starts_at": start.isoformat(), "timezone": zone}
    elif field == "price":
        try:
            amount = Decimal(value.replace(",", ".")) * 100
            if not amount.is_finite() or not 1 <= amount <= 2147483647 or amount != int(amount):
                raise ValueError(PROMPTS[field])
            value = int(amount)
        except (InvalidOperation, OverflowError):
            raise ValueError(PROMPTS[field]) from None
    elif field == "capacity":
        if value in ("-", "—"):
            value = None
        elif value.isdecimal() and len(value) <= 9 and int(value) > 0:
            value = int(value)
        else:
            raise ValueError(PROMPTS[field])
    elif field == "meeting_url":
        link = urlsplit(value)
        if (
            any(value in data[name] for name in ("topic", "description", "levels"))
            or link.scheme != "https"
            or not link.hostname
            or len(value) > 1000
            or any(c.isspace() for c in value)
        ):
            raise ValueError(PROMPTS[field])
    elif len(value) > {"topic": 100, "description": 500, "levels": 60}[field]:
        raise ValueError(PROMPTS[field])
    return {field: value}
