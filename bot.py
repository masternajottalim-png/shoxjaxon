"""Telegram musiqa bot.

- qo'shiq nomi yozilsa: topib MP3 qilib yuboradi
- video tashlansa: dumaloq video qilib beradi
- Instagram havolasi yuborilsa: videosini va undagi musiqani topib beradi
"""

import asyncio
import html
import json
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv
from shazamio import Shazam
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

NATIJALAR_SONI = 8
MAX_DAVOMIYLIK = 15 * 60  # soniya: bundan uzun videolar ko'rsatilmaydi
MAX_HAJM = 49 * 1024 * 1024  # Telegram botlar uchun chegara 50 MB
MAX_KIRUVCHI = 20 * 1024 * 1024  # bot foydalanuvchidan 20 MB gacha fayl ola oladi
INSTAGRAM = re.compile(r"https?://(?:www\.)?instagram\.com/[^\s?#]+", re.IGNORECASE)

MAX_KUTISH = 7 * 60  # soniya: bitta so'rov bundan uzoq davom etsa to'xtatiladi
BIR_KISHIGA = 3  # bitta foydalanuvchining bir vaqtdagi so'rovlari
PAPKA = Path(__file__).resolve().parent
KESH_FAYL = PAPKA / "kesh.json"

# Tarmoq javob bermasa osilib qolmaslik uchun umumiy yuklash sozlamalari
YDL_ASOS = {
    "quiet": True,
    "no_warnings": True,
    "noprogress": True,
    "socket_timeout": 15,
    "retries": 3,
    "extractor_retries": 2,
    "concurrent_fragment_downloads": 4,
}

dp = Dispatcher()
yuklash_navbati = asyncio.Semaphore(6)  # bir vaqtdagi yuklashlar
video_navbati = asyncio.Semaphore(2)  # dumaloq video protsessorni ko'p band qiladi
faol: Counter[int] = Counter()  # foydalanuvchi -> bajarilayotgan so'rovlar soni


def keshni_oqi() -> dict[str, str]:
    try:
        return json.loads(KESH_FAYL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# video_id -> Telegram file_id: yuborilgan qo'shiq qayta yuklanmaydi
kesh = keshni_oqi()


def keshga_yoz(video_id: str, file_id: str) -> None:
    kesh[video_id] = file_id
    vaqtincha = KESH_FAYL.with_suffix(".tmp")
    try:
        vaqtincha.write_text(json.dumps(kesh), encoding="utf-8")
        vaqtincha.replace(KESH_FAYL)
    except OSError:
        logging.exception("Kesh saqlanmadi")


@dp.message.outer_middleware()
@dp.callback_query.outer_middleware()
async def himoya(handler, event, data):
    """Bitta odam botni band qilib qo'ymasin va hech bir so'rov osilib qolmasin."""
    kim = event.from_user.id if event.from_user else 0
    if faol[kim] >= BIR_KISHIGA:
        await event.answer("⏳ Oldingi so'rovlaringiz tugashini kuting.")
        return None
    faol[kim] += 1
    try:
        return await asyncio.wait_for(handler(event, data), MAX_KUTISH)
    except TimeoutError:
        logging.error("So'rov vaqti tugadi")
        xabar = event.message if isinstance(event, CallbackQuery) else event
        if xabar:
            await xabar.answer("⚠️ Juda uzoq davom etdi. Qaytadan urinib ko'ring.")
    finally:
        faol[kim] -= 1
        if not faol[kim]:
            del faol[kim]


def vaqt(soniya) -> str:
    daqiqa, soniya = divmod(int(soniya), 60)
    return f"{daqiqa}:{soniya:02d}"


def qidir(nomi: str) -> list[dict]:
    """YouTube'dan qo'shiq nomi bo'yicha qidiradi."""
    sozlama = {**YDL_ASOS, "extract_flat": True}
    with YoutubeDL(sozlama) as ydl:
        # Uzun videolar tashlab yuborilgani uchun ko'proq so'raymiz
        info = ydl.extract_info(f"ytsearch{NATIJALAR_SONI * 2}:{nomi}", download=False)
    topilgan = [
        v
        for v in info.get("entries") or []
        if v and v.get("duration") and v["duration"] <= MAX_DAVOMIYLIK
    ]
    return topilgan[:NATIJALAR_SONI]


def yukla(video_id: str, papka: str) -> tuple[Path, dict]:
    """Qo'shiqni yuklab, MP3 ga aylantiradi."""
    sozlama = {
        **YDL_ASOS,
        "noplaylist": True,
        "format": "bestaudio/best",
        "outtmpl": str(Path(papka) / "%(id)s.%(ext)s"),
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ],
    }
    with YoutubeDL(sozlama) as ydl:
        info = ydl.extract_info(
            f"https://www.youtube.com/watch?v={video_id}", download=True
        )
    return Path(papka) / f"{video_id}.mp3", info


