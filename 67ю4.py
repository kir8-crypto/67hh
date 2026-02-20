import asyncio
import logging
import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    BotCommand
)
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.storage.memory import MemoryStorage

# ================= CONFIG =================
BOT_TOKEN = "8506222947:AAEj-YZQXgyqbBaKciTKpU_R9JZ771xkrOc"            # замените на свой токен
ADMIN_ID = 5507244316                    # ваш ID
SUPPORT_CONTACT = "@oSupport01"           # контакт поддержки

# ID канала для отзывов (замените на реальный chat_id, например -1001234567890)
REVIEWS_CHANNEL_ID = None                 # пока None, отзывы будут приходить админу

# Список ID, которым разрешена команда фейк-оплаты /61
FAKE_PAY_USERS = [ADMIN_ID]               # можно добавить другие ID
# ==========================================

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# ================= DATABASE =================

async def init_db():
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            balance REAL DEFAULT 0,
            frozen REAL DEFAULT 0,
            registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            is_blocked INTEGER DEFAULT 0
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS deals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            creator INTEGER,
            partner INTEGER,
            amount REAL,
            currency TEXT,
            gift_link TEXT,
            description TEXT,
            status TEXT,
            payment_method TEXT,
            payment_details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS wallets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            type TEXT,
            details TEXT,
            is_default INTEGER DEFAULT 0,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action TEXT,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS drafts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            amount REAL,
            currency TEXT,
            gift_link TEXT,
            description TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """)
        await db.commit()

    async with aiosqlite.connect("bot.db") as db:
        default_settings = {
            "commission": "0.02",
            "currencies": "RUB,EUR,USD,UZS,KGS,KZT,IDR,UAH,BYN,USDT,TON,STARS",
            "support_contact": SUPPORT_CONTACT
        }
        for key, value in default_settings.items():
            await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))
        await db.commit()

# ================= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =================

async def log_action(user_id: int, action: str, details: str = ""):
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("INSERT INTO logs (user_id, action, details) VALUES (?, ?, ?)", (user_id, action, details))
        await db.commit()

async def safe_send_message(user_id: int, text: str, **kwargs):
    try:
        await bot.send_message(user_id, text, **kwargs)
    except Exception as e:
        logger.warning(f"Не удалось отправить сообщение пользователю {user_id}: {e}")

async def get_user(user_id: int):
    async with aiosqlite.connect("bot.db") as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

async def register_user(message: Message):
    user = message.from_user
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("""
            INSERT OR IGNORE INTO users (id, username, first_name, last_name)
            VALUES (?, ?, ?, ?)
        """, (user.id, user.username, user.first_name, user.last_name))
        await db.commit()
    await log_action(user.id, "register", "Пользователь зарегистрировался")

async def get_setting(key: str) -> str:
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row[0] if row else ""

async def get_user_wallets(user_id: int):
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT id, type, details, is_default FROM wallets WHERE user_id=? ORDER BY is_default DESC",
            (user_id,)
        )
        rows = await cur.fetchall()
    return rows

async def add_wallet(user_id: int, wtype: str, details: str) -> bool:
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT id FROM wallets WHERE user_id=? AND type=? AND details=?",
            (user_id, wtype, details)
        )
        if await cur.fetchone():
            return False
        await db.execute(
            "INSERT INTO wallets (user_id, type, details) VALUES (?,?,?)",
            (user_id, wtype, details)
        )
        await db.commit()
        await log_action(user_id, "add_wallet", f"Тип: {wtype}, детали: {details}")
        return True

async def set_default_wallet(user_id: int, wallet_id: int):
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("UPDATE wallets SET is_default=0 WHERE user_id=?", (user_id,))
        await db.execute("UPDATE wallets SET is_default=1 WHERE id=?", (wallet_id,))
        await db.commit()

async def delete_wallet(user_id: int, wallet_id: int):
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("DELETE FROM wallets WHERE id=? AND user_id=?", (wallet_id, user_id))
        await db.commit()

# ================= МЕНЮ =================

def main_menu(is_admin: bool = False):
    kb = [
        [InlineKeyboardButton(text="📝 Создать сделку", callback_data="create_deal")],
        [InlineKeyboardButton(text="👛 Мои реквизиты", callback_data="wallets")],
        [InlineKeyboardButton(text="💰 Баланс", callback_data="balance")],
        [InlineKeyboardButton(text="📞 Поддержка", callback_data="support")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)

def wallets_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ TON", callback_data="add_wallet_ton"),
         InlineKeyboardButton(text="➕ Карта", callback_data="add_wallet_card"),
         InlineKeyboardButton(text="➕ Stars", callback_data="add_wallet_stars")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
    ])

def currency_keyboard():
    currencies = [
        "RUB", "EUR", "UZS", "KGS", "KZT", "IDR", "UAH", "BYN",
        "USDT", "TON", "STARS"
    ]
    rows = []
    row = []
    for cur in currencies:
        row.append(InlineKeyboardButton(text=cur, callback_data=f"currency_{cur}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def rating_keyboard(deal_id: int, role: str):
    """Клавиатура для оценки от 1 до 5"""
    buttons = []
    for i in range(1, 6):
        buttons.append(InlineKeyboardButton(text=f"{i} ⭐", callback_data=f"rate_{deal_id}_{role}_{i}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])

# ================= FSM СОСТОЯНИЯ =================

class WalletInput(StatesGroup):
    details = State()

class Deal(StatesGroup):
    currency = State()
    amount = State()
    gift_link = State()
    confirm_gift = State()
    description = State()
    wallet = State()

class ReviewState(StatesGroup):
    waiting_for_comment = State()  # ожидание текстового отзыва после оценки

# ================= БАЛАНС =================

@dp.callback_query(F.data == "balance")
async def balance(call: CallbackQuery):
    user = await get_user(call.from_user.id)
    if not user:
        await call.answer("Пользователь не найден")
        return
    await call.message.edit_text(
        f"💰 **Ваш баланс**\n\n"
        f"Доступно: {user['balance']}\n"
        f"Заморожено: {user['frozen']}",
        reply_markup=main_menu(is_admin=(call.from_user.id == ADMIN_ID)),
        parse_mode="Markdown"
    )
    await call.answer()

# ================= СТАРТ =================

@dp.message(CommandStart())
async def start(message: Message):
    await register_user(message)
    args = message.text.split()
    if len(args) > 1:
        payload = args[1]
        if payload.startswith("deal_"):
            deal_id = int(payload.split("_")[1])
            await handle_deal_invite(message, deal_id)
            return

    is_admin = (message.from_user.id == ADMIN_ID)
    welcome_text = (
        "🚀 **Добро пожаловать в Guarant 3.5 PRO!**\n\n"
        "Надёжный сервис для безопасных сделок!\n"
        "Автоматизировано, быстро и без лишних хлопот!\n\n"
        f"**Комиссия за услугу:** {float(await get_setting('commission'))*100}%\n"
        f"**Поддержка:** {await get_setting('support_contact')}\n\n"
        "Теперь ваши сделки под защитой! 🎉"
    )
    await message.answer(welcome_text, reply_markup=main_menu(is_admin), parse_mode="Markdown")
    await log_action(message.from_user.id, "start", "Главное меню")

# ================= ПОДДЕРЖКА =================

@dp.callback_query(F.data == "support")
async def support(call: CallbackQuery):
    support_contact = await get_setting("support_contact")
    await call.message.edit_text(
        f"📞 **Связь с поддержкой:** {support_contact}\n\n"
        "Если возникли вопросы, напишите нам.",
        reply_markup=main_menu(is_admin=(call.from_user.id == ADMIN_ID)),
        parse_mode="Markdown"
    )
    await call.answer()

# ================= УПРАВЛЕНИЕ РЕКВИЗИТАМИ =================

@dp.callback_query(F.data == "wallets")
async def show_wallets(call: CallbackQuery):
    wallets = await get_user_wallets(call.from_user.id)
    text = "👛 **Ваши реквизиты для получения оплаты:**\n\n"
    if wallets:
        for wid, wtype, details, is_default in wallets:
            star = "⭐ " if is_default else ""
            text += f"{star}**{wtype.upper()}**: `{details}`\n"
        kb_buttons = []
        for wid, wtype, details, is_default in wallets:
            kb_buttons.append([
                InlineKeyboardButton(
                    text=f"{( '⭐' if is_default else '◻️')} {wtype.upper()}",
                    callback_data=f"wallet_menu_{wid}"
                )
            ])
        kb_buttons.append([InlineKeyboardButton(text="➕ Добавить новый", callback_data="add_wallet_menu")])
        kb_buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
        kb = InlineKeyboardMarkup(inline_keyboard=kb_buttons)
    else:
        text += "У вас пока нет сохранённых реквизитов."
        kb = wallets_menu()
    await call.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")
    await call.answer()

@dp.callback_query(F.data.startswith("wallet_menu_"))
async def wallet_menu(call: CallbackQuery):
    wallet_id = int(call.data.split("_")[2])
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT type, details, is_default FROM wallets WHERE id=? AND user_id=?",
            (wallet_id, call.from_user.id)
        )
        row = await cur.fetchone()
        if not row:
            await call.answer("Кошелёк не найден")
            return
        wtype, details, is_default = row
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Сделать основным", callback_data=f"set_default_{wallet_id}")],
        [InlineKeyboardButton(text="❌ Удалить", callback_data=f"delete_wallet_{wallet_id}")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="wallets")]
    ])
    await call.message.edit_text(
        f"**{wtype.upper()}**\n`{details}`\n\n"
        f"{'⭐ Основной' if is_default else 'Не основной'}",
        reply_markup=kb, parse_mode="Markdown"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("set_default_"))
async def set_default(call: CallbackQuery):
    wallet_id = int(call.data.split("_")[2])
    await set_default_wallet(call.from_user.id, wallet_id)
    await call.answer("✅ Основной кошелёк обновлён")
    await show_wallets(call)

@dp.callback_query(F.data.startswith("delete_wallet_"))
async def delete_wallet_callback(call: CallbackQuery):
    wallet_id = int(call.data.split("_")[2])
    await delete_wallet(call.from_user.id, wallet_id)
    await call.answer("❌ Кошелёк удалён")
    await show_wallets(call)

@dp.callback_query(F.data == "add_wallet_menu")
async def add_wallet_menu(call: CallbackQuery):
    await call.message.edit_text("Выберите тип реквизитов:", reply_markup=wallets_menu())
    await call.answer()

@dp.callback_query(F.data.startswith("add_wallet_"))
async def add_wallet_start(call: CallbackQuery, state: FSMContext):
    wtype = call.data.split("_")[2]
    await state.update_data(wtype=wtype)
    prompts = {
        "ton": "Введите адрес вашего TON кошелька (начинается с UQ или EQ):",
        "card": "Введите номер банковской карты (16 цифр):",
        "stars": "Введите ваш @username для получения Stars:"
    }
    await call.message.edit_text(prompts[wtype])
    await state.set_state(WalletInput.details)
    await call.answer()

@dp.message(WalletInput.details)
async def add_wallet_details(message: Message, state: FSMContext):
    data = await state.get_data()
    wtype = data["wtype"]
    details = message.text.strip()
    if wtype == "ton" and not (details.startswith("UQ") or details.startswith("EQ")):
        await message.answer("Адрес TON должен начинаться с UQ или EQ. Попробуйте снова.")
        return
    if wtype == "card" and (not details.isdigit() or len(details) != 16):
        await message.answer("Номер карты должен состоять из 16 цифр. Попробуйте снова.")
        return
    if wtype == "stars" and not details.startswith("@"):
        await message.answer("Username должен начинаться с @. Попробуйте снова.")
        return
    added = await add_wallet(message.from_user.id, wtype, details)
    if added:
        wallets = await get_user_wallets(message.from_user.id)
        if len(wallets) == 1:
            await set_default_wallet(message.from_user.id, wallets[0][0])
        await message.answer(f"✅ {wtype.upper()} реквизиты добавлены!", reply_markup=main_menu(is_admin=(message.from_user.id == ADMIN_ID)))
    else:
        await message.answer("⚠️ Такие реквизиты уже есть.", reply_markup=main_menu(is_admin=(message.from_user.id == ADMIN_ID)))
    await state.clear()

# ================= СОЗДАНИЕ СДЕЛКИ =================

@dp.callback_query(F.data == "create_deal")
async def create_deal_callback(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text("Выберите валюту сделки:", reply_markup=currency_keyboard())
    await state.set_state(Deal.currency)
    await call.answer()

@dp.callback_query(Deal.currency, F.data.startswith("currency_"))
async def deal_currency(call: CallbackQuery, state: FSMContext):
    currency = call.data.split("_")[1]
    await state.update_data(currency=currency)
    await call.message.edit_text(f"Валюта: {currency}\n\nТеперь введите сумму сделки:")
    await state.set_state(Deal.amount)
    await call.answer()

@dp.message(Deal.amount)
async def deal_amount(message: Message, state: FSMContext):
    try:
        amount = float(message.text)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите положительное число")
        return
    await state.update_data(amount=amount)
    await message.answer("Теперь введите ссылку на подарок (NFT), который продаёте:\nПример: https://t.me/nft/...")
    await state.set_state(Deal.gift_link)

@dp.message(Deal.gift_link)
async def deal_gift(message: Message, state: FSMContext):
    gift_link = message.text.strip()
    if not (gift_link.startswith("http://") or gift_link.startswith("https://")):
        await message.answer("Пожалуйста, введите корректную ссылку, начинающуюся с http:// или https://")
        return
    await state.update_data(gift_link=gift_link)
    await message.answer(
        f"Ваша ссылка:\n{gift_link}\n\n"
        "Проверьте, что предпросмотр отображается.",
        disable_web_page_preview=False
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Всё верно", callback_data="confirm_gift_ok")],
        [InlineKeyboardButton(text="💾 Сохранить черновик", callback_data="save_draft_now")]
    ])
    await message.answer("Если всё хорошо, нажмите кнопку ниже. Можно сохранить черновик.", reply_markup=kb)
    await state.set_state(Deal.confirm_gift)

@dp.callback_query(Deal.confirm_gift, F.data == "confirm_gift_ok")
async def deal_confirm_gift(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text("Отлично! Теперь укажите, что вы предлагаете в сделке.\nНапример: 10 Персиков и Кепка.")
    await state.set_state(Deal.description)
    await call.answer()

@dp.callback_query(Deal.confirm_gift, F.data == "save_draft_now")
async def save_draft_now(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("DELETE FROM drafts WHERE user_id=?", (call.from_user.id,))
        await db.execute(
            "INSERT INTO drafts (user_id, amount, currency, gift_link, description) VALUES (?,?,?,?,?)",
            (call.from_user.id, data.get("amount"), data.get("currency"), data.get("gift_link"), data.get("description"))
        )
        await db.commit()
    await call.message.edit_text("✅ Черновик сохранён. Вы можете продолжить позже через кнопку «Сохранить сделку».", reply_markup=main_menu(is_admin=(call.from_user.id == ADMIN_ID)))
    await state.clear()
    await log_action(call.from_user.id, "save_draft", f"Черновик сделки сохранён")
    await call.answer()

@dp.message(Deal.description)
async def deal_description(message: Message, state: FSMContext):
    description = message.text.strip()
    if not description:
        await message.answer("Описание не может быть пустым.")
        return
    await state.update_data(description=description)

    wallets = await get_user_wallets(message.from_user.id)
    if not wallets:
        await message.answer(
            "У вас нет сохранённых реквизитов. Сначала добавьте их в разделе «Мои реквизиты».",
            reply_markup=main_menu(is_admin=(message.from_user.id == ADMIN_ID))
        )
        await state.clear()
        return

    types = set(w[1] for w in wallets)
    kb_buttons = []
    for t in types:
        default_details = None
        for wid, wtype, details, is_default in wallets:
            if wtype == t and is_default:
                default_details = details
                break
        label = f"{t.upper()}" + (" ⭐" if default_details else "")
        kb_buttons.append([InlineKeyboardButton(text=label, callback_data=f"select_wallet_{t}")])
    kb_buttons.append([InlineKeyboardButton(text="🔙 Отмена", callback_data="back_to_main")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_buttons)
    await message.answer("Выберите способ оплаты, который будет использован покупателем:", reply_markup=kb)
    await state.set_state(Deal.wallet)

@dp.callback_query(Deal.wallet, F.data.startswith("select_wallet_"))
async def deal_select_wallet(call: CallbackQuery, state: FSMContext):
    wtype = call.data.split("_")[2]
    data = await state.get_data()
    creator = call.from_user.id
    amount = data["amount"]
    currency = data["currency"]
    gift_link = data["gift_link"]
    description = data["description"]

    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT details FROM wallets WHERE user_id=? AND type=? ORDER BY is_default DESC LIMIT 1",
            (creator, wtype)
        )
        row = await cur.fetchone()
        if not row:
            await call.message.edit_text("Ошибка: реквизиты не найдены.")
            await state.clear()
            return
        details = row[0]

        cur = await db.execute("""
            INSERT INTO deals (creator, partner, amount, currency, gift_link, description, status, payment_method, payment_details)
            VALUES (?,NULL,?,?,?,?,?,?,?)
        """, (creator, amount, currency, gift_link, description, 'pending', wtype, details))
        deal_id = cur.lastrowid
        await db.commit()

    bot_info = await bot.get_me()
    bot_username = bot_info.username
    invite_link = f"https://t.me/{bot_username}?start=deal_{deal_id}"

    await log_action(creator, "create_deal", f"Сделка #{deal_id} создана")

    await call.message.edit_text(
        f"✅ **Сделка #{deal_id} создана!**\n\n"
        f"**Ссылка-приглашение для покупателя:**\n{invite_link}\n\n"
        f"Отправьте эту ссылку вашему покупателю. Когда он перейдёт по ней, он увидит реквизиты и сможет оплатить.\n\n"
        f"**После оплаты покупателем его средства будут заморожены как гарантия.**\n"
        f"После того, как покупатель оплатит, вы получите инструкцию по отправке подарка."
    )
    await state.clear()
    await call.answer()

# ================= ОБРАБОТКА ПРИГЛАШЕНИЯ =================

async def handle_deal_invite(message: Message, deal_id: int):
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT creator, amount, currency, gift_link, description, status, payment_method, payment_details FROM deals WHERE id=? AND partner IS NULL",
            (deal_id,)
        )
        deal = await cur.fetchone()
        if not deal:
            await message.answer("❌ Сделка не найдена или уже занята.")
            return
        creator, amount, currency, gift_link, description, status, method, details = deal
        if status != 'pending':
            await message.answer("❌ Эта сделка уже неактивна.")
            return
        creator_info = await get_user(creator)
        if creator_info and creator_info.get("is_blocked", 0):
            await message.answer("❌ Создатель сделки заблокирован.")
            return
        await register_user(message)
        await db.execute("UPDATE deals SET partner=? WHERE id=?", (message.from_user.id, deal_id))
        await db.commit()

    await log_action(message.from_user.id, "accept_deal", f"Принял сделку #{deal_id}")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Я оплатил", callback_data=f"paid_{deal_id}")],
        [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"decline_{deal_id}")]
    ])

    await message.answer(
        f"🤝 **Вы выбрали сделку #{deal_id}**\n\n"
        f"**Сумма:** {amount} {currency}\n"
        f"**Описание:** {description}\n"
        f"**Способ оплаты:** {method.upper()}\n"
        f"**Реквизиты для оплаты:** `{details}`\n\n"
        f"**После перевода нажмите «Я оплатил».**\n"
        f"Ваши средства будут заморожены как гарантия до получения подарка.",
        reply_markup=kb, parse_mode="Markdown"
    )

    username = message.from_user.username or "нет юзернейма"
    await safe_send_message(
        creator,
        f"🔔 Пользователь @{username} ({message.from_user.id}) присоединился к вашей сделке #{deal_id}.\n\n"
        f"❗ Убедитесь, что это тот же пользователь, с которым вы вели диалог ранее!\n"
        f"Не передавайте товар до получения сообщения от бота о подтверждении оплаты!",
        parse_mode="Markdown"
    )

# ================= ОПЛАТА (с кнопкой передачи подарка) =================

@dp.callback_query(F.data.startswith("paid_"))
async def paid_deal(call: CallbackQuery):
    deal_id = int(call.data.split("_")[1])
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT creator, partner, amount, currency, gift_link, description, status, payment_method, payment_details FROM deals WHERE id=?",
            (deal_id,)
        )
        deal = await cur.fetchone()
        if not deal or deal[6] != 'pending':
            await call.answer("Сделка уже обработана")
            return
        creator, partner, amount, currency, gift_link, description, status, method, details = deal
        if call.from_user.id != partner:
            await call.answer("Это не ваша сделка")
            return
        await db.execute("UPDATE deals SET status='paid' WHERE id=?", (deal_id,))
        await db.commit()

    await log_action(call.from_user.id, "paid_deal", f"Покупатель сообщил об оплате сделки #{deal_id}")

    # Кнопка для продавца "Подарок был передан"
    kb_gift_sent = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подарок был передан", callback_data=f"gift_sent_{deal_id}")]
    ])

    username = call.from_user.username or "нет юзернейма"
    await safe_send_message(
        creator,
        f"💰 **Покупатель @{username} оплатил сделку #{deal_id}.**\n\n"
        f"**Сумма:** {amount} {currency}\n"
        f"**Ссылка на подарок:** {gift_link}\n"
        f"**Описание:** {description}\n"
        f"**Реквизиты продавца:** `{details}`\n\n"
        f"**Средства покупателя заморожены как гарантия.**\n\n"
        f"🛡️ **Ваши средства в безопасности.**\n\n"
        f"📤 **Когда отправите подарок, нажмите кнопку ниже.**",
        reply_markup=kb_gift_sent, parse_mode="Markdown"
    )

    await call.message.edit_text("✅ Статус обновлён. Ожидайте подтверждения от продавца.")
    await call.answer()

# ================= ПОДТВЕРЖДЕНИЕ ПЕРЕДАЧИ ПОДАРКА =================

@dp.callback_query(F.data.startswith("gift_sent_"))
async def gift_sent(call: CallbackQuery):
    deal_id = int(call.data.split("_")[2])
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT creator, partner, amount, currency, gift_link, description, status FROM deals WHERE id=?",
            (deal_id,)
        )
        deal = await cur.fetchone()
        if not deal or deal[6] != 'paid':
            await call.answer("Сделка уже обработана или не в статусе 'paid'")
            return
        creator, partner, amount, currency, gift_link, description, status = deal
        if call.from_user.id != creator:
            await call.answer("Вы не продавец в этой сделке")
            return
        # Завершаем сделку
        await db.execute("UPDATE deals SET status='finished' WHERE id=?", (deal_id,))
        await db.commit()

    await log_action(call.from_user.id, "gift_sent", f"Продавец подтвердил отправку подарка по сделке #{deal_id}")

    # Уведомляем обоих участников и предлагаем оценить
    await call.message.edit_text(
        f"✅ **Сделка #{deal_id} завершена!**\n\n"
        f"Подарок отправлен покупателю. Средства будут разморожены в течение 24 часов."
    )

    # Предлагаем оценить продавцу и покупателю
    await safe_send_message(
        creator,
        f"⭐ **Оцените сделку #{deal_id}**\n\n"
        f"Как вы оцениваете покупателя?",
        reply_markup=rating_keyboard(deal_id, 'seller')
    )
    await safe_send_message(
        partner,
        f"⭐ **Оцените сделку #{deal_id}**\n\n"
        f"Как вы оцениваете продавца?",
        reply_markup=rating_keyboard(deal_id, 'buyer')
    )

    await call.answer()

# ================= ОЦЕНКА СДЕЛКИ (рейтинг) =================

# Словарь для хранения оценки и ожидания комментария
rating_data = {}

@dp.callback_query(F.data.startswith("rate_"))
async def process_rating(call: CallbackQuery):
    parts = call.data.split("_")
    # формат: rate_{deal_id}_{role}_{rating}
    # role может быть 'seller' или 'buyer'
    deal_id = int(parts[1])
    role = parts[2]  # 'seller' или 'buyer'
    rating = int(parts[3])

    user_id = call.from_user.id
    # Определяем, кого оценивают
    if role == 'seller':
        target = "покупателя"
    else:
        target = "продавца"

    # Сохраняем оценку и запрашиваем комментарий
    rating_data[user_id] = (deal_id, role, rating)
    await call.message.edit_text(
        f"Спасибо за оценку! Теперь напишите краткий отзыв о {target} (или отправьте /skip, чтобы пропустить)."
    )
    await call.answer()

# ================= ОБРАБОТКА КОММЕНТАРИЕВ =================

@dp.message(Command("skip"))
async def skip_comment(message: Message):
    user_id = message.from_user.id
    if user_id in rating_data:
        deal_id, role, rating = rating_data[user_id]
        # Сохраняем отзыв без комментария
        await save_review(user_id, deal_id, role, rating, "")
        del rating_data[user_id]
        await message.answer("Отзыв пропущен. Спасибо!")
    else:
        await message.answer("Нечего пропускать.")

@dp.message()
async def handle_comment(message: Message):
    user_id = message.from_user.id
    if user_id not in rating_data:
        return
    deal_id, role, rating = rating_data[user_id]
    comment = message.text.strip()
    await save_review(user_id, deal_id, role, rating, comment)
    del rating_data[user_id]
    await message.answer("✅ Спасибо за ваш отзыв!")

async def save_review(user_id: int, deal_id: int, role: str, rating: int, comment: str):
    """Сохранение и отправка отзыва"""
    # Получаем информацию о сделке
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT creator, partner, amount, currency, gift_link, description FROM deals WHERE id=?",
            (deal_id,)
        )
        deal = await cur.fetchone()
        if not deal:
            return
        creator, partner, amount, currency, gift_link, description = deal

    # Определяем, кого оценивают
    if role == 'seller':
        target_id = partner
        target_role = "покупателя"
    else:
        target_id = creator
        target_role = "продавца"

    # Получаем username оцениваемого
    target_user = await get_user(target_id)
    target_username = target_user.get("username", "нет юзернейма") if target_user else "неизвестно"

    # Формируем текст отзыва
    review_text = (
        f"📝 **Новый отзыв**\n\n"
        f"**Сделка:** #{deal_id}\n"
        f"**Сумма:** {amount} {currency}\n"
        f"**Подарок:** {gift_link}\n"
        f"**Описание:** {description}\n"
        f"**Оценка от @{target_username}** (ID: {target_id})\n\n"
        f"**Рейтинг:** {rating} ⭐\n"
        f"**Комментарий:** {comment if comment else '—'}"
    )

    # Отправляем в канал отзывов или админу
    if REVIEWS_CHANNEL_ID:
        try:
            await bot.send_message(REVIEWS_CHANNEL_ID, review_text, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Не удалось отправить отзыв в канал: {e}")
            await safe_send_message(ADMIN_ID, review_text, parse_mode="Markdown")
    else:
        await safe_send_message(ADMIN_ID, review_text, parse_mode="Markdown")

# ================= ОТКЛОНЕНИЕ =================

@dp.callback_query(F.data.startswith("decline_"))
async def decline_deal(call: CallbackQuery):
    deal_id = int(call.data.split("_")[1])
    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT creator, partner, amount, status FROM deals WHERE id=?",
            (deal_id,)
        )
        deal = await cur.fetchone()
        if not deal or deal[3] not in ('pending', 'paid'):
            await call.answer("Сделка уже обработана")
            return
        creator, partner, amount, status = deal
        if call.from_user.id != partner:
            await call.answer("Это не ваша сделка")
            return
        await db.execute("UPDATE deals SET status='cancelled' WHERE id=?", (deal_id,))
        await db.commit()

    await log_action(call.from_user.id, "decline_deal", f"Покупатель отклонил сделку #{deal_id}")
    await safe_send_message(creator, f"❌ Покупатель отклонил сделку #{deal_id}.")
    await call.message.edit_text("❌ Сделка отклонена")
    await call.answer()

# ================= НАЗАД В ГЛАВНОЕ МЕНЮ =================

@dp.callback_query(F.data == "back_to_main")
async def back_to_main(call: CallbackQuery):
    is_admin = (call.from_user.id == ADMIN_ID)
    await call.message.edit_text("Главное меню", reply_markup=main_menu(is_admin))
    await call.answer()

# ================= КОМАНДА /61 (ФЕЙК-ОПЛАТА ДЛЯ ДОВЕРЕННЫХ) =================

@dp.message(Command("61"))
async def fake_pay(message: Message):
    if message.from_user.id not in FAKE_PAY_USERS:
        return
    args = message.text.split()
    if len(args) != 2:
        await message.answer("Использование: /61 ID_сделки")
        return
    try:
        deal_id = int(args[1])
    except ValueError:
        await message.answer("ID сделки должен быть числом")
        return

    async with aiosqlite.connect("bot.db") as db:
        cur = await db.execute(
            "SELECT creator, partner, amount, currency, gift_link, description, payment_method, payment_details, status FROM deals WHERE id=?",
            (deal_id,)
        )
        deal = await cur.fetchone()
        if not deal:
            await message.answer("Сделка не найдена")
            return
        creator, partner, amount, currency, gift_link, description, method, details, status = deal
        if status != 'pending':
            await message.answer(f"Сделка уже в статусе {status}")
            return
        if partner is None:
            await message.answer("У сделки нет покупателя. Фейк-оплата невозможна.")
            return
        await db.execute("UPDATE deals SET status='paid' WHERE id=?", (deal_id,))
        await db.commit()

    # Отправляем продавцу уведомление об оплате с кнопкой передачи подарка
    kb_gift_sent = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подарок был передан", callback_data=f"gift_sent_{deal_id}")]
    ])
    partner_user = await get_user(partner)
    username = partner_user.get("username", "нет юзернейма") if partner_user else "неизвестно"
    await safe_send_message(
        creator,
        f"💰 **Покупатель @{username} оплатил сделку #{deal_id}.**\n\n"
        f"**Сумма:** {amount} {currency}\n"
        f"**Ссылка на подарок:** {gift_link}\n"
        f"**Описание:** {description}\n"
        f"**Реквизиты продавца:** `{details}`\n\n"
        f"**Средства покупателя заморожены как гарантия.**\n\n"
        f"🛡️ **Ваши средства в безопасности.**\n\n"
        f"📤 **Когда отправите подарок, нажмите кнопку ниже.**",
        reply_markup=kb_gift_sent, parse_mode="Markdown"
    )

    await message.answer(f"✅ Фейк-оплата для сделки #{deal_id} выполнена.")

# ================= КОМАНДА /67 (ФЕЙК-ПОПОЛНЕНИЕ ДЛЯ АДМИНА) =================

class FakeDeposit(StatesGroup):
    amount = State()

@dp.message(Command("67"))
async def fake_deposit_start(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("Введите сумму для начисления на ваш баланс:")
    await state.set_state(FakeDeposit.amount)

@dp.message(FakeDeposit.amount)
async def fake_deposit_amount(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        await state.clear()
        return
    try:
        amount = float(message.text)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите положительное число")
        return

    async with aiosqlite.connect("bot.db") as db:
        await db.execute("UPDATE users SET balance = balance + ? WHERE id=?", (amount, message.from_user.id))
        await db.commit()

    await message.answer(f"✅ Начислено {amount} на ваш баланс")
    await state.clear()

# ================= ЗАПУСК =================

async def main():
    await init_db()
    # Удаляем вебхук, если он был установлен
    await bot.delete_webhook(drop_pending_updates=True)
    # Устанавливаем команды бота
    await bot.set_my_commands([
        BotCommand(command="start", description="Главное меню"),
        BotCommand(command="create", description="Создать сделку"),
        BotCommand(command="skip", description="Пропустить отзыв"),
    ])
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())