import asyncio
import logging
import os
from datetime import datetime, timedelta

import asyncpg
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ==================== ВСЕ ДАННЫЕ В КОДЕ ====================
BOT_TOKEN = "9094026703:AAGbYLVZzlFomglxuJ2HPQbAMF-W6iU4kdo"
CHANNEL_ID = "@bustix_news"
CHANNEL_LINK = "https://t.me/bustix_news"
CHAT_LINK = "https://t.me/chat_bustix"
BOT_USERNAME = "bustixbot"
ADMIN_ID = 8698662234

DATABASE_URL = "postgresql://neondb_owner:npg_D6xWqk7sdMyz@ep-dry-bird-bomasbtw-pooler.c-11.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"

# Картинки лежат РЯДОМ с main.py (точные имена из репозитория GitHub)
IMG_WELCOME = "8077A7B9-4D65-4C7C-A132-EED2B259BDCD.jpeg"   # Добро пожаловать
IMG_MENU = "D75E53F9-7DD8-4330-B62E-2CFC85E60AF6.jpeg"      # Главное меню
IMG_PROFILE = "5889C7EB-C062-4CF8-9FCF-ADB3E51D40A2.jpeg"   # Профиль
IMG_STATS = "A74E9190-0E20-4052-B9AF-72EAF80B0546.jpeg"     # Статистика
IMG_EARN = "AA274688-D287-41E8-9231-77DE4AEAA303.jpeg"      # Заработок на подписках
IMG_PROMO = "4F413470-609F-4E67-8279-466A27EB102B.jpeg"     # Продвижение
IMG_BONUS = "930C83E0-ABBD-4FF7-910B-81EA312FF18F.jpeg"     # Ежедневный бонус

REF_REWARD = 1500
DAILY_BONUS = 3000
BONUS_COOLDOWN_HOURS = 24
# ===========================================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
pool: asyncpg.Pool = None


# -------------------- БАЗА ДАННЫХ (NEON POSTGRESQL) --------------------
async def init_db():
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                balance BIGINT DEFAULT 0,
                referrer_id BIGINT DEFAULT NULL,
                ref_rewarded BOOLEAN DEFAULT FALSE,
                subscribed BOOLEAN DEFAULT FALSE,
                last_bonus TIMESTAMP DEFAULT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)


async def register_user(user_id: int, username: str, referrer_id=None):
    async with pool.acquire() as conn:
        exists = await conn.fetchval("SELECT user_id FROM users WHERE user_id = $1", user_id)
        if not exists:
            await conn.execute(
                "INSERT INTO users (user_id, username, referrer_id, created_at) VALUES ($1, $2, $3, $4)",
                user_id, username, referrer_id, datetime.utcnow(),
            )
        else:
            await conn.execute(
                "UPDATE users SET username = $1 WHERE user_id = $2", username, user_id
            )


async def mark_subscribed_and_reward(user_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT referrer_id, ref_rewarded FROM users WHERE user_id = $1", user_id
        )
        await conn.execute("UPDATE users SET subscribed = TRUE WHERE user_id = $1", user_id)
        if row and row["referrer_id"] and not row["ref_rewarded"]:
            await conn.execute(
                "UPDATE users SET balance = balance + $1 WHERE user_id = $2",
                REF_REWARD, row["referrer_id"],
            )
            await conn.execute(
                "UPDATE users SET ref_rewarded = TRUE WHERE user_id = $1", user_id
            )
            return row["referrer_id"]
    return None


async def get_user_data(user_id: int):
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT username, balance, last_bonus FROM users WHERE user_id = $1", user_id
        )


async def claim_daily_bonus(user_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT balance, last_bonus FROM users WHERE user_id = $1", user_id
        )
        now = datetime.utcnow()
        if not row:
            return False, "0ч 0м 0с", 0

        balance, last_bonus = row["balance"], row["last_bonus"]
        if last_bonus:
            next_available = last_bonus + timedelta(hours=BONUS_COOLDOWN_HOURS)
            if now < next_available:
                diff = next_available - now
                hours, rem = divmod(int(diff.total_seconds()), 3600)
                minutes, seconds = divmod(rem, 60)
                return False, f"{hours}ч {minutes}м {seconds}с", balance

        new_balance = balance + DAILY_BONUS
        await conn.execute(
            "UPDATE users SET balance = $1, last_bonus = $2 WHERE user_id = $3",
            new_balance, now, user_id,
        )
        return True, "24ч 0м 0с", new_balance


