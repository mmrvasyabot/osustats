
import asyncio
import html
import logging
import os
import sqlite3
import time
from io import BytesIO
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ============================================================
# Osu Stats — osu!standard
# ============================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
OSU_CLIENT_ID = os.getenv("OSU_CLIENT_ID", "").strip()
OSU_CLIENT_SECRET = os.getenv("OSU_CLIENT_SECRET", "").strip()
DB_PATH = os.getenv("DB_PATH", "osustats.db")

API_BASE = "https://osu.ppy.sh/api/v2"
TOKEN_URL = "https://osu.ppy.sh/oauth/token"
HTTP_TIMEOUT = 15

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("osu_stats")

_http = requests.Session()
_access_token: Optional[str] = None
_token_expires_at = 0.0


# --------------------------- DATABASE ------------------------

def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db_connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                osu_user_id INTEGER,
                osu_username TEXT,
                linked_at TEXT
            )
        """)
        conn.commit()


def get_linked_user(telegram_id):
    with db_connect() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id = ?",
            (telegram_id,)
        ).fetchone()
    return dict(row) if row else None


def save_link(telegram_id, osu_user):
    with db_connect() as conn:
        conn.execute("""
            INSERT INTO users
            (telegram_id, osu_user_id, osu_username, linked_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                osu_user_id = excluded.osu_user_id,
                osu_username = excluded.osu_username,
                linked_at = excluded.linked_at
        """, (
            telegram_id,
            int(osu_user["id"]),
            osu_user["username"],
            datetime.now(timezone.utc).isoformat(),
        ))
        conn.commit()


def remove_link(telegram_id):
    with db_connect() as conn:
        conn.execute(
            "DELETE FROM users WHERE telegram_id = ?",
            (telegram_id,)
        )
        conn.commit()


# ---------------------------- OSU API ------------------------

def get_access_token():
    global _access_token, _token_expires_at

    if _access_token and time.time() < _token_expires_at - 60:
        return _access_token

    if not OSU_CLIENT_ID or not OSU_CLIENT_SECRET:
        raise RuntimeError(
            "Не заданы OSU_CLIENT_ID и OSU_CLIENT_SECRET."
        )

    response = _http.post(
        TOKEN_URL,
        json={
            "client_id": int(OSU_CLIENT_ID),
            "client_secret": OSU_CLIENT_SECRET,
            "grant_type": "client_credentials",
            "scope": "public",
        },
        timeout=HTTP_TIMEOUT,
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"osu! не выдал API-токен ({response.status_code})."
        )

    data = response.json()
    _access_token = data["access_token"]
    _token_expires_at = time.time() + int(
        data.get("expires_in", 3600)
    )
    return _access_token


def osu_api(path, params=None):
    global _access_token, _token_expires_at

    token = get_access_token()

    response = _http.get(
        f"{API_BASE}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        params=params,
        timeout=HTTP_TIMEOUT,
    )

    if response.status_code == 404:
        return None

    if response.status_code == 401:
        _access_token = None
        _token_expires_at = 0
        token = get_access_token()

        response = _http.get(
            f"{API_BASE}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            params=params,
            timeout=HTTP_TIMEOUT,
        )

    if response.status_code == 429:
        raise RuntimeError(
            "osu! API ограничил запросы. Попробуй через минуту."
        )

    if response.status_code >= 400:
        raise RuntimeError(
            f"osu! API: ошибка {response.status_code}: "
            f"{response.text[:200]}"
        )

    return response.json()


def find_osu_user(username):
    safe_name = requests.utils.quote(username.strip(), safe="")
    return osu_api(f"/users/{safe_name}/osu")


def get_user_by_id(user_id):
    return osu_api(f"/users/{user_id}/osu")


def get_best_scores(user_id, limit=5):
    data = osu_api(
        f"/users/{user_id}/scores/best",
        {"mode": "osu", "limit": limit},
    )
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def get_recent_scores(user_id, limit=10):
    data = osu_api(
        f"/users/{user_id}/scores/recent",
        {
            "mode": "osu",
            "limit": limit,
            "include_fails": 0,
        },
    )
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


# --------------------------- FARM SEARCH ---------------------

def search_farm_maps(query="", min_stars=4.0,
                     max_stars=6.5, max_length=240):
    params = {
        "m": 0,
        "s": "ranked",
        "sort": "plays_desc",
        "limit": 50,
    }

    if query.strip():
        params["q"] = query.strip()

    data = osu_api("/beatmapsets/search", params)

    if not isinstance(data, dict):
        return []

    beatmapsets = data.get("beatmapsets")
    if not isinstance(beatmapsets, list):
        return []

    results = []

    for beatmapset in beatmapsets:
        if not isinstance(beatmapset, dict):
            continue

        beatmaps = beatmapset.get("beatmaps")
        if not isinstance(beatmaps, list):
            continue

        matching = []

        for beatmap in beatmaps:
            if not isinstance(beatmap, dict):
                continue

            try:
                stars = float(
                    beatmap.get("difficulty_rating") or 0
                )
                length = int(
                    beatmap.get("total_length") or 0
                )
            except (TypeError, ValueError):
                continue

            if (
                min_stars <= stars <= max_stars
                and 0 < length <= max_length
            ):
                matching.append(beatmap)

        if matching:
            matching.sort(
                key=lambda b: float(
                    b.get("difficulty_rating") or 0
                ),
                reverse=True,
            )
            results.append((beatmapset, matching[:2]))

    return results[:8]


def farm_maps_text(results, min_stars, max_stars, max_length):
    if not results:
        return (
            "🔎 <b>Карты для фарма PP</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Ничего не найдено по этим фильтрам.\n"
            "Попробуй увеличить диапазон звёзд "
            "или длительность."
        )

    lines = [
        "🔎 <b>Карты для фарма PP</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"⭐ Сложность: {min_stars:g}–{max_stars:g}★",
        f"⏱ Максимальная длительность: {max_length // 60} мин",
        "",
    ]

    for index, (beatmapset, beatmaps) in enumerate(results, 1):
        title = esc(beatmapset.get("title") or "Без названия")
        artist = esc(
            beatmapset.get("artist") or "Неизвестный артист"
        )
        set_id = beatmapset.get("id")

        lines.append(f"{index}. <b>{artist} — {title}</b>")

        for beatmap in beatmaps:
            version = esc(beatmap.get("version") or "?")
            stars = number(
                beatmap.get("difficulty_rating"), 2
            )
            length = int(beatmap.get("total_length") or 0)
            minutes, seconds = divmod(length, 60)

            lines.append(
                f"   • {stars}★ · {minutes}:{seconds:02d}"
                f" · [{version}]"
            )

        try:
            if set_id:
                lines.append(
                    f'<a href="https://osu.ppy.sh/beatmapsets/'
                    f'{int(set_id)}">Открыть карту</a>'
                )
        except (TypeError, ValueError):
            pass

        lines.append("")

    lines.append(
        "<i>PP зависит от точности, комбо и модов. "
        "Подборка не гарантирует конкретную награду.</i>"
    )

    return "\n".join(lines)


# --------------------------- FORMATTING ----------------------

def esc(value):
    return html.escape(
        str(value if value is not None else "—")
    )


def number(value, decimals=0):
    try:
        return f"{float(value):,.{decimals}f}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def accuracy(value):
    try:
        return f"{float(value):.2f}%"
    except (TypeError, ValueError):
        return "—"


def rank_emoji(rank):
    return {
        "XH": "🥇",
        "X": "🥇",
        "SH": "🥈",
        "S": "🥈",
        "A": "🅰️",
        "B": "🅱️",
        "C": "🅲",
        "D": "🅳",
    }.get(str(rank or "").upper(), "🎵")


def mode_stats(user):
    stats = user.get("statistics") or {}
    return stats if isinstance(stats, dict) else {}


# --------------------------- PROFILE CARD --------------------

def load_font(size, bold=False):
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        ]
        if bold else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        ]
    )

    for font_path in candidates:
        try:
            return ImageFont.truetype(font_path, size)
        except OSError:
            pass

    return ImageFont.load_default()


def create_profile_card(user):
    width, height = 1200, 680
    image = Image.new("RGB", (width, height), (13, 16, 29))

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse(
        (650, -260, 1370, 460),
        fill=(235, 65, 145, 75),
    )
    gd.ellipse(
        (-260, 380, 520, 1160),
        fill=(80, 90, 230, 65),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(95))
    image = Image.alpha_composite(image.convert("RGBA"), glow)

    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (38, 38, 1162, 642),
        radius=42,
        fill=(23, 27, 45, 245),
        outline=(74, 78, 112, 255),
        width=2,
    )
    draw.rounded_rectangle(
        (70, 70, 1130, 82),
        radius=6,
        fill=(239, 74, 150, 255),
    )

    stats = mode_stats(user)
    username = str(user.get("username") or "Unknown")
    country_data = user.get("country") or {}
    country = (
        country_data.get("code", "")
        if isinstance(country_data, dict) else ""
    )

    avatar = Image.new(
        "RGB", (220, 220), (55, 60, 85)
    )

    avatar_url = user.get("avatar_url")

    if avatar_url:
        try:
            response = _http.get(
                avatar_url,
                timeout=HTTP_TIMEOUT,
            )
            response.raise_for_status()
            avatar = Image.open(
                BytesIO(response.content)
            ).convert("RGB")
            avatar = avatar.resize(
                (220, 220),
                Image.Resampling.LANCZOS,
            )
        except Exception:
            log.warning(
                "Could not load osu avatar for %s",
                username,
            )

    mask = Image.new("L", (220, 220), 0)
    ImageDraw.Draw(mask).ellipse(
        (0, 0, 219, 219), fill=255
    )
    image.paste(avatar, (82, 132), mask)

    draw = ImageDraw.Draw(image)
    draw.ellipse(
        (78, 128, 306, 356),
        outline=(239, 74, 150, 255),
        width=5,
    )

    title_font = load_font(48, True)
    subtitle_font = load_font(25)
    label_font = load_font(21)
    value_font = load_font(37, True)
    small_font = load_font(19)

    draw.text(
        (350, 142), username[:24],
        font=title_font, fill=(255, 255, 255),
    )
    draw.text(
        (354, 205),
        f"OSU!STANDARD  •  {country or 'PLAYER'}",
        font=subtitle_font,
        fill=(190, 195, 220),
    )
    draw.text(
        (354, 258),
        "PLAYER PROFILE",
        font=small_font,
        fill=(239, 110, 170),
    )

    items = [
        ("PERFORMANCE", f"{number(stats.get('pp'), 2)} PP"),
        ("GLOBAL RANK", f"#{number(stats.get('global_rank'))}"),
        ("ACCURACY", accuracy(stats.get("hit_accuracy"))),
        ("PLAY COUNT", number(stats.get("play_count"))),
    ]

    positions = [
        (82, 408),
        (622, 408),
        (82, 520),
        (622, 520),
    ]

    for (label, value), (x, y) in zip(items, positions):
        draw.rounded_rectangle(
            (x, y, x + 496, y + 88),
            radius=18,
            fill=(34, 39, 62, 255),
            outline=(61, 67, 96, 255),
            width=2,
        )
        draw.text(
            (x + 22, y + 12),
            label,
            font=label_font,
            fill=(157, 165, 195),
        )
        draw.text(
            (x + 22, y + 39),
            value,
            font=value_font,
            fill=(255, 255, 255),
        )

    draw.text(
        (84, 610),
        "OSU STATS  •  osu!standard",
        font=small_font,
        fill=(125, 133, 165),
    )
    draw.text(
        (925, 610),
        f"ID: {user.get('id', '—')}",
        font=small_font,
        fill=(125, 133, 165),
    )

    output = BytesIO()
    image.convert("RGB").save(
        output,
        format="PNG",
        optimize=True,
    )
    output.seek(0)
    output.name = "osu_stats_profile.png"
    return output


# --------------------------- TEXT SECTIONS -------------------

def profile_text(user):
    stats = mode_stats(user)
    country_data = user.get("country") or {}
    country = (
        country_data.get("code", "")
        if isinstance(country_data, dict) else ""
    )
    country_line = (
        f" 🌍 <b>{esc(country)}</b>" if country else ""
    )

    return (
        f"🎵 <b>{esc(user.get('username'))}</b>{country_line}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏆 PP: <b>{number(stats.get('pp'), 2)}</b>\n"
        f"🌐 Мировой ранг: <b>#{number(stats.get('global_rank'))}</b>\n"
        f"🏳️ Ранг страны: <b>#{number(stats.get('country_rank'))}</b>\n"
        f"🎯 Точность: <b>{accuracy(stats.get('hit_accuracy'))}</b>\n"
        f"🎮 Игр сыграно: <b>{number(stats.get('play_count'))}</b>\n"
        f"⭐ Максимальный комбо: <b>{number(stats.get('maximum_combo'))}</b>\n"
        f"📅 Зарегистрирован: <b>{esc((user.get('join_date') or '—')[:10])}</b>\n\n"
        f'<a href="https://osu.ppy.sh/users/{int(user["id"])}">'
        "Открыть профиль osu!</a>"
    )


def stats_text(user):
    s = mode_stats(user)
    grades = s.get("grade_counts") or {}

    if not isinstance(grades, dict):
        grades = {}

    return (
        f"📊 <b>Статистика — {esc(user.get('username'))}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏆 Performance: <b>{number(s.get('pp'), 2)} PP</b>\n"
        f"🎯 Точность: <b>{accuracy(s.get('hit_accuracy'))}</b>\n"
        f"🎮 Сыграно карт: <b>{number(s.get('play_count'))}</b>\n"
        f"⏱️ Время игры: <b>{number((s.get('play_time') or 0) / 3600, 1)} ч</b>\n"
        f"🔥 Максимальное комбо: <b>{number(s.get('maximum_combo'))}</b>\n"
        f"🥇 SS: <b>{number(grades.get('SSH', 0) + grades.get('XH', 0))}</b>\n"
        f"🥈 S: <b>{number(grades.get('SH', 0) + grades.get('S', 0))}</b>\n"
        f"🅰️ A: <b>{number(grades.get('A'))}</b>"
    )


def score_text(score, index):
    # Защита от некорректных записей API.
    if not isinstance(score, dict):
        return f"{index}. ⚠️ Некорректная запись результата"

    beatmap = score.get("beatmap")
    if not isinstance(beatmap, dict):
        beatmap = {}

    beatmapset = score.get("beatmapset")
    if not isinstance(beatmapset, dict):
        beatmapset = {}

    title = (
        beatmapset.get("title")
        or beatmap.get("url")
        or "Неизвестная карта"
    )
    artist = beatmapset.get("artist") or "Неизвестный артист"
    version = beatmap.get("version") or "?"

    mods = score.get("mods") or []
    if isinstance(mods, list):
        mods_text = "".join(
            str(m.get("acronym", ""))
            for m in mods
            if isinstance(m, dict)
        )
    else:
        mods_text = ""

    mods_text = mods_text or "NM"

    rank = score.get("rank") or "?"
    pp = score.get("pp")
    pp_text = (
        f"{number(pp, 2)} PP"
        if pp is not None else "PP —"
    )

    try:
        score_id = int(score.get("id") or 0)
    except (TypeError, ValueError):
        score_id = 0

    return (
        f"{index}. {rank_emoji(rank)} <b>{esc(title)}</b>\n"
        f"   {esc(artist)} [{esc(version)}]\n"
        f"   {esc(rank)} · "
        f"{accuracy((score.get('accuracy') or 0) * 100)} · "
        f"{esc(mods_text)} · {pp_text}\n"
        f'   <a href="https://osu.ppy.sh/scores/{score_id}">'
        "Открыть результат</a>"
    )


def scores_text(scores, heading):
    if not isinstance(scores, list):
        scores = []

    scores = [
        score for score in scores
        if isinstance(score, dict)
    ]

    if not scores:
        return f"{heading}\n\nПока нет результатов."

    return (
        heading
        + "\n━━━━━━━━━━━━━━━━━━\n\n"
        + "\n\n".join(
            score_text(score, i)
            for i, score in enumerate(scores, 1)
        )
    )


# --------------------------- KEYBOARDS -----------------------

def main_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "👤 Профиль", callback_data="profile"
            ),
            InlineKeyboardButton(
                "📊 Статистика", callback_data="stats"
            ),
        ],
        [
            InlineKeyboardButton(
                "🏆 Лучшие игры", callback_data="best"
            ),
            InlineKeyboardButton(
                "🕒 Последние игры", callback_data="recent"
            ),
        ],
        [
            InlineKeyboardButton(
                "📈 Активность за неделю", callback_data="week"
            ),
            InlineKeyboardButton(
                "⚔️ Сравнить игроков", callback_data="compare"
            ),
        ],
        [
            InlineKeyboardButton(
                "🔎 Карты для фарма PP", callback_data="farm"
            ),
        ],
        [
            InlineKeyboardButton(
                "🔗 Привязать аккаунт", callback_data="link_help"
            ),
            InlineKeyboardButton(
                "⚙️ Настройки", callback_data="settings"
            ),
        ],
    ])


def back_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "⬅️ В меню", callback_data="home"
            )
        ]
    ])


# ---------------------------- COMMANDS -----------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    linked = get_linked_user(update.effective_user.id)

    status = (
        f"✅ Аккаунт: <b>{esc(linked['osu_username'])}</b>"
        if linked else
        "🔗 Аккаунт ещё не привязан. Напиши /link username"
    )

    await update.message.reply_text(
        "🎵 <b>Добро пожаловать в Osu Stats!</b>\n"
        "Статистика osu!standard — прямо в Telegram.\n\n"
        f"{status}\n\n"
        "Выбирай раздел:",
        parse_mode=ParseMode.HTML,
        reply_markup=main_keyboard(),
        disable_web_page_preview=True,
    )


async def link_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Использование: <code>/link username</code>\n"
            "Например: <code>/link peppy</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    username = " ".join(context.args).strip()

    try:
        user = await asyncio.to_thread(
            find_osu_user, username
        )
    except Exception as exc:
        log.exception("osu user lookup failed")
        await update.message.reply_text(
            f"Не удалось обратиться к osu! API: {esc(exc)}"
        )
        return

    if not user:
        await update.message.reply_text(
            "Не нашёл такой аккаунт osu!. Проверь ник."
        )
        return

    save_link(update.effective_user.id, user)

    await update.message.reply_text(
        f"✅ Аккаунт <b>{esc(user['username'])}</b> успешно привязан!\n"
        "Открой меню командой /start.",
        parse_mode=ParseMode.HTML,
    )


async def unlink_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    remove_link(update.effective_user.id)
    await update.message.reply_text("Аккаунт отвязан.")


async def compare_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Использование: <code>/compare username</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    await send_comparison(
        update,
        context,
        " ".join(context.args),
    )


async def send_comparison(update, context, other_name):
    linked = get_linked_user(update.effective_user.id)

    if not linked:
        await update.effective_message.reply_text(
            "Сначала привяжи свой аккаунт: /link username"
        )
        return

    try:
        mine, other = await asyncio.gather(
            asyncio.to_thread(
                get_user_by_id,
                int(linked["osu_user_id"]),
            ),
            asyncio.to_thread(
                find_osu_user,
                other_name,
            ),
        )

        if not other:
            await update.effective_message.reply_text(
                "Не нашёл второго игрока. Проверь ник."
            )
            return

        a = mode_stats(mine or {})
        b = mode_stats(other)

        text = (
            "⚔️ <b>Сравнение игроков</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"👤 <b>{esc((mine or {}).get('username'))}</b> "
            f"VS <b>{esc(other.get('username'))}</b>\n\n"
            f"🏆 PP: <b>{number(a.get('pp'), 2)}</b> — "
            f"<b>{number(b.get('pp'), 2)}</b>\n"
            f"🌐 Ранг: <b>#{number(a.get('global_rank'))}</b> — "
            f"<b>#{number(b.get('global_rank'))}</b>\n"
            f"🎯 Точность: <b>{accuracy(a.get('hit_accuracy'))}</b> — "
            f"<b>{accuracy(b.get('hit_accuracy'))}</b>\n"
            f"🎮 Игры: <b>{number(a.get('play_count'))}</b> — "
            f"<b>{number(b.get('play_count'))}</b>"
        )

        await update.effective_message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )

    except Exception as exc:
        log.exception("comparison failed")
        await update.effective_message.reply_text(
            f"Ошибка сравнения: {esc(exc)}"
        )


# --------------------------- CALLBACKS -----------------------

async def show_home(query):
    linked = get_linked_user(query.from_user.id)

    status = (
        f"Аккаунт: <b>{esc(linked['osu_username'])}</b>"
        if linked else
        "Аккаунт не привязан — /link username"
    )

    await query.edit_message_text(
        f"🎵 <b>Osu Stats</b>\n{status}\n\nВыбирай раздел:",
        parse_mode=ParseMode.HTML,
        reply_markup=main_keyboard(),
    )


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    action = query.data

    if action == "home":
        await show_home(query)
        return

    if action == "link_help":
        await query.edit_message_text(
            "🔗 Чтобы привязать аккаунт, отправь команду:\n"
            "<code>/link твой_ник</code>\n\n"
            "Например: <code>/link peppy</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        return

    if action == "settings":
        linked = get_linked_user(query.from_user.id)
        name = (
            esc(linked["osu_username"])
            if linked else "не привязан"
        )

        await query.edit_message_text(
            f"⚙️ <b>Настройки</b>\nАккаунт: {name}\n\n"
            "Команды:\n"
            "/link username — привязать\n"
            "/unlink — отвязать\n"
            "/compare username — сравнить игроков",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        return

    if action == "compare":
        await query.edit_message_text(
            "⚔️ Для сравнения отправь команду:\n"
            "<code>/compare username</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        return

    if action == "farm":
        context.user_data["awaiting_farm_filters"] = True

        await query.edit_message_text(
            "🔎 <b>Поиск карт для фарма PP</b>\n\n"
            "Отправь параметры одной строкой:\n\n"
            "<code>4.5 6.0 240</code>\n"
            "От 4.5★ до 6★, максимум 240 секунд.\n\n"
            "Можно добавить поисковый запрос:\n"
            "<code>4.5 6.0 240 anime</code>\n\n"
            "Или просто напиши название карты "
            "или исполнителя — применю диапазон "
            "4–6.5★ и до 4 минут.",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        return

    linked = get_linked_user(query.from_user.id)

    if not linked:
        await query.edit_message_text(
            "Сначала привяжи аккаунт командой:\n"
            "<code>/link username</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )
        return

    try:
        user_id = int(linked["osu_user_id"])

        if action in ("profile", "stats"):
            user = await asyncio.to_thread(
                get_user_by_id, user_id
            )

            if not isinstance(user, dict):
                await query.edit_message_text(
                    "Не удалось загрузить профиль.",
                    reply_markup=back_keyboard(),
                )
                return

            if action == "profile":
                card = await asyncio.to_thread(
                    create_profile_card, user
                )

                stats = mode_stats(user)

                caption = (
                    f"👤 <b>{esc(user.get('username'))}</b>\n"
                    f"🏆 {number(stats.get('pp'), 2)} PP · "
                    f"🎯 {accuracy(stats.get('hit_accuracy'))}\n"
                    f"🌐 Ранг #{number(stats.get('global_rank'))}"
                )

                try:
                    await query.message.delete()
                except Exception:
                    pass

                await query.message.chat.send_photo(
                    photo=card,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=back_keyboard(),
                )

            else:
                await query.edit_message_text(
                    stats_text(user),
                    parse_mode=ParseMode.HTML,
                    reply_markup=back_keyboard(),
                )

        elif action == "best":
            scores = await asyncio.to_thread(
                get_best_scores, user_id, 5
            )

            await query.edit_message_text(
                scores_text(
                    scores,
                    "🏆 <b>Топ-5 лучших результатов</b>",
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=back_keyboard(),
                disable_web_page_preview=True,
            )

        elif action == "recent":
            scores = await asyncio.to_thread(
                get_recent_scores, user_id, 10
            )

            await query.edit_message_text(
                scores_text(
                    scores,
                    "🕒 <b>Последние результаты</b>",
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=back_keyboard(),
                disable_web_page_preview=True,
            )

        elif action == "week":
            since = datetime.now(timezone.utc) - timedelta(days=7)

            scores = await asyncio.to_thread(
                get_recent_scores, user_id, 50
            )

            recent_week = []

            for score in scores:
                if not isinstance(score, dict):
                    continue

                created = score.get("created_at")

                if not created:
                    continue

                try:
                    played = datetime.fromisoformat(
                        created.replace("Z", "+00:00")
                    )
                    if played >= since:
                        recent_week.append(score)
                except (ValueError, TypeError):
                    continue

            total = len(recent_week)

            avg_acc = (
                sum(
                    float(s.get("accuracy") or 0)
                    for s in recent_week
                ) / total * 100
                if total else 0
            )

            pp_gain = sum(
                float(s.get("pp") or 0)
                for s in recent_week
            )

            await query.edit_message_text(
                "📈 <b>Активность за последние 7 дней</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"🎮 Найдено результатов: <b>{total}</b>\n"
                f"🎯 Средняя точность: <b>{accuracy(avg_acc)}</b>\n"
                f"✨ Сумма PP результатов: <b>{number(pp_gain, 2)}</b>\n\n"
                "<i>Показываются последние доступные API результаты "
                "(до 50), это не полный архив всех игр.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=back_keyboard(),
            )

    except Exception as exc:
        log.exception("callback failed: %s", action)

        await query.edit_message_text(
            f"Не удалось загрузить данные: {esc(exc)}",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )


# --------------------------- TEXT INPUT ----------------------

async def unknown_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("awaiting_farm_filters"):
        context.user_data["awaiting_farm_filters"] = False

        raw = (update.message.text or "").strip()
        parts = raw.split(maxsplit=3)

        min_stars = 4.0
        max_stars = 6.5
        max_length = 240
        search_query = raw

        if len(parts) >= 3:
            try:
                min_stars = float(parts[0].replace(",", "."))
                max_stars = float(parts[1].replace(",", "."))
                max_length = int(parts[2])

                search_query = (
                    parts[3] if len(parts) == 4 else ""
                )

                if not (
                    0 <= min_stars < max_stars <= 12
                    and 30 <= max_length <= 1800
                ):
                    raise ValueError

            except ValueError:
                await update.message.reply_text(
                    "Формат не распознан.\n"
                    "Пример: <code>4.5 6.0 240 anime</code>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=back_keyboard(),
                )
                return

        try:
            results = await asyncio.to_thread(
                search_farm_maps,
                search_query,
                min_stars,
                max_stars,
                max_length,
            )

            await update.message.reply_text(
                farm_maps_text(
                    results,
                    min_stars,
                    max_stars,
                    max_length,
                ),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=back_keyboard(),
            )

        except Exception as exc:
            log.exception("farm map search failed")

            await update.message.reply_text(
                f"Не удалось найти карты: {esc(exc)}",
                parse_mode=ParseMode.HTML,
                reply_markup=back_keyboard(),
            )

        return

    await update.message.reply_text(
        "Я пока не понял сообщение 😅\n"
        "Используй /start, /link username или /compare username."
    )


# --------------------------- ERROR HANDLER -------------------

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception(
        "Unhandled bot error",
        exc_info=context.error,
    )


# --------------------------- STARTUP -------------------------

def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "Не задана переменная TELEGRAM_BOT_TOKEN."
        )

    if not OSU_CLIENT_ID or not OSU_CLIENT_SECRET:
        raise RuntimeError(
            "Не заданы OSU_CLIENT_ID и OSU_CLIENT_SECRET."
        )

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("link", link_command))
    app.add_handler(CommandHandler("unlink", unlink_command))
    app.add_handler(CommandHandler("compare", compare_command))

    app.add_handler(
        CallbackQueryHandler(callbacks)
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            unknown_text,
        )
    )

    app.add_error_handler(on_error)

    log.info("Osu Stats is starting...")

    app.run_polling(
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
