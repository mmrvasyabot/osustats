import asyncio
import logging
import os
from typing import Any

import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

# =========================
# НАСТРОЙКИ
# =========================
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TOKEN")
ACCOUNT_ID = os.getenv("ACCOUNT_ID", "1315664861")
MANUAL_MMR = int(os.getenv("MANUAL_MMR", "0"))
API = "https://api.opendota.com/api"
TIMEOUT = 15

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# =========================
# КЛАВИАТУРЫ
# =========================
def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👑 КАРТОЧКА ИГРОКА", callback_data="card")],
        [
            InlineKeyboardButton("🎯 МОЙ MMR", callback_data="mmr"),
            InlineKeyboardButton("👤 ПРОФИЛЬ", callback_data="profile"),
        ],
        [
            InlineKeyboardButton("📊 СТАТИСТИКА", callback_data="stats"),
            InlineKeyboardButton("⚔️ ПОСЛЕДНИЙ МАТЧ", callback_data="last"),
        ],
        [InlineKeyboardButton("🎮 ПОСЛЕДНИЕ 10 МАТЧЕЙ", callback_data="matches")],
        [InlineKeyboardButton("🏅 МОИ ГЕРОИ", callback_data="heroes")],
    ])


def back_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⌂ ГЛАВНОЕ МЕНЮ", callback_data="menu")]
    ])


# =========================
# OPENDOTA API
# =========================
def api_get(path: str) -> Any:
    try:
        response = requests.get(f"{API}{path}", timeout=TIMEOUT)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        logger.exception("OpenDota request failed: %s", path)
        return None


def get_player():
    data = api_get(f"/players/{ACCOUNT_ID}")
    return data if isinstance(data, dict) else None


def get_hero_names():
    data = api_get("/heroes")
    if not isinstance(data, list):
        return {}

    return {
        item["id"]: item["localized_name"]
        for item in data
        if isinstance(item, dict)
        and "id" in item
        and "localized_name" in item
    }


