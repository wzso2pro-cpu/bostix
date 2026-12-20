import asyncio
import logging
import os
from datetime import datetime, timedelta

import asyncpg
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    KeyboardButton,
    ReplyKeyboardMarkup,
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

IMG_WELCOME = "8077A7B9-4D65-4C7C-A132-EED2B259BDCD.jpeg"
IMG_MENU = "D75E53F9-7DD8-4330-B62E-2CFC85E60AF6.jpeg"
IMG_PROFILE = "5889C7EB-C062-4CF8-9FCF-ADB3E51D40A2.jpeg"
IMG_STATS = "A74E9190-0E20-4052-B9AF-72EAF80B0546.jpeg"
IMG_EARN = "AA274688-D287-41E8-9231-77DE4AEAA303.jpeg"
IMG_PROMO = "4F413470-609F-4E67-8279-466A27EB102B.jpeg"
IMG_BONUS = "930C83E0-ABBD-4FF7-910B-81EA312FF18F.jpeg"

REF_REWARD = 1500
DAILY_BONUS = 3000
BONUS_COOLDOWN_HOURS = 24
HOLD_DAYS = 4
RESUB_BLOCK_HOURS = 5
MIN_PRICE = 350
MAX_PRICE = 5000
MIN_ORDER = 5
REFUND_PERCENT = 80
MAX_ACTIVE_TASKS = 5
CHECK_INTERVAL_MINUTES = 30
# ===========================================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
pool: asyncpg.Pool = None
BOT_ID: int = 0

BTN_EARN = "💰 Заработать"
BTN_PROMO = "📣 Продвигать"
BTN_PROFILE = "👤 Профиль"
BTN_STATS = "📊 Статистика"


class PromoStates(StatesGroup):
    waiting_channel = State()
    waiting_price = State()
    waiting_amount = State()


class AddSubsStates(StatesGroup):
    waiting_amount = State()


class AdminStates(StatesGroup):
    waiting_broadcast = State()
    waiting_promo_amount = State()
    waiting_promo_limit = State()