async def get_bot_stats():
    async with pool.acquire() as conn:
        total_users = await conn.fetchval("SELECT COUNT(*) FROM users")
        today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        new_today = await conn.fetchval(
            "SELECT COUNT(*) FROM users WHERE created_at >= $1", today_start
        )
        total_turnover = await conn.fetchval("SELECT COALESCE(SUM(balance), 0) FROM users")
        return total_users, new_today, total_turnover


# -------------------- ПРОВЕРКА ПОДПИСКИ --------------------
async def check_subscription(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
        return member.status in ["member", "administrator", "creator"]
    except Exception as e:
        logging.error(f"Ошибка проверки подписки: {e}")
        return False


# -------------------- КЛАВИАТУРЫ --------------------
def kb_welcome():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📢 Подписаться на канал", url=CHANNEL_LINK))
    b.row(InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub"))
    return b.as_markup()


def kb_main_menu():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="👤 Профиль", callback_data="profile"))
    b.row(InlineKeyboardButton(text="📊 Статистика", callback_data="stats"))
    b.row(InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="daily_bonus"))
    return b.as_markup()


def kb_profile():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="daily_bonus"))
    b.row(InlineKeyboardButton(text="⬅️ В главное меню", callback_data="main_menu"))
    return b.as_markup()


def kb_bonus_back():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="profile"))
    return b.as_markup()


def kb_stats():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="💬 Чат Bustix", url=CHAT_LINK))
    b.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="main_menu"))
    return b.as_markup()


# -------------------- ОТПРАВКА / РЕДАКТИРОВАНИЕ --------------------
async def send_photo_with_text(target, photo_path: str, text: str, reply_markup=None):
    try:
        photo = FSInputFile(photo_path)
        if isinstance(target, CallbackQuery):
            await target.message.answer_photo(photo=photo, caption=text, reply_markup=reply_markup)
        else:
            await target.answer_photo(photo=photo, caption=text, reply_markup=reply_markup)
    except Exception as e:
        logging.error(f"Не найдена картинка {photo_path}: {e}")
        if isinstance(target, CallbackQuery):
            await target.message.answer(text, reply_markup=reply_markup)
        else:
            await target.answer(text, reply_markup=reply_markup)


async def edit_photo_caption(callback: CallbackQuery, photo_path: str, text: str, reply_markup=None):
    try:
        await callback.message.edit_caption(caption=text, reply_markup=reply_markup)
    except Exception:
        await send_photo_with_text(callback, photo_path, text, reply_markup)


# -------------------- ХЕНДЛЕРЫ --------------------
@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    username = message.from_user.username or message.from_user.first_name

    referrer_id = None
    args = message.text.split()
    if len(args) > 1 and args[1].startswith("ref_"):
        try:
            ref_id = int(args[1].split("_")[1])
            if ref_id != user_id:
                referrer_id = ref_id
        except ValueError:
            pass

    await register_user(user_id, username, referrer_id)

    welcome_text = (
        "👋 <b>Привет! Рады видеть тебя в Bustix!</b>\n\n"
        "Мы стараемся делать бота максимально полезным и бесплатным. "
        "Единственное условие — подписка на наш канал. Там мы публикуем новости, "
        "обновления и полезные материалы.\n\n"
        "✨ <i>Подпишись, нажми «Я подписался» — и поехали!</i>"
    )
    await send_photo_with_text(message, IMG_WELCOME, welcome_text, kb_welcome())


@dp.callback_query(F.data == "check_sub")
async def process_check_sub(callback: CallbackQuery):
    is_sub = await check_subscription(callback.from_user.id)
    if not is_sub:
        await callback.answer("❌ Вы ещё не подписались на @bustix_news!", show_alert=True)
        return

    await mark_subscribed_and_reward(callback.from_user.id)
    await callback.answer("✅ Подписка подтверждена!")
    try:
        await callback.message.delete()
    except Exception:
        pass

    menu_text = (
        "🎉 <b>Добро пожаловать в Bustix!</b>\n\n"
        "🚀 <b>Бот взаимных подписок | @bustixbot</b>\n\n"
        "Выберите нужный раздел ниже:"
    )
    await send_photo_with_text(callback, IMG_MENU, menu_text, kb_main_menu())