def ffmpeg(*buyruq) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", *map(str, buyruq)],
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def dumaloq_qil(kirish: Path, chiqish: Path) -> None:
    """Videoni o'rtasidan kvadrat qilib kesadi (Telegram chegarasi: 60 soniya)."""
    ffmpeg(
        "-i", kirish, "-t", "59",
        "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=480:480,setsar=1",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-threads", "2",
        "-maxrate", "1200k", "-bufsize", "2400k", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
        chiqish,
    )


def instagram_yukla(havola: str, papka: str) -> Path | None:
    """Instagram videosini yuklaydi. Postda video bo'lmasa None qaytaradi."""
    sozlama = {
        **YDL_ASOS,
        "playlist_items": "1",
        "format": "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(Path(papka) / "insta.%(ext)s"),
    }
    with YoutubeDL(sozlama) as ydl:
        info = ydl.extract_info(havola, download=False)
        if "entries" in info:  # bir nechta rasm/videoli post: birinchisi olinadi
            info = next((v for v in info["entries"] if v), None)
        if not info or not info.get("formats"):
            return None
        # Mahalliy CDN serverlari ba'zan ishlamaydi, umumiysi ishonchliroq
        for f in info["formats"]:
            f["url"] = re.sub(
                r"^https://[^/]+\.fbcdn\.net/", "https://scontent.cdninstagram.com/", f["url"]
            )
        # Format tanlovi yangi manzillar bilan qaytadan qilinadi
        for kalit in ("requested_formats", "requested_downloads", "url", "format_id"):
            info.pop(kalit, None)
        ydl.process_ie_result(info, download=True)
    return next(Path(papka).glob("insta.*"), None)


def ovozini_ol(video: Path, papka: str) -> Path | None:
    """Videoning ovozini MP3 qilib ajratadi. Ovozi bo'lmasa None qaytaradi."""
    mp3 = Path(papka) / "ovoz.mp3"
    try:
        ffmpeg("-i", video, "-vn", "-b:a", "192k", mp3)
    except subprocess.CalledProcessError:
        return None
    return mp3


async def musiqani_tani(ovoz: Path, papka: str) -> str | None:
    """Musiqani Shazam orqali taniydi: 'Xonanda - Qo'shiq' yoki None."""
    wav = Path(papka) / "ovoz.wav"
    await asyncio.to_thread(
        ffmpeg, "-i", ovoz, "-t", "75", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav
    )
    davomiyligi = wav.stat().st_size / 32000  # 16000 Hz * 2 bayt
    async with Shazam() as shazam:
        for boshi in (0, 10, 20, 35, 50):
            if boshi and davomiyligi - boshi < 5:
                break  # qolgan qismi tanish uchun juda qisqa
            parcha = Path(papka) / f"parcha{boshi}.wav"
            await asyncio.to_thread(ffmpeg, "-ss", boshi, "-i", wav, "-t", "12", parcha)
            try:
                javob = await shazam.recognize(str(parcha))
            except Exception:
                logging.exception("Shazam xatosi (%s-soniya)", boshi)
                continue
            trek = javob.get("track")
            if trek and trek.get("title"):
                return f"{trek.get('subtitle') or ''} - {trek['title']}".strip(" -")
    return None


