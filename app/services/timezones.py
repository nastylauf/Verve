from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

REGIONS = {
    "россия": {
        "Europe/Moscow": "москва",
        "Europe/Kaliningrad": "калининград",
        "Europe/Samara": "самара",
        "Asia/Yekaterinburg": "екатеринбург",
        "Asia/Omsk": "омск",
        "Asia/Novosibirsk": "новосибирск",
        "Asia/Irkutsk": "иркутск",
        "Asia/Yakutsk": "якутск",
        "Asia/Vladivostok": "владивосток",
        "Asia/Magadan": "магадан",
        "Asia/Kamchatka": "камчатка",
    },
    "другие страны": {
        "Europe/Minsk": "минск",
        "Asia/Almaty": "алматы",
        "Asia/Tbilisi": "тбилиси",
        "Asia/Yerevan": "ереван",
        "Asia/Tashkent": "ташкент",
        "Asia/Dubai": "дубай",
        "Europe/Istanbul": "стамбул",
        "Europe/Berlin": "берлин",
        "Europe/Paris": "париж",
        "Europe/London": "лондон",
        "Asia/Bangkok": "бангкок",
        "Asia/Shanghai": "шанхай",
        "America/New_York": "нью-йорк",
        "America/Los_Angeles": "лос-анджелес",
    },
}
CITIES = {k: v for group in REGIONS.values() for k, v in group.items()}


def city(zone):
    return CITIES.get(zone, zone.rsplit("/", 1)[-1].replace("_", " "))


def local_label(zone):
    return f"{city(zone)} · {datetime.now(ZoneInfo(zone)):%H:%M}"


@lru_cache(maxsize=1)
def zones():
    return frozenset(available_timezones())


def find_cities(value):
    query = value.casefold().replace(" ", "_")
    matches = sorted(
        z
        for z in zones()
        if "/" in z
        and (z.rsplit("/", 1)[-1].casefold() == query or city(z).casefold() == value.casefold())
    )
    if not matches:
        raise ValueError("город не найден. выбери ближайший город в своём часовом поясе")
    return matches


def parse_schedule(value, default_zone):
    parts = value.split()
    if len(parts) not in (1, 2):
        raise ValueError("пришли время, например 09:00")
    zone = parts[1] if len(parts) == 2 else default_zone
    clock = parts[0]
    if len(clock) == 4 and clock[1] == ":":
        clock = "0" + clock
    return clock, zone