@dp.callback_query(F.data == "main_menu")
async def process_main_menu(callback: CallbackQuery):
    await callback.answer()
    try:
        await callback.message.delete()
    except Exception:
        pass
    menu_text = (
        "🏠 <b>Главное меню</b>\n\n"
        "🚀 <b>Бот взаимных подписок | @bustixbot</b>\n\n"
        "Выберите действие:"
    )
    await send_photo_with_text(callback, IMG_MENU, menu_text, kb_main_menu())


@dp.callback_query(F.data == "profile")
async def process_profile(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    data = await get_user_data(user_id)
    username = f"@{data['username']}" if data and data["username"] else "Без имени"
    balance = data["balance"] if data else 0

    ref_link = f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"
    profile_text = (
        "👤 <b>ВАШ ПРОФИЛЬ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 <b>Ник:</b> {username}\n"
        f"💰 <b>Баланс:</b> <code>{balance} BustCoin</code>\n\n"
        "🔗 <b>Ваша реферальная ссылка:</b>\n"
        f"<code>{ref_link}</code>\n\n"
        f"🎁 За каждого приглашенного друга вы получаете <b>+{REF_REWARD} BustCoin</b> "
        "на баланс (начисляется после его подписки на канал).\n\n"
        "🚀 <i>Бот взаимных подписок | @bustixbot</i>"
    )
    await edit_photo_caption(callback, IMG_PROFILE, profile_text, kb_profile())


@dp.callback_query(F.data == "daily_bonus")
async def process_daily_bonus(callback: CallbackQuery):
    success, time_left, new_balance = await claim_daily_bonus(callback.from_user.id)

    if success:
        await callback.answer(f"🎉 Вам начислено {DAILY_BONUS} BustCoin!", show_alert=True)
        bonus_text = (
            "🎁 <b>ЕЖЕДНЕВНЫЙ БОНУС ПОЛУЧЕН!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"💰 Вам начислено <b>{DAILY_BONUS} BustCoin</b> на баланс!\n"
            f"📊 Ваш текущий баланс: <code>{new_balance} BustCoin</code>\n\n"
            f"⏳ Приходите через <b>{time_left}</b> за новым бонусом!\n\n"
            "🚀 <i>Бот взаимных подписок | @bustixbot</i>"
        )
    else:
        await callback.answer("⏳ Бонус уже получен сегодня!", show_alert=True)
        bonus_text = (
            "⏳ <b>ВЫ УЖЕ ПОЛУЧАЛИ БОНУС СЕГОДНЯ</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"⏰ Приходите через: <b>{time_left}</b>\n"
            f"💰 Ваш текущий баланс: <code>{new_balance} BustCoin</code>\n\n"
            "🚀 <i>Бот взаимных подписок | @bustixbot</i>"
        )
    await edit_photo_caption(callback, IMG_BONUS, bonus_text, kb_bonus_back())


@dp.callback_query(F.data == "stats")
async def process_stats(callback: CallbackQuery):
    await callback.answer()
    total_users, new_today, total_turnover = await get_bot_stats()
    stats_text = (
        "📊 <b>СТАТИСТИКА BUSTIX</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 <b>Всего пользователей:</b> <code>{total_users}</code>\n"
        f"🆕 <b>Новых за сегодня:</b> <code>{new_today}</code>\n"
        f"💸 <b>Оборот валюты в боте:</b> <code>{total_turnover} BustCoin</code>\n\n"
        "💬 <i>Общение и обмен опытом — в нашем чате Bustix:</i>\n"
        "🚀 <b>Бот взаимных подписок | @bustixbot</b>"
    )
    await edit_photo_caption(callback, IMG_STATS, stats_text, kb_stats())


# -------------------- HTTP-СЕРВЕР ДЛЯ UPTIMEROBOT --------------------
async def handle_ping(request):
    return web.Response(text="OK", status=200)


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_ping)
    app.router.add_get("/health", handle_ping)

    port = int(os.environ.get("PORT", 10000))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"HTTP-сервер для UptimeRobot запущен на порту {port}")


# -------------------- ЗАПУСК --------------------
async def main():
    await init_db()
    await start_web_server()
    logging.info("Бот Bustix запущен 24/7 (Render + UptimeRobot + Neon)...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