@dp.message(CommandStart())
async def start(message: Message) -> None:
    await message.answer(
        "🎵 Salom! Men musiqa botman.\n\n"
        "🔎 Qo'shiq yoki xonanda nomini yozing, topib beraman.\n"
        "⭕ Video tashlang, dumaloq video qilib beraman.\n"
        "📷 Instagram havolasini yuboring, videosi va musiqasini topib beraman."
    )


@dp.message(F.video | F.document.mime_type.startswith("video/"))
async def video_keldi(message: Message, bot: Bot) -> None:
    video = message.video or message.document
    if (video.file_size or 0) > MAX_KIRUVCHI:
        await message.answer("⚠️ Video juda katta. 20 MB gacha video yuboring.")
        return
    holat = await message.answer("⏳ Dumaloq video tayyorlayapman...")
    try:
        async with video_navbati:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as papka:
                kirish, chiqish = Path(papka) / "kirish", Path(papka) / "dumaloq.mp4"
                await bot.download(video, destination=kirish, timeout=120)
                await asyncio.to_thread(dumaloq_qil, kirish, chiqish)
                await message.answer_video_note(
                    FSInputFile(chiqish), length=480, request_timeout=300
                )
        await holat.delete()
    except TelegramBadRequest as xato:
        logging.exception("Dumaloq video yuborilmadi")
        if "VOICE_MESSAGES_FORBIDDEN" in str(xato):
            await holat.edit_text(
                "⚠️ Telegram sozlamalaringizda ovozli va video xabarlar taqiqlangan. "
                "Maxfiylik bo'limida ruxsat bering."
            )
        else:
            await holat.edit_text("⚠️ Dumaloq videoni yuborib bo'lmadi.")
    except Exception:
        logging.exception("Dumaloq videoda xato")
        await holat.edit_text("⚠️ Bu videoni dumaloq qilib bo'lmadi.")


@dp.message(F.text.regexp(INSTAGRAM, mode="search"))
async def instagram_keldi(message: Message) -> None:
    havola = INSTAGRAM.search(message.text).group()
    holat = await message.answer("⏳ Instagramdan yuklayapman...")
    try:
        async with yuklash_navbati:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as papka:
                video = await asyncio.to_thread(instagram_yukla, havola, papka)
                if video is None:
                    await holat.edit_text("😔 Bu postda video topilmadi.")
                    return
                if video.stat().st_size > MAX_HAJM:
                    await holat.edit_text("⚠️ Video juda katta (50 MB dan oshiq).")
                    return
                await message.answer_video(
                    FSInputFile(video), supports_streaming=True, request_timeout=300
                )
                await holat.edit_text("🎧 Musiqasini aniqlayapman...")
                ovoz = await asyncio.to_thread(ovozini_ol, video, papka)
                if ovoz is None:
                    await holat.edit_text("🔇 Bu videoda ovoz yo'q.")
                    return
                nomi = await musiqani_tani(ovoz, papka)
                # Videoning o'z musiqasi, qo'shiq tanilmasa ham yuboriladi
                await message.answer_audio(
                    FSInputFile(ovoz, filename="instagram.mp3"),
                    title=(nomi or "Videodagi musiqa")[:64],
                    performer="Instagram",
                    request_timeout=300,
                )
    except DownloadError:
        logging.exception("Instagram yuklanmadi: %s", havola)
        await holat.edit_text(
            "⚠️ Videoni yuklab bo'lmadi. Profil yopiq bo'lishi, postda video "
            "bo'lmasligi yoki Instagram vaqtincha cheklagan bo'lishi mumkin."
        )
        return
    except Exception:
        logging.exception("Instagramda xato: %s", havola)
        await holat.edit_text("⚠️ Xato bo'ldi. Birozdan keyin urinib ko'ring.")
        return

    if nomi is None:
        await holat.edit_text(
            "😔 Qo'shiq nomini aniqlay olmadim, lekin videodagi musiqani yubordim."
        )
        return
    # Ro'yxat video va musiqadan keyin, eng pastda chiqishi uchun yangi xabar
    await holat.delete()
    holat = await message.answer("🔎 To'liq qo'shiqni qidiryapman...")
    await natijalarni_korsat(holat, nomi)


@dp.message(F.text, ~F.text.startswith("/"))
async def qidiruv(message: Message) -> None:
    holat = await message.answer("🔎 Qidiryapman...")
    await natijalarni_korsat(holat, message.text.strip()[:200])


