import asyncio
import re
from contextlib import suppress
from hashlib import sha256
from typing import Protocol

import aiohttp
from aiogram.types import BufferedInputFile
from redis.exceptions import RedisError
from sqlalchemy.dialects.postgresql import insert

from app.database.study import AudioCache, Content, Usage
from app.services.ai import BUSY, CHECK_LEASE, Unavailable
from app.services.study import access, decode
from app.services.vocabulary import TRANSCRIPTION, get_word, save_lesson

OFF = "озвучка временно недоступна. попробуй позже"
DEMO = {"EN": ["en-gb", "en-us"], "FR": ["fr-fr"], "ES": ["es"], "DE": ["de"], "ZH": ["cmn"]}


class TTSProvider(Protocol):
    async def speak(self, text: str, voice: str) -> bytes: ...


class ElevenLabs:
    def __init__(self, cfg):
        self.cfg = cfg

    async def speak(self, text, voice):
        async with (
            aiohttp.ClientSession() as client,
            client.post(
                "https://api.elevenlabs.io/v1/text-to-speech/" + voice,
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": self.cfg.elevenlabs_api_key.get_secret_value()},
                json={"model_id": self.cfg.tts_model, "text": text},
                allow_redirects=False,
            ) as response,
        ):
            if response.status != 200 or response.content_type != "audio/mpeg":
                raise Unavailable(BUSY if response.status == 429 else OFF)
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > 4_000_000:
                    raise Unavailable(OFF)
            return bytes(data)


async def pipe(args, data):
    p = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await p.communicate(data)
        if p.returncode:
            raise Unavailable(OFF)
        return out
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


class DemoSpeech:
    async def speak(self, text, voice):
        wav = await pipe(
            ["espeak-ng", "--stdin", "--stdout", "-s", "130", "-v", voice], text.encode()
        )
        return await pipe(["lame", "--silent", "-", "-"], wav)


class TTSService:
    def __init__(self, ai):
        self.ai = ai
        self.cfg = ai.cfg
        self.demo = self.cfg.ai_mock and self.cfg.app_env in ("demo", "test")
        self.provider: TTSProvider = DemoSpeech() if self.demo else ElevenLabs(self.cfg)

    def options(self, lang):
        c = self.cfg
        if not c.tts_enabled or not c.ai_enabled:
            raise Unavailable(OFF)
        if self.demo:
            return "espeak-ng-v1", DEMO[lang]
        voices = c.tts_voices.get(lang, [])
        if (
            c.tts_provider != "elevenlabs"
            or not c.elevenlabs_api_key
            or not c.tts_price_per_million
            or not c.ai_daily_budget
            or not voices
            or any(not re.fullmatch("[a-zA-Z0-9_-]{1,80}", v) for v in voices)
        ):
            raise Unavailable(OFF)
        return "elevenlabs:" + c.tts_model, voices

    async def generate(self, uid, text, voice, model):
        c = self.cfg

        async def run(keys, token):
            amount = 0 if self.demo else (len(text) * c.tts_price_per_million + 999999) // 1000000
            rid = await self.ai.reserve("tts", amount=amount, model=model)
            sent = False
            try:
                async with asyncio.timeout(c.tts_timeout):
                    if await self.ai.redis.exists("verve:tts:off") or not await self.ai.redis.eval(
                        CHECK_LEASE, 3, keys[2], keys[1], keys[3], token, c.tts_interval
                    ):
                        raise Unavailable(OFF)
                    sent = True
                    raw = await self.provider.speak(text, voice)
                    if len(raw) < 128 or not (
                        raw.startswith(b"ID3") or raw[0] == 255 and raw[1] & 224 == 224
                    ):
                        raise Unavailable(OFF)
            finally:
                if not sent:
                    async with self.ai.sessions.begin() as s:
                        row = await s.get(Usage, rid)
                        row.cost, row.status = 0, "cancelled"
            async with self.ai.sessions.begin() as s:
                row = await s.get(Usage, rid)
                row.characters, row.status = len(text), "received"
            return BufferedInputFile(raw, filename="verve.mp3")

        return await self.ai.controlled(uid, "tts", c.tts_interval, run)

    async def deliver(self, s, user, send, *, task=None, wid=None):
        async with s.begin():
            if task:
                if (
                    task.user_id != user.id
                    or task.kind != "audio"
                    or not await access(s, user, task.language, task.day)
                ):
                    raise ValueError("задание недоступно")
                lang = task.language
                lesson = decode((await s.get(Content, task.content)).body)
                text = lesson.text
                if lang == "ZH":
                    text = TRANSCRIPTION.sub("", text)
            else:
                word = await get_word(s, user, wid)
                lang, text = word.language, word.expression
        if not text.strip() or len(text) > (2000 if task else 120):
            raise Unavailable(OFF)
        model, voices = self.options(lang)
        voice = voices[task.day.toordinal() % len(voices)] if task else voices[0]
        bot_id = self.cfg.bot_token.get_secret_value().partition(":")[0]
        key = sha256(repr((bot_id, model, lang, voice, text)).encode()).hexdigest()
        lock = self.ai.redis.lock("verve:speech:" + key, timeout=200, blocking_timeout=2)
        try:
            if not await lock.acquire():
                raise Unavailable(BUSY)
            try:
                async with s.begin():
                    cached = await s.get(AudioCache, key)
                file = cached.file_id if cached else None
                if not file:
                    file = await self.generate(user.telegram_id, text, voice, model)
                if task:
                    async with s.begin():
                        if not await access(s, user, lang, task.day):
                            raise ValueError("тариф изменился")
                sent = await send(
                    file,
                    caption="[демо] синтетический голос"
                    if self.demo
                    else "голос создан с помощью ии",
                )
                fid = sent.voice.file_id
                async with s.begin():
                    if not cached and not isinstance(file, str):
                        await s.execute(
                            insert(AudioCache)
                            .values(key=key, file_id=fid, provider=model, voice=voice)
                            .on_conflict_do_nothing()
                        )
                    if task:
                        task.audio_id = fid
                        await save_lesson(s, task, lesson)
                return sent
            finally:
                with suppress(RedisError):
                    await lock.release()
        except RedisError:
            raise Unavailable(OFF) from None