def get_rank_text(rank_tier):
    if not rank_tier:
        return "Неизвестно"

    medals = {
        1: "Рекрут",
        2: "Страж",
        3: "Рыцарь",
        4: "Герой",
        5: "Легенда",
        6: "Властелин",
        7: "Божество",
        8: "Титан",
    }

    medal = medals.get(rank_tier // 10, "Неизвестно")
    stars = rank_tier % 10
    return f"{medal} {stars}★"


def get_match_result(match):
    radiant_win = match.get("radiant_win")
    player_slot = match.get("player_slot")

    if radiant_win is None or player_slot is None:
        return None

    player_is_radiant = player_slot < 128
    return player_is_radiant == radiant_win


def get_match_text(match, hero_names):
    hero = hero_names.get(match.get("hero_id"), "Неизвестный герой")
    duration = int(match.get("duration") or 0)
    minutes, seconds = divmod(duration, 60)

    won = get_match_result(match)

    if won is True:
        result = "🟢 ПОБЕДА"
    elif won is False:
        result = "🔴 ПОРАЖЕНИЕ"
    else:
        result = "⚪ РЕЗУЛЬТАТ НЕИЗВЕСТЕН"

    return (
        f"{result}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🦸 Герой: {hero}\n"
        f"⚔️ K/D/A: {match.get('kills', 0)}/"
        f"{match.get('deaths', 0)}/"
        f"{match.get('assists', 0)}\n"
        f"⏱ Длительность: {minutes}:{seconds:02d}\n"
        f"🆔 Match ID: {match.get('match_id', '—')}"
    )


# =========================
# КАРТОЧКА ИГРОКА
# =========================
def get_card_text():
    player = get_player()
    wl = api_get(f"/players/{ACCOUNT_ID}/wl")
    heroes = api_get(f"/players/{ACCOUNT_ID}/heroes")
    hero_names = get_hero_names()

    if not player:
        return (
            "👑 КАРТОЧКА ИГРОКА\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Не удалось загрузить профиль OpenDota."
        )

    profile_data = player.get("profile") or {}
    name = profile_data.get("personaname", "Неизвестный игрок")
    rank = get_rank_text(player.get("rank_tier"))

    wins = 0
    losses = 0

    if isinstance(wl, dict):
        wins = int(wl.get("win", 0) or 0)
        losses = int(wl.get("lose", 0) or 0)

    total = wins + losses
    winrate = wins / total * 100 if total else 0

    text = (
        "👑 КАРТОЧКА ИГРОКА\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🧑 {name}\n"
        f"🎯 MMR: {MANUAL_MMR if MANUAL_MMR else 'Не указан'}\n"
        f"🏅 Медаль: {rank}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📊 ОБЩАЯ СТАТИСТИКА\n"
        f"🟢 Победы: {wins}\n"
        f"🔴 Поражения: {losses}\n"
        f"🎮 Всего матчей: {total}\n"
        f"📈 Винрейт: {winrate:.1f}%\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🏅 ЛЮБИМЫЕ ГЕРОИ\n"
    )

    if isinstance(heroes, list) and heroes:
        heroes.sort(
            key=lambda item: int(item.get("games", 0) or 0),
            reverse=True,
        )

        for index, hero in enumerate(heroes[:3], 1):
            hero_name = hero_names.get(
                hero.get("hero_id"),
                "Неизвестный герой",
            )
            games = int(hero.get("games", 0) or 0)
            hero_wins = int(hero.get("win", 0) or 0)
            hero_winrate = hero_wins / games * 100 if games else 0

            text += (
                f"{index}. {hero_name}\n"
                f"   🎮 Игр: {games}\n"
                f"   📈 Винрейт: {hero_winrate:.1f}%\n"
            )
    else:
        text += "Нет данных о героях.\n"

    text += (
        "━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Steam ID: {ACCOUNT_ID}\n"
        f"🔗 https://www.opendota.com/players/{ACCOUNT_ID}"
    )

    return text


# =========================
# РЕЙТИНГ
# =========================
def get_mmr_text():
    player = get_player()

    if not player:
        return (
            "🎯 ТВОЙ РЕЙТИНГ\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🏆 MMR: {MANUAL_MMR if MANUAL_MMR else 'Не указан'}\n\n"
            "Не удалось получить данные OpenDota."
        )

    rank = get_rank_text(player.get("rank_tier"))
    estimate = player.get("computed_mmr")

    text = (
        "🎯 ТВОЙ РЕЙТИНГ\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏆 ТВОЙ MMR: {MANUAL_MMR if MANUAL_MMR else 'Не указан'}\n"
        f"🏅 МЕДАЛЬ: {rank}\n"
    )

    if estimate is not None:
        text += f"📊 Оценка OpenDota: {round(estimate)}\n"

    text += (
        "━━━━━━━━━━━━━━━━━━\n"
        "Точный рейтинг профиля OpenDota не показывает.\n"
        "Твой MMR указан вручную."
    )

    return text


# =========================
# ПРОФИЛЬ
# =========================
def get_profile_text():
    player = get_player()

    if not player:
        return (
            "👤 ПРОФИЛЬ\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Не удалось загрузить профиль OpenDota."
        )

    profile_data = player.get("profile") or {}
    name = profile_data.get("personaname", "Неизвестно")
    url = profile_data.get("profileurl") or (
        f"https://www.opendota.com/players/{ACCOUNT_ID}"
    )

    return (
        "👤 ИГРОВОЙ ПРОФИЛЬ\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🧑 Имя: {name}\n"
        f"🆔 Steam ID: {ACCOUNT_ID}\n"
        f"🎯 MMR: {MANUAL_MMR if MANUAL_MMR else 'Не указан'}\n"
        f"🏅 Медаль: {get_rank_text(player.get('rank_tier'))}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🔗 Steam: {url}"
    )


# =========================
# СТАТИСТИКА
# =========================
def get_stats_text():
    player = get_player()
    wl = api_get(f"/players/{ACCOUNT_ID}/wl")
    matches_data = api_get(f"/players/{ACCOUNT_ID}/recentMatches")

    if not player or not isinstance(wl, dict):
        return (
            "📊 СТАТИСТИКА\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Не удалось загрузить статистику. Попробуй позже."
        )

    wins = int(wl.get("win", 0) or 0)
    losses = int(wl.get("lose", 0) or 0)
    total = wins + losses
    winrate = wins / total * 100 if total else 0

    text = (
        "📊 ТВОЯ СТАТИСТИКА\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🎯 MMR: {MANUAL_MMR if MANUAL_MMR else 'Не указан'}\n"
        f"🏅 Медаль: {get_rank_text(player.get('rank_tier'))}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📈 ОБЩИЕ РЕЗУЛЬТАТЫ\n"
        f"🟢 Победы: {wins}\n"
        f"🔴 Поражения: {losses}\n"
        f"🎮 Всего матчей: {total}\n"
        f"📊 Винрейт: {winrate:.1f}%\n"
    )

    if isinstance(matches_data, list) and matches_data:
        hero_names = get_hero_names()
        text += "━━━━━━━━━━━━━━━━━━\n⚔️ ПОСЛЕДНИЕ МАТЧИ\n"

        for match in matches_data[:5]:
            hero = hero_names.get(
                match.get("hero_id"),
                "Неизвестный герой",
            )
            won = get_match_result(match)
            result = (
                "🟢" if won is True
                else "🔴" if won is False
                else "⚪"
            )

            text += (
                f"{result} {hero} — "
                f"{match.get('kills', 0)}/"
                f"{match.get('deaths', 0)}/"
                f"{match.get('assists', 0)}\n"
            )

    return text


# =========================
# ПОСЛЕДНИЙ МАТЧ
# =========================
def get_last_text():
    matches_data = api_get(
        f"/players/{ACCOUNT_ID}/recentMatches"
    )

    if not isinstance(matches_data, list) or not matches_data:
        return (
            "⚔️ ПОСЛЕДНИЙ МАТЧ\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Не удалось получить последний матч."
        )

    return (
        "⚔️ ПОСЛЕДНИЙ МАТЧ\n"
        "━━━━━━━━━━━━━━━━━━\n"
        + get_match_text(matches_data[0], get_hero_names())
    )


# =========================
# ПОСЛЕДНИЕ МАТЧИ
# =========================
def get_matches_text():
    matches_data = api_get(
        f"/players/{ACCOUNT_ID}/recentMatches"
    )

    if not isinstance(matches_data, list) or not matches_data:
        return (
            "🎮 ИСТОРИЯ МАТЧЕЙ\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Не удалось получить матчи."
        )

    hero_names = get_hero_names()
    text = "🎮 ПОСЛЕДНИЕ 10 МАТЧЕЙ\n━━━━━━━━━━━━━━━━━━\n\n"

    for index, match in enumerate(matches_data[:10], 1):
        won = get_match_result(match)
        result = (
            "🟢" if won is True
            else "🔴" if won is False
            else "⚪"
        )
        hero = hero_names.get(
            match.get("hero_id"),
            "Неизвестный герой",
        )
        duration = int(match.get("duration") or 0)
        minutes, seconds = divmod(duration, 60)

        text += (
            f"{index}. {result} {hero}\n"
            f"   ⚔️ K/D/A: {match.get('kills', 0)}/"
            f"{match.get('deaths', 0)}/"
            f"{match.get('assists', 0)}\n"
            f"   ⏱ {minutes}:{seconds:02d}\n\n"
        )

    return text


# =========================
# ГЕРОИ
# =========================
def get_heroes_text():
    heroes = api_get(f"/players/{ACCOUNT_ID}/heroes")

    if not isinstance(heroes, list) or not heroes:
        return (
            "🏅 ТВОИ ГЕРОИ\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Не удалось получить статистику героев."
        )

    hero_names = get_hero_names()
    heroes.sort(
        key=lambda item: int(item.get("games", 0) or 0),
        reverse=True,
    )

    text = "🏅 САМЫЕ ИСПОЛЬЗУЕМЫЕ ГЕРОИ\n━━━━━━━━━━━━━━━━━━\n\n"

    for index, hero in enumerate(heroes[:10], 1):
        hero_name = hero_names.get(
            hero.get("hero_id"),
            "Неизвестный герой",
        )
        games = int(hero.get("games", 0) or 0)
        wins = int(hero.get("win", 0) or 0)
        winrate = wins / games * 100 if games else 0

        text += (
            f"{index}. {hero_name}\n"
            f"   🎮 Игр: {games}\n"
            f"   🟢 Побед: {wins}\n"
            f"   📊 Винрейт: {winrate:.1f}%\n\n"
        )

    return text


# =========================
# TELEGRAM HANDLERS
# =========================
async def send_section(update: Update, text: str):
    if update.callback_query:
        await update.callback_query.edit_message_text(
            text=text,
            reply_markup=back_keyboard(),
            disable_web_page_preview=True,
        )
    elif update.message:
        await update.message.reply_text(
            text,
            reply_markup=back_keyboard(),
            disable_web_page_preview=True,
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await update.message.reply_text(
            "⚔️ DOTA 2 TRACKER\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "ТВОЙ ЛИЧНЫЙ ИГРОВОЙ ПРОФИЛЬ\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Добро пожаловать!\n\n"
            "Здесь собрана твоя игровая статистика:\n"
            "👑 Карточка игрока\n"
            "🎯 Рейтинг и медаль\n"
            "📊 Победы и поражения\n"
            "⚔️ История матчей\n"
            "🏅 Любимые герои\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "ВЫБИРАЙ НУЖНЫЙ РАЗДЕЛ ↓",
            reply_markup=main_keyboard(),
            disable_web_page_preview=True,
        )


async def run_section(update: Update, section_func):
    result = await asyncio.to_thread(section_func)
    await send_section(update, result)


async def card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_card_text)


async def mmr(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_mmr_text)


async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_profile_text)


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_stats_text)