async def natijalarni_korsat(holat: Message, nomi: str) -> None:
    """Qo'shiqni qidirib, natijalarni tugmalar qilib chiqaradi."""
    try:
        natijalar = await asyncio.to_thread(qidir, nomi)
    except Exception:
        logging.exception("Qidiruvda xato")
        await holat.edit_text("⚠️ Qidiruvda xato bo'ldi. Birozdan keyin urinib ko'ring.")
        return

    if not natijalar:
        await holat.edit_text("😔 Hech narsa topilmadi. Boshqacha yozib ko'ring.")
        return

    royxat = "\n".join(
        f"{n}. {html.escape((v.get('title') or 'Nomsiz')[:100])} "
        f"<i>({vaqt(v['duration'])})</i>"
        for n, v in enumerate(natijalar, 1)
    )
    tugmalar = [
        InlineKeyboardButton(text=str(n), callback_data=f"yukla:{v['id']}")
        for n, v in enumerate(natijalar, 1)
    ]
    # Har qatorda 4 tadan raqamli tugma
    qatorlar = [tugmalar[i : i + 4] for i in range(0, len(tugmalar), 4)]
    await holat.edit_text(
        f"🎶 <b>{html.escape(nomi)}</b>\n\n{royxat}\n\n"
        "👇 Kerakli qo'shiq raqamini bosing:",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=qatorlar),
    )


@dp.callback_query(F.data.startswith("yukla:"))
async def tanlandi(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    if callback.message is None:
        return
    chat_id = callback.message.chat.id
    video_id = callback.data.split(":", 1)[1]

    if video_id in kesh:
        try:
            await bot.send_audio(chat_id, kesh[video_id])
            return
        except TelegramBadRequest:
            kesh.pop(video_id, None)

    holat = await bot.send_message(chat_id, "⏳ Yuklayapman, biroz kuting...")
    try:
        async with yuklash_navbati:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as papka:
                fayl, info = await asyncio.to_thread(yukla, video_id, papka)
                if fayl.stat().st_size > MAX_HAJM:
                    await holat.edit_text("⚠️ Fayl juda katta (50 MB dan oshiq).")
                    return
                nom = info.get("track") or info.get("title") or "Musiqa"
                yuborilgan = await bot.send_audio(
                    chat_id,
                    FSInputFile(fayl, filename=f"{nom[:100]}.mp3"),
                    title=nom[:64],
                    performer=(info.get("artist") or info.get("uploader") or "")[:64],
                    duration=int(info.get("duration") or 0),
                    request_timeout=300,
                )
        if yuborilgan.audio:
            keshga_yoz(video_id, yuborilgan.audio.file_id)
        await holat.delete()
    except Exception:
        logging.exception("Yuklashda xato: %s", video_id)
        await holat.edit_text("⚠️ Bu qo'shiqni yuklab bo'lmadi. Boshqasini tanlang.")


async def main() -> None:
    jurnallar: list[logging.Handler] = [
        RotatingFileHandler(
            PAPKA / "bot.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
    ]
    if sys.stderr is not None:  # fonda (pythonw) ishlaganda ekran bo'lmaydi
        jurnallar.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=jurnallar,
    )

    # Ikki nusxa birga ishlasa Telegram xato beradi, shuning uchun bittasi qoladi
    qulf = socket.socket()
    try:
        qulf.bind(("127.0.0.1", 47653))
    except OSError:
        logging.error("Bot allaqachon ishlab turibdi.")
        sys.exit(1)

    if sys.platform == "win32":
        # Bot ishlab turganda kompyuter o'zi uxlab qolmasin (ekran o'chaveradi)
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)

    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(32))
    load_dotenv(Path(__file__).with_name(".env"), encoding="utf-8-sig")
    token = os.getenv("BOT_TOKEN", "").strip()
    if ":" not in token:
        sys.exit("BOT_TOKEN topilmadi. .env fayliga BotFather bergan tokenni yozing.")
    await dp.start_polling(Bot(token))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.exception("Bot to'xtadi")
        sys.exit(1)