# -------------------- БАЗА ДАННЫХ --------------------
async def init_db():
    global pool, BOT_ID
    pool = await asyncpg.create_pool(
        DATABASE_URL,
        min_size=2,
        max_size=30,
        command_timeout=30,
        max_inactive_connection_lifetime=60,
    )
    me = await bot.get_me()
    BOT_ID = me.id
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
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id SERIAL PRIMARY KEY,
                owner_id BIGINT NOT NULL,
                channel TEXT NOT NULL,
                channel_link TEXT NOT NULL,
                price BIGINT NOT NULL,
                total_count INT NOT NULL,
                done_count INT DEFAULT 0,
                active BOOLEAN DEFAULT TRUE,
                stopped BOOLEAN DEFAULT FALSE,
                bot_admin_ok BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                task_id INT NOT NULL,
                subscribed_at TIMESTAMP DEFAULT NOW(),
                rewarded BOOLEAN DEFAULT FALSE,
                hold_until TIMESTAMP DEFAULT NULL,
                unsubscribed BOOLEAN DEFAULT FALSE,
                resub_block_until TIMESTAMP DEFAULT NULL,
                UNIQUE(user_id, task_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS promos (
                code TEXT PRIMARY KEY,
                amount BIGINT NOT NULL,
                max_uses INT DEFAULT NULL,
                used_count INT DEFAULT 0,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS promo_uses (
                id SERIAL PRIMARY KEY,
                code TEXT NOT NULL,
                user_id BIGINT NOT NULL,
                used_at TIMESTAMP DEFAULT NOW(),
                UNIQUE(code, user_id)
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_active ON tasks(active, stopped, bot_admin_ok, price DESC)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner_id)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_subs_user ON subscriptions(user_id)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_subs_task ON subscriptions(task_id)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_users_created ON users(created_at)")


async def register_user(user_id: int, username: str, referrer_id=None):
    async with pool.acquire() as conn:
        exists = await conn.fetchval("SELECT user_id FROM users WHERE user_id = $1", user_id)
        if not exists:
            await conn.execute(
                "INSERT INTO users (user_id, username, referrer_id, created_at) VALUES ($1, $2, $3, $4)",
                user_id, username, referrer_id, datetime.utcnow(),
            )
        else:
            await conn.execute("UPDATE users SET username = $1 WHERE user_id = $2", username, user_id)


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
            await conn.execute("UPDATE users SET ref_rewarded = TRUE WHERE user_id = $1", user_id)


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
                h, rem = divmod(int(diff.total_seconds()), 3600)
                m, s = divmod(rem, 60)
                return False, f"{h}ч {m}м {s}с", balance
        new_balance = balance + DAILY_BONUS
        await conn.execute(
            "UPDATE users SET balance = $1, last_bonus = $2 WHERE user_id = $3",
            new_balance, now, user_id,
        )
        return True, "24ч 0м 0с", new_balance


async def get_bot_stats():
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT
                (SELECT COUNT(*) FROM users) AS total_users,
                (SELECT COUNT(*) FROM users WHERE created_at >= $1) AS new_today,
                (SELECT COALESCE(SUM(balance), 0) FROM users) AS total_turnover
        """, datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
        return row["total_users"], row["new_today"], row["total_turnover"]


# -------------------- ПРОВЕРКИ --------------------
async def check_channel_sub(channel: str, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
        return member.status in ["member", "administrator", "creator"]
    except Exception:
        return False


async def check_bot_is_admin(channel: str) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=BOT_ID)
        return member.status == "administrator"
    except Exception:
        return False


async def validate_active_tasks_admins():
    """Проверка админов — вызывается только в фоне и при управлении заданием."""
    async with pool.acquire() as conn:
        tasks = await conn.fetch(
            "SELECT id, owner_id, channel, channel_link FROM tasks WHERE active = TRUE AND stopped = FALSE AND bot_admin_ok = TRUE"
        )
    if not tasks:
        return
    checks = await asyncio.gather(*[check_bot_is_admin(t["channel"]) for t in tasks])
    for t, ok in zip(tasks, checks):
        if not ok:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE tasks SET stopped = TRUE, bot_admin_ok = FALSE WHERE id = $1", t["id"]
                )
            try:
                await bot.send_message(
                    t["owner_id"],
                    f"⚠️ <b>ВЫ УДАЛИЛИ БОТА ИЗ АДМИНОВ</b>\n\n"
                    f"Канал: {t['channel_link']}\n"
                    "Верните @bustixbot в администраторы и нажмите «Продолжить» в профиле → «Мои задания».",
                )
            except Exception:
                pass


# -------------------- КЛАВИАТУРЫ --------------------
def main_reply_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_EARN), KeyboardButton(text=BTN_PROMO)],
            [KeyboardButton(text=BTN_PROFILE), KeyboardButton(text=BTN_STATS)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите действие...",
    )


def kb_welcome():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📢 Подписаться на канал", url=CHANNEL_LINK))
    b.row(InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub"))
    return b.as_markup()


def kb_profile():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="daily_bonus"))
    b.row(InlineKeyboardButton(text="📋 Мои задания", callback_data="my_tasks"))
    return b.as_markup()


def kb_bonus_back():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="profile"))
    return b.as_markup()


def kb_stats():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="💬 Чат Bustix", url=CHAT_LINK))
    return b.as_markup()


def kb_earn_refresh():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔄 Обновить", callback_data="earn_refresh"))
    return b.as_markup()


def kb_my_tasks_back():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="profile"))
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


# -------------------- СТАРТ --------------------
@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    username = message.from_user.username or message.from_user.first_name

    args = message.text.split()
    if len(args) > 1 and args[1].startswith("promo_"):
        code = args[1].split("promo_", 1)[1]
        await register_user(user_id, username)
        await activate_promo(message, user_id, code)
        return

    referrer_id = None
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


async def activate_promo(message: types.Message, user_id: int, code: str):
    async with pool.acquire() as conn:
        promo = await conn.fetchrow("SELECT * FROM promos WHERE code = $1", code)
        if not promo:
            await message.answer("❌ Промокод не найден.")
            return
        used = await conn.fetchval("SELECT 1 FROM promo_uses WHERE code = $1 AND user_id = $2", code, user_id)
        if used:
            await message.answer("❌ Вы уже активировали этот промокод.")
            return
        if promo["max_uses"] is not None and promo["used_count"] >= promo["max_uses"]:
            await message.answer("❌ Лимит активаций исчерпан.")
            return
        await conn.execute("INSERT INTO promo_uses (code, user_id) VALUES ($1, $2)", code, user_id)
        await conn.execute("UPDATE promos SET used_count = used_count + 1 WHERE code = $1", code)
        await conn.execute("UPDATE users SET balance = balance + $1 WHERE user_id = $2", promo["amount"], user_id)
    await message.answer(f"🎉 Промокод активирован! Начислено <b>{promo['amount']} BustCoin</b>.")


@dp.callback_query(F.data == "check_sub")
async def process_check_sub(callback: CallbackQuery):
    is_sub = await check_channel_sub(CHANNEL_ID, callback.from_user.id)
    if not is_sub:
        await callback.answer("❌ Вы ещё не подписались на @bustix_news!", show_alert=True)
        return
    await mark_subscribed_and_reward(callback.from_user.id)
    await callback.answer("✅ Подписка подтверждена!")
    try:
        await callback.message.delete()
    except Exception:
        pass
    data = await get_user_data(callback.from_user.id)
    bal = data["balance"] if data else 0
    menu_text = (
        "🎉 <b>Добро пожаловать в Bustix!</b>\n\n"
        f"💰 Ваш баланс: <code>{bal} BustCoin</code>\n\n"
        "🚀 <b>Бот взаимных подписок | @bustixbot</b>\n\n"
        "Выберите действие на клавиатуре ниже 👇"
    )
    await send_photo_with_text(callback, IMG_MENU, menu_text, main_reply_keyboard())


# -------------------- ПРОФИЛЬ --------------------
@dp.message(F.text == BTN_PROFILE)
async def profile_message(message: types.Message, state: FSMContext):
    await state.clear()
    await render_profile(message, message.from_user.id)


@dp.callback_query(F.data == "profile")
async def profile_callback(callback: CallbackQuery):
    await callback.answer()
    await render_profile(callback, callback.from_user.id)


async def render_profile(target, user_id: int):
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
    if isinstance(target, CallbackQuery):
        await edit_photo_caption(target, IMG_PROFILE, profile_text, kb_profile())
    else:
        await send_photo_with_text(target, IMG_PROFILE, profile_text, kb_profile())


# -------------------- БОНУС --------------------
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


# -------------------- СТАТИСТИКА --------------------
@dp.message(F.text == BTN_STATS)
async def stats_message(message: types.Message):
    await render_stats(message)


async def render_stats(target):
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
    if isinstance(target, CallbackQuery):
        await edit_photo_caption(target, IMG_STATS, stats_text, kb_stats())
    else:
        await send_photo_with_text(target, IMG_STATS, stats_text, kb_stats())


# -------------------- ЗАРАБОТОК --------------------
async def show_earn(target):
    user_id = target.from_user.id
    now = datetime.utcnow()
    async with pool.acquire() as conn:
        tasks = await conn.fetch("""
            SELECT t.id, t.channel, t.channel_link, t.price,
                   s.unsubscribed, s.resub_block_until
            FROM tasks t
            LEFT JOIN subscriptions s ON s.task_id = t.id AND s.user_id = $1
            WHERE t.active = TRUE AND t.stopped = FALSE AND t.bot_admin_ok = TRUE
              AND t.done_count < t.total_count
              AND t.owner_id != $1
              AND LOWER(t.channel) != LOWER($3)
              AND (s.id IS NULL OR (s.unsubscribed = TRUE AND (s.resub_block_until IS NULL OR s.resub_block_until <= $2)))
            ORDER BY t.price DESC
            LIMIT 10
        """, user_id, now, CHANNEL_ID)

    if not tasks:
        text = (
            "💰 <b>ЗАРАБОТОК НА ПОДПИСКАХ</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "😕 Сейчас нет доступных заданий. Заходите позже!"
        )
        if isinstance(target, CallbackQuery):
            await edit_photo_caption(target, IMG_EARN, text, kb_earn_refresh())
        else:
            await send_photo_with_text(target, IMG_EARN, text, kb_earn_refresh())
        return

    lines = [
        "💰 <b>ЗАРАБОТОК НА ПОДПИСКАХ</b>",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "💡 <i>Зарабатывай BustCoin подписываясь на каналы пользователей!</i>",
        "",
    ]
    b = InlineKeyboardBuilder()
    for t in tasks:
        lines.append(f"📢 <b>{t['channel']}</b> — <code>{t['price']} BustCoin</code>")
        b.row(
            InlineKeyboardButton(text="📢 Подписаться", url=t["channel_link"]),
            InlineKeyboardButton(text="✅ Проверить", callback_data=f"check_task_{t['id']}"),
        )
    b.row(InlineKeyboardButton(text="🔄 Обновить", callback_data="earn_refresh"))

    if isinstance(target, CallbackQuery):
        await edit_photo_caption(target, IMG_EARN, "\n".join(lines), b.as_markup())
    else:
        await send_photo_with_text(target, IMG_EARN, "\n".join(lines), b.as_markup())


@dp.message(F.text == BTN_EARN)
async def earn_message(message: types.Message):
    await show_earn(message)


@dp.callback_query(F.data == "earn_refresh")
async def earn_refresh(callback: CallbackQuery):
    await callback.answer("🔄 Обновлено")
    await show_earn(callback)


@dp.callback_query(F.data.startswith("check_task_"))
async def process_check_task(callback: CallbackQuery):
    task_id = int(callback.data.split("_")[-1])
    user_id = callback.from_user.id
    now = datetime.utcnow()

    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
        if not task or not task["active"] or task["stopped"] or task["done_count"] >= task["total_count"]:
            await callback.answer("Задание больше недоступно.", show_alert=True)
            return
        if task["owner_id"] == user_id:
            await callback.answer("❌ Нельзя выполнять своё задание!", show_alert=True)
            return
        if task["channel"].lower() == CHANNEL_ID.lower():
            await callback.answer("❌ Это задание нельзя выполнять.", show_alert=True)
            return

        sub = await conn.fetchrow(
            "SELECT * FROM subscriptions WHERE user_id = $1 AND task_id = $2", user_id, task_id
        )

        if sub and sub["unsubscribed"] and sub["resub_block_until"] and now < sub["resub_block_until"]:
            diff = sub["resub_block_until"] - now
            h, rem = divmod(int(diff.total_seconds()), 3600)
            m, s = divmod(rem, 60)
            await callback.answer(f"⏳ Повторная подписка через {h}ч {m}м {s}с", show_alert=True)
            return

        is_sub = await check_channel_sub(task["channel"], user_id)
        if not is_sub:
            if sub and sub["rewarded"] and not sub["unsubscribed"]:
                if sub["hold_until"] and now < sub["hold_until"]:
                    await conn.execute("UPDATE users SET balance = balance - $1 WHERE user_id = $2", task["price"], user_id)
                    await conn.execute(
                        "UPDATE subscriptions SET unsubscribed = TRUE, resub_block_until = $1 WHERE id = $2",
                        now + timedelta(hours=RESUB_BLOCK_HOURS), sub["id"],
                    )
                    await callback.answer("❌ Вы отписались раньше 4 дней! Сумма списана.", show_alert=True)
                else:
                    await conn.execute("UPDATE subscriptions SET unsubscribed = TRUE WHERE id = $1", sub["id"])
                    await callback.answer("❌ Вы не подписаны на канал.", show_alert=True)
            else:
                await callback.answer("❌ Вы не подписаны на канал!", show_alert=True)
            return

        if sub:
            if sub["unsubscribed"]:
                if sub["rewarded"]:
                    await conn.execute("UPDATE users SET balance = balance + $1 WHERE user_id = $2", task["price"], user_id)
                await conn.execute(
                    "UPDATE subscriptions SET unsubscribed = FALSE, resub_block_until = NULL, hold_until = $1 WHERE id = $2",
                    now + timedelta(days=HOLD_DAYS), sub["id"],
                )
                await conn.execute("UPDATE tasks SET done_count = done_count + 1 WHERE id = $1 AND done_count < total_count", task_id)
                await callback.answer("✅ Вы снова подписаны! Бонус возвращён.", show_alert=True)
            else:
                await callback.answer("✅ Вы уже подписаны!", show_alert=True)
            return

        row = await conn.fetchrow("""
            UPDATE tasks SET done_count = done_count + 1
            WHERE id = $1 AND done_count < total_count AND active = TRUE AND stopped = FALSE
            RETURNING done_count, total_count
        """, task_id)
        if not row:
            await callback.answer("Задание уже выполнено.", show_alert=True)
            return

        await conn.execute(
            "INSERT INTO subscriptions (user_id, task_id, subscribed_at, rewarded, hold_until) VALUES ($1, $2, $3, TRUE, $4)",
            user_id, task_id, now, now + timedelta(days=HOLD_DAYS),
        )
        await conn.execute("UPDATE users SET balance = balance + $1 WHERE user_id = $2", task["price"], user_id)
        if row["done_count"] >= row["total_count"]:
            await conn.execute("UPDATE tasks SET active = FALSE WHERE id = $1", task_id)

        await callback.answer(f"✅ Подписка подтверждена! Начислено {task['price']} BustCoin.", show_alert=True)

    await show_earn(callback)


# -------------------- МОИ ЗАДАНИЯ (ТОЛЬКО ИЗ ПРОФИЛЯ) --------------------
async def show_my_tasks(target):
    user_id = target.from_user.id
    async with pool.acquire() as conn:
        tasks = await conn.fetch(
            "SELECT * FROM tasks WHERE owner_id = $1 AND active = TRUE ORDER BY id DESC", user_id
        )

    if not tasks:
        text = "📋 <b>МОИ ЗАДАНИЯ</b>\n━━━━━━━━━━━━━━━━━━\n\n😕 У вас пока нет активных заданий."
        if isinstance(target, CallbackQuery):
            await edit_photo_caption(target, IMG_PROMO, text, kb_my_tasks_back())
        else:
            await send_photo_with_text(target, IMG_PROMO, text, kb_my_tasks_back())
        return

    lines = ["📋 <b>МОИ ЗАДАНИЯ</b>", "━━━━━━━━━━━━━━━━━━", ""]
    b = InlineKeyboardBuilder()
    for t in tasks:
        if not t["bot_admin_ok"]:
            status = "⚠️ Бот не админ"
        elif t["stopped"]:
            status = "⏸ Остановлено"
        else:
            status = "▶️ Активно"
        lines.append(
            f"📢 <b>{t['channel']}</b>\n"
            f"   💰 Цена: {t['price']} | 👥 {t['done_count']}/{t['total_count']} | {status}\n"
        )
        b.row(InlineKeyboardButton(text=f"⚙️ Управление {t['channel']}", callback_data=f"manage_task_{t['id']}"))
    b.row(InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="profile"))

    if isinstance(target, CallbackQuery):
        await edit_photo_caption(target, IMG_PROMO, "\n".join(lines), b.as_markup())
    else:
        await send_photo_with_text(target, IMG_PROMO, "\n".join(lines), b.as_markup())


@dp.callback_query(F.data == "my_tasks")
async def my_tasks_callback(callback: CallbackQuery):
    await callback.answer()
    await show_my_tasks(callback)


@dp.callback_query(F.data.startswith("manage_task_"))
async def process_manage_task(callback: CallbackQuery):
    task_id = int(callback.data.split("_")[-1])
    user_id = callback.from_user.id
    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1 AND owner_id = $2", task_id, user_id)
    if not task:
        await callback.answer("Задание не найдено.", show_alert=True)
        return

    # Проверку админа делаем только если задача не помечена как «бот не админ»
    if task["bot_admin_ok"]:
        is_admin = await check_bot_is_admin(task["channel"])
        if not is_admin:
            async with pool.acquire() as conn:
                await conn.execute("UPDATE tasks SET stopped = TRUE, bot_admin_ok = FALSE WHERE id = $1", task_id)
            task = dict(task)
            task["stopped"] = True
            task["bot_admin_ok"] = False
    else:
        is_admin = False

    admin_status = "✅ Бот админ" if is_admin else "⚠️ Бот не админ"
    text = (
        f"⚙️ <b>УПРАВЛЕНИЕ ЗАДАНИЕМ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"📢 Канал: <b>{task['channel']}</b>\n"
        f"🔗 Ссылка: {task['channel_link']}\n"
        f"💰 Цена за 1: <code>{task['price']} BustCoin</code>\n"
        f"👥 Выполнено: <code>{task['done_count']}/{task['total_count']}</code>\n"
        f"📌 Статус: {'⏸ Остановлено' if task['stopped'] else '▶️ Активно'}\n"
        f"🤖 {admin_status}\n"
    )

    b = InlineKeyboardBuilder()
    if not is_admin:
        b.row(InlineKeyboardButton(text="▶️ Продолжить (проверить админа)", callback_data=f"resume_task_{task_id}"))
    elif task["stopped"]:
        b.row(InlineKeyboardButton(text="▶️ Продолжить", callback_data=f"resume_task_{task_id}"))
    else:
        b.row(InlineKeyboardButton(text="⏸ Остановить", callback_data=f"stop_task_{task_id}"))
    b.row(InlineKeyboardButton(text="➕ Добавить подписчиков", callback_data=f"add_subs_{task_id}"))
    b.row(InlineKeyboardButton(text="🗑 Удалить задание", callback_data=f"delete_task_{task_id}"))
    b.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="my_tasks"))

    await edit_photo_caption(callback, IMG_PROMO, text, b.as_markup())


@dp.callback_query(F.data.startswith("stop_task_"))
async def process_stop_task(callback: CallbackQuery):
    task_id = int(callback.data.split("_")[-1])
    async with pool.acquire() as conn:
        await conn.execute("UPDATE tasks SET stopped = TRUE WHERE id = $1 AND owner_id = $2", task_id, callback.from_user.id)
    await callback.answer("⏸ Задание остановлено.")
    await process_manage_task(callback)


@dp.callback_query(F.data.startswith("resume_task_"))
async def process_resume_task(callback: CallbackQuery):
    task_id = int(callback.data.split("_")[-1])
    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1 AND owner_id = $2", task_id, callback.from_user.id)
        if not task:
            await callback.answer("Задание не найдено.", show_alert=True)
            return
        is_admin = await check_bot_is_admin(task["channel"])
        if not is_admin:
            await callback.answer("❌ Бот не админ канала! Верните бота в админы.", show_alert=True)
            return
        await conn.execute("UPDATE tasks SET stopped = FALSE, bot_admin_ok = TRUE WHERE id = $1", task_id)
    await callback.answer("▶️ Задание возобновлено.")
    await process_manage_task(callback)


@dp.callback_query(F.data.startswith("delete_task_"))
async def process_delete_task(callback: CallbackQuery):
    task_id = int(callback.data.split("_")[-1])
    user_id = callback.from_user.id
    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1 AND owner_id = $2", task_id, user_id)
        if not task:
            await callback.answer("Задание не найдено.", show_alert=True)
            return
        remaining = task["total_count"] - task["done_count"]
        refund = int(remaining * task["price"] * REFUND_PERCENT / 100)
        await conn.execute("UPDATE users SET balance = balance + $1 WHERE user_id = $2", refund, user_id)
        await conn.execute("DELETE FROM tasks WHERE id = $1", task_id)
    await callback.answer(f"🗑 Удалено. Возвращено {refund} BustCoin (80%).", show_alert=True)
    await show_my_tasks(callback)


@dp.callback_query(F.data.startswith("add_subs_"))
async def process_add_subs(callback: CallbackQuery, state: FSMContext):
    task_id = int(callback.data.split("_")[-1])
    user_id = callback.from_user.id
    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1 AND owner_id = $2", task_id, user_id)
        user = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
    if not task:
        await callback.answer("Задание не найдено.", show_alert=True)
        return
    max_available = user["balance"] // task["price"]
    if max_available < 1:
        await callback.answer("Недостаточно средств.", show_alert=True)
        return
    await state.set_state(AddSubsStates.waiting_amount)
    await state.update_data(task_id=task_id)
    sent = await callback.message.answer(
        f"➕ <b>ДОБАВЛЕНИЕ ПОДПИСЧИКОВ</b>\n\n"
        f"💰 Баланс: <code>{user['balance']} BustCoin</code>\n"
        f"💵 Цена за 1: <code>{task['price']} BustCoin</code>\n"
        f"👥 Доступно: <b>{max_available}</b>\n\n"
        "Введите количество:"
    )
    await state.update_data(prompt_msg_id=sent.message_id)
    await callback.answer()


@dp.message(AddSubsStates.waiting_amount)
async def process_add_subs_amount(message: types.Message, state: FSMContext):
    data = await state.get_data()
    prompt_id = data.get("prompt_msg_id")
    try:
        amount = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите число.")
        return
    task_id = data["task_id"]
    user_id = message.from_user.id
    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1 AND owner_id = $2", task_id, user_id)
        user = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
    if not task:
        await state.clear()
        await message.answer("Задание не найдено.")
        return
    cost = amount * task["price"]
    if amount < 1 or cost > user["balance"]:
        await message.answer("❌ Недостаточно средств или неверное количество.")
        return
    async with pool.acquire() as conn:
        await conn.execute("UPDATE users SET balance = balance - $1 WHERE user_id = $2", cost, user_id)
        await conn.execute("UPDATE tasks SET total_count = total_count + $1 WHERE id = $2", amount, task_id)
    await state.clear()
    for mid in (prompt_id, message.message_id):
        if mid:
            try:
                await bot.delete_message(message.chat.id, mid)
            except Exception:
                pass
    await message.answer(f"✅ Добавлено {amount} подписчиков! Списано {cost} BustCoin.")


# -------------------- ПРОДВИЖЕНИЕ --------------------
@dp.message(F.text == BTN_PROMO)
async def promo_message(message: types.Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    async with pool.acquire() as conn:
        cnt = await conn.fetchval("SELECT COUNT(*) FROM tasks WHERE owner_id = $1 AND active = TRUE", user_id)
    if cnt >= MAX_ACTIVE_TASKS:
        await message.answer(f"❌ У вас уже {MAX_ACTIVE_TASKS} активных заданий (максимум).")
        return
    text = (
        "📣 <b>ПРОДВИЖЕНИЕ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Чтобы создать задание, добавьте бота <b>@bustixbot</b> в администраторы вашего канала или группы.\n\n"
        "После добавления отправьте <b>@username</b> или ссылку на канал/группу."
    )
    await send_photo_with_text(message, IMG_PROMO, text)
    await state.set_state(PromoStates.waiting_channel)


@dp.message(PromoStates.waiting_channel)
async def promo_channel(message: types.Message, state: FSMContext):
    text = message.text.strip()
    channel = None
    if text.startswith("https://t.me/"):
        channel = "@" + text.split("https://t.me/")[-1].split("/")[0]
    elif text.startswith("@"):
        channel = text
    else:
        await message.answer("❌ Введите @username или ссылку вида https://t.me/username")
        return

    if channel.lower() == CHANNEL_ID.lower():
        await message.answer("❌ Нельзя использовать канал @bustix_news.")
        return

    is_admin = await check_bot_is_admin(channel)
    if not is_admin:
        await message.answer(f"❌ Бот не админ в {channel}. Добавьте @bustixbot в администраторы.")
        return

    prompt = await message.answer(
        f"✅ Канал <b>{channel}</b> подтверждён!\n\n"
        f"💰 Введите цену за 1 подписчика ({MIN_PRICE}–{MAX_PRICE} BustCoin):"
    )
    await state.update_data(channel=channel, prompt_msg_id=prompt.message_id)
    await state.set_state(PromoStates.waiting_price)
    try:
        await message.delete()
    except Exception:
        pass


@dp.message(PromoStates.waiting_price)
async def promo_price(message: types.Message, state: FSMContext):
    data = await state.get_data()
    prev_prompt = data.get("prompt_msg_id")
    try:
        price = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите число.")
        return
    if price < MIN_PRICE or price > MAX_PRICE:
        await message.answer(f"❌ Цена должна быть от {MIN_PRICE} до {MAX_PRICE}.")
        return

    user_id = message.from_user.id
    async with pool.acquire() as conn:
        user = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
    available = user["balance"] // price
    if available < MIN_ORDER:
        await message.answer(f"❌ Недостаточно средств. Доступно {available}, минимум {MIN_ORDER}.")
        return

    for mid in (prev_prompt, message.message_id):
        if mid:
            try:
                await bot.delete_message(message.chat.id, mid)
            except Exception:
                pass

    sent = await message.answer(
        f"💰 Цена: <b>{price} BustCoin</b> за 1.\n"
        f"👥 Доступно на баланс: <b>{available}</b>\n\n"
        f"Введите количество подписчиков (минимум {MIN_ORDER}):"
    )
    await state.update_data(price=price, prompt_msg_id=sent.message_id)
    await state.set_state(PromoStates.waiting_amount)


@dp.message(PromoStates.waiting_amount)
async def promo_amount(message: types.Message, state: FSMContext):
    data = await state.get_data()
    prev_prompt = data.get("prompt_msg_id")
    try:
        amount = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите число.")
        return
    if amount < MIN_ORDER:
        await message.answer(f"❌ Минимум {MIN_ORDER}.")
        return

    price = data["price"]
    channel = data["channel"]
    user_id = message.from_user.id
    cost = price * amount

    async with pool.acquire() as conn:
        user = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
    if user["balance"] < cost:
        await message.answer("❌ Недостаточно средств.")
        return

    for mid in (prev_prompt, message.message_id):
        if mid:
            try:
                await bot.delete_message(message.chat.id, mid)
            except Exception:
                pass

    await state.update_data(amount=amount, cost=cost)
    await state.set_state(None)

    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="✅ Подтвердить", callback_data="promo_confirm"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data="promo_cancel"),
    )
    await message.answer(
        f"📋 <b>ПОДТВЕРЖДЕНИЕ ЗАДАНИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"📢 Канал: <b>{channel}</b>\n"
        f"💰 Цена за 1: <code>{price} BustCoin</code>\n"
        f"👥 Количество: <code>{amount}</code>\n"
        f"💸 Итого: <code>{cost} BustCoin</code>\n\n"
        "Подтвердите создание:",
        reply_markup=b.as_markup(),
    )


@dp.callback_query(F.data == "promo_cancel")
async def promo_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer("Отклонено.")
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer("❌ Создание задания отменено. Выберите действие 👇", reply_markup=main_reply_keyboard())


@dp.callback_query(F.data == "promo_confirm")
async def promo_confirm(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data or "amount" not in data:
        await callback.answer("Данные устарели.", show_alert=True)
        return
    channel = data["channel"]
    price = data["price"]
    amount = data["amount"]
    cost = data["cost"]
    user_id = callback.from_user.id

    async with pool.acquire() as conn:
        user = await conn.fetchrow("SELECT balance FROM users WHERE user_id = $1", user_id)
        if user["balance"] < cost:
            await callback.answer("Недостаточно средств.", show_alert=True)
            await state.clear()
            return
        await conn.execute("UPDATE users SET balance = balance - $1 WHERE user_id = $2", cost, user_id)
        channel_link = f"https://t.me/{channel.replace('@', '')}"
        await conn.execute(
            "INSERT INTO tasks (owner_id, channel, channel_link, price, total_count) VALUES ($1, $2, $3, $4, $5)",
            user_id, channel, channel_link, price, amount,
        )

    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer("✅ Задание создано!")
    await callback.message.answer(
        f"✅ Задание на канал <b>{channel}</b> создано!\n"
        f"👥 Количество: <b>{amount}</b>\n💰 Списано: <b>{cost} BustCoin</b>",
        reply_markup=main_reply_keyboard(),
    )


# -------------------- АДМИН-ПАНЕЛЬ --------------------
@dp.message(Command("admin"))
async def cmd_admin(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📢 Рассылка", callback_data="admin_broadcast"))
    b.row(InlineKeyboardButton(text="🎟 Создать промокод", callback_data="admin_promo_create"))
    await message.answer("🛠 <b>АДМИН-ПАНЕЛЬ</b>\n\nВыберите действие:", reply_markup=b.as_markup())


@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.answer()
    await state.set_state(AdminStates.waiting_broadcast)
    await callback.message.answer("📢 Введите текст рассылки (HTML разрешён):")


@dp.message(AdminStates.waiting_broadcast)
async def admin_broadcast_send(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text
    await state.clear()
    async with pool.acquire() as conn:
        users = await conn.fetch("SELECT user_id FROM users")
    sent = failed = 0
    for u in users:
        try:
            await bot.send_message(u["user_id"], text)
            sent += 1
        except Exception:
            failed += 1
    await message.answer(f"✅ Рассылка завершена.\nОтправлено: {sent}\nОшибок: {failed}")


@dp.callback_query(F.data == "admin_promo_create")
async def admin_promo_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.answer()
    await state.set_state(AdminStates.waiting_promo_amount)
    await callback.message.answer("🎟 Введите сумму промокода (BustCoin):")


@dp.message(AdminStates.waiting_promo_amount)
async def admin_promo_amount(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    try:
        amount = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите число.")
        return
    await state.update_data(amount=amount)
    await state.set_state(AdminStates.waiting_promo_limit)
    await message.answer("🎟 Введите лимит активаций (0 = без лимита):")


@dp.message(AdminStates.waiting_promo_limit)
async def admin_promo_limit(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    try:
        limit = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите число.")
        return
    data = await state.get_data()
    amount = data["amount"]
    max_uses = None if limit <= 0 else limit
    code = f"BUSTIX{int(datetime.utcnow().timestamp())}"[-10:].upper()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO promos (code, amount, max_uses) VALUES ($1, $2, $3)",
            code, amount, max_uses,
        )
    await state.clear()
    link = f"https://t.me/{BOT_USERNAME}?start=promo_{code}"
    await message.answer(
        f"🎟 <b>ПРОМОКОД СОЗДАН!</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🔑 Код: <code>{code}</code>\n"
        f"💰 Сумма: <code>{amount} BustCoin</code>\n"
        f"👥 Лимит: {'без лимита' if max_uses is None else max_uses}\n\n"
        f"🔗 Ссылка для активации:\n<code>{link}</code>"
    )


# -------------------- ФОНОВАЯ ПРОВЕРКА --------------------
async def background_task_checker():
    while True:
        try:
            await validate_active_tasks_admins()

            async with pool.acquire() as conn:
                subs = await conn.fetch("""
                    SELECT s.*, t.channel, t.price
                    FROM subscriptions s
                    JOIN tasks t ON t.id = s.task_id
                    WHERE s.rewarded = TRUE AND s.unsubscribed = FALSE
                """)
            now = datetime.utcnow()
            for s in subs:
                is_sub = await check_channel_sub(s["channel"], s["user_id"])
                if not is_sub:
                    if s["hold_until"] and now < s["hold_until"]:
                        async with pool.acquire() as conn:
                            await conn.execute(
                                "UPDATE users SET balance = balance - $1 WHERE user_id = $2",
                                s["price"], s["user_id"],
                            )
                            await conn.execute(
                                "UPDATE subscriptions SET unsubscribed = TRUE, resub_block_until = $1 WHERE id = $2",
                                now + timedelta(hours=RESUB_BLOCK_HOURS), s["id"],
                            )
                        try:
                            await bot.send_message(
                                s["user_id"],
                                f"❌ Вы отписались от {s['channel']} раньше 4 дней! "
                                f"Сумма {s['price']} BustCoin списана. Подпишитесь обратно, чтобы вернуть.",
                            )
                        except Exception:
                            pass
                    else:
                        async with pool.acquire() as conn:
                            await conn.execute(
                                "UPDATE subscriptions SET unsubscribed = TRUE WHERE id = $1", s["id"]
                            )
                        try:
                            await bot.send_message(
                                s["user_id"],
                                f"ℹ️ Вы можете не подписываться на {s['channel']} — 4 дня прошли, баланс не будет списан.",
                            )
                        except Exception:
                            pass
        except Exception as e:
            logging.error(f"Ошибка фоновой проверки: {e}")
        await asyncio.sleep(CHECK_INTERVAL_MINUTES * 60)


# -------------------- HTTP-СЕРВЕР --------------------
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
    logging.info(f"HTTP-сервер на порту {port}")


# -------------------- ЗАПУСК --------------------
async def main():
    await init_db()
    await start_web_server()
    asyncio.create_task(background_task_checker())
    logging.info("Бот Bustix запущен 24/7 (Render + UptimeRobot + Neon)...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