async def last(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_last_text)


async def matches(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_matches_text)


async def heroes_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await run_section(update, get_heroes_text)


async def setmmr(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global MANUAL_MMR

    if update.message:
        try:
            await update.message.delete()
        except Exception:
            pass

    if not context.args:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="Используй: /setmmr 1609",
        )
        return

    try:
        new_mmr = int(context.args[0])
        if not 0 <= new_mmr <= 20000:
            raise ValueError
    except ValueError:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="MMR должен быть числом от 0 до 20000.",
        )
        return

    MANUAL_MMR = new_mmr

    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=f"✅ MMR обновлён: {MANUAL_MMR}",
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "menu":
        await query.edit_message_text(
            "⚔️ DOTA 2 TRACKER\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "ВЫБИРАЙ НУЖНЫЙ РАЗДЕЛ ↓",
            reply_markup=main_keyboard(),
        )
        return

    actions = {
        "card": get_card_text,
        "mmr": get_mmr_text,
        "profile": get_profile_text,
        "stats": get_stats_text,
        "last": get_last_text,
        "matches": get_matches_text,
        "heroes": get_heroes_text,
    }

    action = actions.get(query.data)

    if action is None:
        return

    try:
        result = await asyncio.to_thread(action)

        await query.edit_message_text(
            text=result,
            reply_markup=back_keyboard(),
            disable_web_page_preview=True,
        )

    except Exception:
        logger.exception("Button handler failed")
        await query.message.reply_text(
            "Не удалось загрузить данные. Попробуй ещё раз.",
            reply_markup=main_keyboard(),
        )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error(
        "Unhandled Telegram error",
        exc_info=(
            type(context.error),
            context.error,
            context.error.__traceback__,
        ) if context.error else None,
    )


# =========================
# ЗАПУСК
# =========================
def main():
    if not TOKEN:
        raise RuntimeError(
            "Не задан TELEGRAM_BOT_TOKEN в переменных Railway."
        )

    if not ACCOUNT_ID.isdigit():
        raise RuntimeError(
            "ACCOUNT_ID должен содержать только цифры."
        )

    application = Application.builder().token(TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("setmmr", setmmr))
    application.add_handler(CommandHandler("card", card))
    application.add_handler(CommandHandler("mmr", mmr))
    application.add_handler(CommandHandler("profile", profile))
    application.add_handler(CommandHandler("stats", stats))
    application.add_handler(CommandHandler("last", last))
    application.add_handler(CommandHandler("matches", matches))
    application.add_handler(CommandHandler("heroes", heroes_command))

    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_error_handler(error_handler)

    logger.info("Dota 2 Tracker bot is starting")
    application.run_polling()


if __name__ == "__main__":
    main()
