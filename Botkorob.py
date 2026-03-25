import logging
import traceback
import os
from telegram import (
    Update, 
    ReplyKeyboardMarkup, 
    ReplyKeyboardRemove,
    InlineKeyboardMarkup,
    InlineKeyboardButton
)
from telegram.ext import (
    Application, 
    CommandHandler, 
    MessageHandler, 
    filters, 
    ContextTypes,
    ConversationHandler,
    CallbackQueryHandler
)
import sqlite3
import json
from datetime import datetime
import atexit
import time

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)
# Prevent HTTP client logs from printing bot token in request URLs.
logging.getLogger("httpx").disabled = True
logging.getLogger("httpcore").disabled = True

def load_local_env(env_path: str = ".env") -> None:
    """Load .env into environment variables without overriding existing values."""
    if not os.path.exists(env_path):
        return

    try:
        with open(env_path, "r", encoding="utf-8-sig") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue

                key, value = line.split("=", 1)
                key = key.strip()
                if not key:
                    continue

                value = value.strip().strip('"').strip("'")
                if key not in os.environ:
                    os.environ[key] = value
    except Exception as e:
        logger.warning(f"Failed to load .env: {e}")

# Load .env before reading runtime settings.
load_local_env()

# Runtime settings
DB_FILE = os.getenv("BOT_DB_PATH", "orders.db")
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")

# Состояния разговора
MAIN_MENU, CHOOSING_BOX, CHOOSING_LAYER_1, CHOOSING_LAYER_2, CHOOSING_LAYER_3, CHOOSING_LAYER_4, CONFIRM_ORDER = range(7)

# Данные коробок с ценами
BOX_TYPES = {
    "🍫 Сладкие": {
        "base_price": 1500,
        "description": "Вкусные сладости для настоящих гурманов",
        "layers": {
            1: {"name": "Конфеты", "options": {"Зверюшка": 300, "Орешек": 350, "Рачек": 400}},
            2: {"name": "Дрожже", "options": {"M&M's": 250, "Skittles": 200}},
            3: {"name": "Мармелад", "options": {"Вкус": 150, "Кола": 180, "Яблоко": 120}},
            4: {"name": "Напитки", "options": {"Кола": 200, "Пепси": 200, "Вода": 100}}
        }
    },
    "🎉 Праздничные": {
        "base_price": 2000,
        "description": "Все для незабываемого праздника",
        "layers": {
            1: {"name": "Украшения", "options": {"Воздушные шары": 400, "Гирлянды": 600, "Серпантин": 200}},
            2: {"name": "Свечи", "options": {"Ароматические": 350, "Праздничные": 250, "Декоративные": 450}},
            3: {"name": "Открытки", "options": {"Поздравительные": 150, "С юмором": 180, "Персонализированные": 300}},
            4: {"name": "Сувениры", "options": {"Брелоки": 200, "Магниты": 150, "Мини-подарки": 400}}
        }
    },
    "🍷 Алкогольные": {
        "base_price": 3500,
        "description": "Элитный алкоголь и изысканные закуски",
        "layers": {
            1: {"name": "Алкоголь", "options": {"Вино": 1500, "Шампанское": 2000, "Виски": 2500}},
            2: {"name": "Закуски", "options": {"Сыры": 800, "Орехи": 400, "Фрукты": 600}},
            3: {"name": "Аксессуары", "options": {"Бокалы": 700, "Открывашки": 300, "Подставки": 500}},
            4: {"name": "Десерты", "options": {"Шоколад": 400, "Печенье": 300, "Фруктовые наборы": 500}}
        }
    }
}

# Хранение выбора пользователя (временное)
user_choices = {}
# Хранение состояния редактирования
user_editing = {}

def normalize_layer_keys(layers):
    """Normalize layer keys to string digits."""
    if not isinstance(layers, dict):
        return {}

    normalized = {}
    for key, value in layers.items():
        try:
            normalized[str(int(key))] = value
        except (TypeError, ValueError):
            continue
    return normalized

# Инициализация базы данных
def init_db():
    try:
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()
        
        # Создаем таблицу для заказов
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_number INTEGER UNIQUE,
                user_id INTEGER NOT NULL,
                username TEXT,
                box_type TEXT NOT NULL,
                layers TEXT NOT NULL,
                total_price INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                status TEXT DEFAULT 'new',
                completed_at TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        ''')
        
        # Создаем таблицу для незавершенных заказов
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cart (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL UNIQUE,
                box_type TEXT,
                layers TEXT,
                last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        ''')
        
        # Создаем таблицу пользователей
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                last_name TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Создаем индексы
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_user_id ON orders (user_id)''')
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_order_number ON orders (order_number)''')
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_created_at ON orders (created_at)''')
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_cart_user ON cart (user_id)''')
        
        conn.commit()
        logger.info("✅ База данных успешно инициализирована")
        
    except Exception as e:
        if 'conn' in locals():
            conn.rollback()
        logger.error(f"❌ Ошибка инициализации базы данных: {e}")
        # Создаем простую структуру в случае ошибки
        try:
            conn = sqlite3.connect(DB_FILE, check_same_thread=False)
            cursor = conn.cursor()
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_number INTEGER,
                    user_id INTEGER,
                    username TEXT,
                    box_type TEXT,
                    layers TEXT,
                    total_price INTEGER,
                    created_at TIMESTAMP,
                    status TEXT
                )
            ''')
            conn.commit()
            conn.close()
            logger.info("✅ Создана минимальная структура базы данных")
        except:
            logger.error("❌ Не удалось создать структуру базы данных")

# Получение следующего номера заказа
def get_next_order_number():
    try:
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()
        
        cursor.execute('SELECT COALESCE(MAX(order_number), 0) + 1 FROM orders')
        result = cursor.fetchone()
        
        next_number = 1
        if result and result[0] is not None:
            next_number = result[0]
        
        conn.close()
        logger.info(f"📝 Следующий номер заказа: {next_number}")
        return next_number
        
    except Exception as e:
        logger.error(f"❌ Ошибка получения номера заказа: {e}")
        # Если не удалось получить из БД, генерируем на основе времени
        return int(time.time() % 1000000)

# Регистрация пользователя
def register_user(user_id, username, first_name, last_name):
    try:
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT OR REPLACE INTO users (id, username, first_name, last_name, last_active)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ''', (user_id, username, first_name, last_name))
        
        conn.commit()
        conn.close()
        logger.info(f"👤 Пользователь {user_id} зарегистрирован/обновлен")
        
    except Exception as e:
        logger.error(f"❌ Ошибка регистрации пользователя {user_id}: {e}")

# Сохранение заказа в базу данных
def save_order(user_id: int, username: str, total_price: int, status='completed'):
    try:
        if user_id not in user_choices:
            logger.error(f"Order data is missing for user {user_id}")
            return None

        data = user_choices[user_id]
        data["layers"] = normalize_layer_keys(data["layers"])
        layers_json = json.dumps(data["layers"], ensure_ascii=False)

        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()

        # Lock write transaction to avoid duplicate order_number under concurrent load.
        cursor.execute('BEGIN IMMEDIATE')
        cursor.execute('SELECT COALESCE(MAX(order_number), 0) + 1 FROM orders')
        order_number = cursor.fetchone()[0]

        cursor.execute('''
            INSERT INTO orders (order_number, user_id, username, box_type, layers, total_price, status, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (order_number, user_id, username, data["box_type"], layers_json, total_price,
              status, datetime.now() if status == 'completed' else None))

        cursor.execute('DELETE FROM cart WHERE user_id = ?', (user_id,))

        conn.commit()
        logger.info(f"Order #{order_number} was saved for user {user_id}")

        create_backup()
        return order_number

    except Exception as e:
        if 'conn' in locals():
            conn.rollback()
        logger.error(f"Failed to save order: {e}")
        logger.error(f"Order payload: {user_choices.get(user_id, 'no data')}")
        return None
    finally:
        if 'conn' in locals():
            conn.close()

def save_cart(user_id: int):
    try:
        if user_id not in user_choices:
            # Если нет активного заказа, удаляем корзину
            try:
                conn = sqlite3.connect(DB_FILE, check_same_thread=False)
                cursor = conn.cursor()
                cursor.execute('DELETE FROM cart WHERE user_id = ?', (user_id,))
                conn.commit()
                conn.close()
            except:
                pass
            return
        
        data = user_choices[user_id]
        if not data["box_type"] and not data["layers"]:
            return
        
        data["layers"] = normalize_layer_keys(data["layers"])
        layers_json = json.dumps(data["layers"], ensure_ascii=False)
        
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT OR REPLACE INTO cart (user_id, box_type, layers, last_updated)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        ''', (user_id, data["box_type"], layers_json))
        
        conn.commit()
        conn.close()
        logger.debug(f"💾 Корзина сохранена для пользователя {user_id}")
        
    except Exception as e:
        logger.error(f"❌ Ошибка сохранения корзины: {e}")

# Восстановление корзины при запуске бота
def restore_cart(user_id: int):
    try:
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()
        
        cursor.execute('SELECT box_type, layers FROM cart WHERE user_id = ?', (user_id,))
        result = cursor.fetchone()
        conn.close()
        
        if result:
            box_type, layers_json = result
            if box_type:
                user_choices[user_id] = {
                    "box_type": box_type,
                    "layers": normalize_layer_keys(json.loads(layers_json) if layers_json else {})
                }
                logger.info(f"🔄 Восстановлена корзина для пользователя {user_id}")
                return True
        
        return False
        
    except Exception as e:
        logger.error(f"❌ Ошибка восстановления корзины: {e}")
        return False

# Получение истории заказов пользователя
def get_user_order_history(user_id: int):
    try:
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT order_number, box_type, layers, total_price, 
                   datetime(created_at, 'localtime'), status 
            FROM orders 
            WHERE user_id = ? AND status = 'completed'
            ORDER BY order_number DESC
            LIMIT 20
        ''', (user_id,))
        
        orders = cursor.fetchall()
        conn.close()
        
        logger.info(f"📊 Получено {len(orders)} заказов для пользователя {user_id}")
        return orders
        
    except Exception as e:
        logger.error(f"❌ Ошибка получения истории заказов: {e}")
        return []

# Создание резервной копии базы данных
def create_backup():
    try:
        if os.path.exists(DB_FILE):
            backup_dir = 'backups'
            if not os.path.exists(backup_dir):
                os.makedirs(backup_dir)
            
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            backup_file = os.path.join(backup_dir, f'orders_backup_{timestamp}.db')
            
            # Копируем файл базы данных
            import shutil
            shutil.copy2(DB_FILE, backup_file)
            
            # Удаляем старые резервные копии (оставляем последние 10)
            backups = sorted([f for f in os.listdir(backup_dir) if f.startswith('orders_backup_')])
            if len(backups) > 10:
                for old_backup in backups[:-10]:
                    os.remove(os.path.join(backup_dir, old_backup))
            
            logger.info(f"💾 Создана резервная копия: {backup_file}")
            
    except Exception as e:
        logger.error(f"❌ Ошибка создания резервной копии: {e}")

# Функция для автосохранения при выходе
def save_all_carts_on_exit():
    logger.info("💾 Сохранение всех корзин перед выходом...")
    for user_id in list(user_choices.keys()):
        save_cart(user_id)
    logger.info("✅ Все корзины сохранены")

# Регистрируем функцию автосохранения
atexit.register(save_all_carts_on_exit)

# Расчет общей стоимости
def calculate_total_price(user_id: int) -> int:
    try:
        if user_id not in user_choices:
            return 0
        
        data = user_choices[user_id]
        if not data["box_type"]:
            return 0
        
        total = BOX_TYPES[data["box_type"]]["base_price"]
        
        for layer_num, choice in data["layers"].items():
            price = BOX_TYPES[data["box_type"]]["layers"][int(layer_num)]["options"][choice]
            total += price
        
        return total
    except Exception as e:
        logger.error(f"❌ Ошибка расчета стоимости: {e}")
        return 0

# Уведомление администратора
async def notify_admin(context: ContextTypes.DEFAULT_TYPE, user_id: int, username: str, order_number: int):
    try:
        if not ADMIN_CHAT_ID:
            logger.warning("ADMIN_CHAT_ID is not set, admin notification skipped")
            return
        admin_chat_id = ADMIN_CHAT_ID
        
        order_text = f"🆕 Новый заказ #{order_number}!\n\n"
        order_text += f"👤 Пользователь: @{username}\n"
        order_text += f"📞 ID: {user_id}\n\n"
        order_text += await generate_order_summary(user_id)
        order_text += f"\n💰 Общая сумма: {calculate_total_price(user_id)} руб."
        
        await context.bot.send_message(chat_id=admin_chat_id, text=order_text)
        logger.info(f"📨 Уведомление отправлено администратору о заказе #{order_number}")
    except Exception as e:
        logger.error(f"❌ Ошибка отправки уведомления: {e}")

# Обработка ошибок с авторестартом
async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ошибок с автоматическим рестартом"""
    logger.error(f"❌ Ошибка в боте: {context.error}")
    logger.error(f"Трассировка: {traceback.format_exc()}")
    
    try:
        if update and update.effective_message:
            user_id = update.effective_message.from_user.id
            save_cart(user_id)  # Сохраняем перед сбросом
            
            # Сохраняем backup при ошибке
            create_backup()
            
            await update.effective_message.reply_text(
                "😔 Произошла непредвиденная ошибка. Ваши данные сохранены.\n"
                "Возвращаемся в главное меню...",
                reply_markup=get_main_menu_keyboard()
            )
            
            return await start(update, context)
    except Exception as e:
        logger.error(f"❌ Ошибка в обработчике ошибок: {e}")

# Безопасное получение данных пользователя
def get_user_data(user_id: int):
    """Безопасное получение данных пользователя"""
    if user_id not in user_choices:
        user_choices[user_id] = {"box_type": "", "layers": {}}
    else:
        user_choices[user_id]["layers"] = normalize_layer_keys(user_choices[user_id].get("layers", {}))
    return user_choices[user_id]

# ===========================
# ФУНКЦИИ КЛАВИАТУР (остаются без изменений)
# ===========================

def get_main_menu_keyboard():
    """Главное меню с мини-кнопками"""
    keyboard = [
        ["🎁 Типы коробок", "📋 Каталог"],
        ["🛒 Мой заказ", "📊 История заказов"],
        ["❓ Помощь", "📞 Контакты"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=False)

def get_box_types_keyboard():
    """Клавиатура выбора типа коробки"""
    keyboard = [
        ["🍫 Сладкие", "🎉 Праздничные"],
        ["🍷 Алкогольные", "⬅️ Назад"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)

def get_navigation_keyboard(include_back=True, include_main_menu=True):
    """Универсальная клавиатура навигации"""
    keyboard = []
    if include_back:
        keyboard.append(["⬅️ Назад"])
    if include_main_menu:
        keyboard.append(["🏠 Главное меню"])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)

def get_layer_options_keyboard(box_type: str, layer_num: int):
    """Клавиатура с вариантами для слоя"""
    layer_data = BOX_TYPES[box_type]["layers"][layer_num]
    keyboard = []
    
    for option, price in layer_data["options"].items():
        keyboard.append([f"{option} (+{price} руб.)"])
    
    keyboard.append(["⬅️ Назад", "🏠 Главное меню"])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)

def get_confirmation_keyboard():
    """Клавиатура подтверждения заказа"""
    keyboard = [
        ["✅ Подтвердить заказ", "✏️ Изменить слой"],
        ["🔄 Начать заново", "🏠 Главное меню"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)

def get_edit_layers_keyboard():
    """Клавиатура для изменения конкретного слоя"""
    keyboard = [
        ["✏️ Слой 1", "✏️ Слой 2"],
        ["✏️ Слой 3", "✏️ Слой 4"],
        ["⬅️ Назад к заказу", "🏠 Главное меню"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)

def get_after_order_keyboard():
    """Клавиатура после завершения заказа"""
    keyboard = [
        ["🎁 Новый заказ", "📋 Каталог"],
        ["📊 История заказов", "📞 Контакты"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=False)

# ===========================
# ОСНОВНЫЕ ФУНКЦИИ БОТА
# ===========================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало работы с ботом"""
    try:
        user = update.message.from_user
        user_id = user.id
        
        # Регистрируем/обновляем пользователя
        register_user(user_id, user.username, user.first_name, user.last_name)
        
        # Восстанавливаем корзину
        restored = restore_cart(user_id)
        
        welcome_text = (
            "🎁 *Добро пожаловать в магазин подарочных коробок!*\n\n"
        )
        
        if restored:
            welcome_text += "✅ *Ваш незавершенный заказ восстановлен!*\n"
            welcome_text += "Вы можете продолжить оформление или начать новый заказ.\n\n"
        
        welcome_text += (
            "Выберите действие из меню ниже:\n\n"
            "• 🎁 *Типы коробок* - начать/продолжить заказ\n"
            "• 📋 *Каталог* - посмотреть ассортимент и цены\n"
            "• 🛒 *Мой заказ* - посмотреть текущий заказ\n"
            "• 📊 *История заказов* - ваши предыдущие заказы\n"
            "• ❓ *Помощь* - как пользоваться ботом\n"
            "• 📞 *Контакты* - наша контактная информация"
        )
        
        await update.message.reply_text(
            welcome_text,
            reply_markup=get_main_menu_keyboard(),
            parse_mode='Markdown'
        )
        
        return MAIN_MENU
        
    except Exception as e:
        logger.error(f"❌ Ошибка в start: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def handle_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка главного меню"""
    try:
        user_input = update.message.text
        user_id = update.message.from_user.id
        
        # Сохраняем корзину перед переходом
        save_cart(user_id)
        
        if user_input == "🎁 Типы коробок":
            await update.message.reply_text(
                "🎁 *Выберите тип подарочной коробки:*\n\n"
                "• 🍫 *Сладкие* - вкусные сладости\n"
                "• 🎉 *Праздничные* - для особых событий\n"
                "• 🍷 *Алкогольные* - элитные наборы",
                reply_markup=get_box_types_keyboard(),
                parse_mode='Markdown'
            )
            return CHOOSING_BOX

        elif user_input == "🎁 Новый заказ":
            return await handle_after_order(update, context)
            
        elif user_input == "📋 Каталог":
            await catalog(update, context)
            return MAIN_MENU
            
        elif user_input == "🛒 Мой заказ":
            await show_current_order(update, context)
            return MAIN_MENU
            
        elif user_input == "📊 История заказов":
            await show_order_history(update, context)
            return MAIN_MENU
            
        elif user_input == "❓ Помощь":
            await help_command(update, context)
            return MAIN_MENU
            
        elif user_input == "📞 Контакты":
            await contacts(update, context)
            return MAIN_MENU
            
        else:
            await update.message.reply_text(
                "Пожалуйста, выберите действие из меню ниже:",
                reply_markup=get_main_menu_keyboard()
            )
            return MAIN_MENU
            
    except Exception as e:
        logger.error(f"❌ Ошибка в handle_main_menu: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def show_order_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать историю заказов пользователя"""
    try:
        user_id = update.message.from_user.id
        orders = get_user_order_history(user_id)
        
        if not orders:
            await update.message.reply_text(
                "📊 *История заказов*\n\n"
                "У вас еще нет завершенных заказов.\n"
                "Оформите ваш первый заказ через '🎁 Типы коробок'",
                reply_markup=get_main_menu_keyboard(),
                parse_mode='Markdown'
            )
            return MAIN_MENU
        
        history_text = "📊 *Ваша история заказов:*\n\n"
        
        for order in orders:
            order_number, box_type, layers_json, total_price, created_at, status = order
            
            try:
                layers = json.loads(layers_json) if layers_json else {}
            except:
                layers = {}
            
            history_text += f"*Заказ #{order_number}* от {created_at}\n"
            history_text += f"🎁 {box_type}\n"
            history_text += f"💰 Сумма: {total_price} руб.\n"
            
            for layer_num in sorted(layers.keys(), key=int):
                try:
                    layer_name = BOX_TYPES[box_type]["layers"][int(layer_num)]["name"]
                    choice = layers[layer_num]
                    history_text += f"  • {layer_name}: {choice}\n"
                except:
                    continue
            
            history_text += "\n"
        
        history_text += "Для нового заказа выберите '🎁 Типы коробок'"
        
        await update.message.reply_text(
            history_text,
            reply_markup=get_main_menu_keyboard(),
            parse_mode='Markdown'
        )
        
        return MAIN_MENU
        
    except Exception as e:
        logger.error(f"❌ Ошибка в show_order_history: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def show_current_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать текущий заказ пользователя"""
    try:
        user_id = update.message.from_user.id
        
        user_data = get_user_data(user_id)
        
        if not user_data["box_type"]:
            await update.message.reply_text(
                "🛒 *Ваш текущий заказ*\n\n"
                "У вас нет активного заказа.\n\n"
                "Начните новый заказ, выбрав '🎁 Типы коробок'",
                reply_markup=get_main_menu_keyboard()
            )
            return MAIN_MENU
        else:
            return await show_order_summary(update, context)
            
    except Exception as e:
        logger.error(f"❌ Ошибка в show_current_order: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def show_order_summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать сводку заказа с кнопками действий"""
    try:
        user_id = update.message.from_user.id
        total_price = calculate_total_price(user_id)
        order_summary = await generate_order_summary(user_id)
        
        summary_text = (
            f"🛒 *Ваш текущий заказ*\n\n"
            f"{order_summary}\n"
            f"💰 *Общая стоимость: {total_price} руб.*\n\n"
            f"Выберите действие:"
        )
        
        await update.message.reply_text(
            summary_text,
            reply_markup=get_confirmation_keyboard(),
            parse_mode='Markdown'
        )
        
        # Сохраняем корзину при просмотре
        save_cart(user_id)
        
        return CONFIRM_ORDER
        
    except Exception as e:
        logger.error(f"❌ Ошибка в show_order_summary: {e}")
        await error_handler(update, context)
        return MAIN_MENU

# Остальные функции (help_command, contacts, box_chosen, choose_layer, 
# layer_1_chosen, layer_2_chosen, layer_3_chosen, layer_4_chosen, 
# process_layer_choice, process_order_summary, handle_after_order, 
# generate_order_summary, catalog, cancel) остаются без изменений

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда помощи"""
    try:
        help_text = (
            "❓ *Как пользоваться ботом:*\n\n"
            "1. 🎁 Выберите *Типы коробок* для начала заказа\n"
            "2. 📦 Выбирайте наполнение для каждого из 4 слоев\n"
            "3. 💰 Следите за общей стоимостью\n"
            "4. ✅ Подтвердите заказ в конце\n\n"
            "💾 *Ваши данные:*\n"
            "- Незавершенные заказы сохраняются автоматически\n"
            "- При перезапуске бота заказы восстанавливаются\n"
            "- История заказов хранится в базе данных\n\n"
            "⚡ *Быстрые команды:*\n"
            "/start - Главное меню\n"
            "/catalog - Посмотреть каталог\n"
            "/help - Эта справка\n\n"
            "Вы всегда можете вернуться в *Главное меню*."
        )
        
        await update.message.reply_text(
            help_text,
            reply_markup=get_main_menu_keyboard(),
            parse_mode='Markdown'
        )
        
        return MAIN_MENU
        
    except Exception as e:
        logger.error(f"❌ Ошибка в help_command: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def contacts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Контактная информация"""
    try:
        contact_text = (
            "📞 *Наши контакты:*\n\n"
            "• 📧 Email: info@giftbox.ru\n"
            "• 📱 Телефон: +7 (999) 123-45-67\n"
            "• 🏢 Адрес: г. Санкт-Петербург, ул. Подарочная, д. 1\n\n"
            "⏰ *Время работы:*\n"
            "Пн-Пт: 9:00-21:00\n"
            "Сб-Вс: 10:00-20:00\n\n"
            "💬 *Техническая поддержка бота:* @support\n\n"
            "💾 *Ваши заказы надежно сохраняются!*"
        )
        
        await update.message.reply_text(
            contact_text,
            reply_markup=get_main_menu_keyboard(),
            parse_mode='Markdown'
        )
        
        return MAIN_MENU
        
    except Exception as e:
        logger.error(f"❌ Ошибка в contacts: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def box_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора типа коробки."""
    try:
        user_id = update.message.from_user.id
        user_input = update.message.text
        
        user_data = get_user_data(user_id)
        
        if user_input == "⬅️ Назад":
            await update.message.reply_text(
                "Возвращаемся в главное меню:",
                reply_markup=get_main_menu_keyboard()
            )
            return MAIN_MENU
        
        if user_input not in BOX_TYPES:
            await update.message.reply_text(
                "Пожалуйста, выберите тип коробки из предложенных вариантов:",
                reply_markup=get_box_types_keyboard()
            )
            return CHOOSING_BOX
        
        user_data["box_type"] = user_input
        box_data = BOX_TYPES[user_input]
        
        # Сохраняем выбор
        save_cart(user_id)
        
        await update.message.reply_text(
            f"🎁 *Вы выбрали: {user_input}*\n\n"
            f"{box_data['description']}\n"
            f"💰 Базовая цена: {box_data['base_price']} руб.\n\n"
            f"Теперь выберите наполнение для каждого слоя:",
            reply_markup=get_navigation_keyboard(include_back=False),
            parse_mode='Markdown'
        )
        
        # Переходим к выбору первого слоя
        return await choose_layer(update, context, 1)
        
    except Exception as e:
        logger.error(f"❌ Ошибка в box_chosen: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def choose_layer(update: Update, context: ContextTypes.DEFAULT_TYPE, layer_num: int):
    """Выбор наполнения для слоя."""
    try:
        user_id = update.message.from_user.id
        
        user_data = get_user_data(user_id)
        box_type = user_data["box_type"]
        
        layer_data = BOX_TYPES[box_type]["layers"][layer_num]
        
        await update.message.reply_text(
            f"🎁 *{box_type}*\n"
            f"📦 *Слой {layer_num}: {layer_data['name']}*\n\n"
            f"Выберите наполнение:",
            reply_markup=get_layer_options_keyboard(box_type, layer_num)
        )
        
        # Возвращаем соответствующее состояние
        if layer_num == 1:
            return CHOOSING_LAYER_1
        elif layer_num == 2:
            return CHOOSING_LAYER_2
        elif layer_num == 3:
            return CHOOSING_LAYER_3
        else:
            return CHOOSING_LAYER_4
            
    except Exception as e:
        logger.error(f"❌ Ошибка в choose_layer: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def layer_1_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора первого слоя."""
    return await process_layer_choice(update, context, 1, CHOOSING_LAYER_2)

async def layer_2_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора второго слоя."""
    return await process_layer_choice(update, context, 2, CHOOSING_LAYER_3)

async def layer_3_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора третьего слоя."""
    return await process_layer_choice(update, context, 3, CHOOSING_LAYER_4)

async def layer_4_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора четвертого слоя - ПЕРЕХОДИМ К СВОДКЕ ЗАКАЗА"""
    try:
        user_id = update.message.from_user.id
        user_input = update.message.text
        
        user_data = get_user_data(user_id)
        box_type = user_data["box_type"]
        
        # Обработка навигационных кнопок
        if user_input == "⬅️ Назад":
            return await choose_layer(update, context, 3)
        elif user_input == "🏠 Главное меню":
            await update.message.reply_text(
                "Возвращаемся в главное меню:",
                reply_markup=get_main_menu_keyboard()
            )
            return MAIN_MENU
        
        # Извлекаем название опции из текста с ценой
        choice = user_input.split(' (+')[0]
        
        # Проверяем валидность выбора
        if choice not in BOX_TYPES[box_type]["layers"][4]["options"]:
            await update.message.reply_text(
                "Пожалуйста, выберите вариант из предложенных:",
                reply_markup=get_layer_options_keyboard(box_type, 4)
            )
            return CHOOSING_LAYER_4
        
        user_data["layers"]["4"] = choice
        
        # Сохраняем в корзину
        save_cart(user_id)
        
        await update.message.reply_text(
            f"✅ *4-й слой выбран: {choice}*\n\n"
            f"🎉 Все слои выбраны! Переходим к сводке заказа...",
            reply_markup=get_navigation_keyboard(include_back=False)
        )
        
        return await show_order_summary(update, context)
        
    except Exception as e:
        logger.error(f"❌ Ошибка в layer_4_chosen: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def process_layer_choice(update: Update, context: ContextTypes.DEFAULT_TYPE, 
                             layer_num: int, next_state: int):
    """Общая функция обработки выбора слоя"""
    try:
        user_id = update.message.from_user.id
        user_input = update.message.text
        
        user_data = get_user_data(user_id)
        box_type = user_data["box_type"]
        
        # Обработка навигационных кнопок
        if user_input == "⬅️ Назад":
            if layer_num > 1:
                return await choose_layer(update, context, layer_num - 1)
            else:
                await update.message.reply_text(
                    "Выберите тип коробки:",
                    reply_markup=get_box_types_keyboard()
                )
                return CHOOSING_BOX
                
        elif user_input == "🏠 Главное меню":
            await update.message.reply_text(
                "Возвращаемся в главное меню:",
                reply_markup=get_main_menu_keyboard()
            )
            return MAIN_MENU
        
        # Извлекаем название опции из текста с ценой
        choice = user_input.split(' (+')[0]
        
        # Проверяем валидность выбора
        if choice not in BOX_TYPES[box_type]["layers"][layer_num]["options"]:
            await update.message.reply_text(
                "Пожалуйста, выберите вариант из предложенных:",
                reply_markup=get_layer_options_keyboard(box_type, layer_num)
            )
            
            # Остаемся в текущем состоянии
            if layer_num == 1:
                return CHOOSING_LAYER_1
            elif layer_num == 2:
                return CHOOSING_LAYER_2
            elif layer_num == 3:
                return CHOOSING_LAYER_3
            else:
                return CHOOSING_LAYER_4
        
        user_data["layers"][str(layer_num)] = choice
        
        # Сохраняем в корзину
        save_cart(user_id)
        
        # Если это редактирование слоя - возвращаемся к сводке заказа
        if user_id in user_editing and user_editing[user_id] == layer_num:
            del user_editing[user_id]  # Очищаем флаг редактирования
            await update.message.reply_text(
                f"✅ *Слой {layer_num} изменен: {choice}*\n\n"
                f"Возвращаемся к сводке заказа...",
                reply_markup=get_navigation_keyboard(include_back=False)
            )
            return await show_order_summary(update, context)
        
        # Иначе продолжаем обычный процесс
        current_total = calculate_total_price(user_id)
        await update.message.reply_text(
            f"✅ *{layer_num}-й слой выбран: {choice}*\n\n"
            f"💰 Текущая стоимость: {current_total} руб.\n\n"
            f"Переходим к следующему слою...",
            reply_markup=get_navigation_keyboard(include_back=False)
        )
        
        # Переходим к следующему слою
        return await choose_layer(update, context, layer_num + 1)
        
    except Exception as e:
        logger.error(f"❌ Ошибка в process_layer_choice: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def process_order_summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка действий на странице сводки заказа"""
    try:
        user_id = update.message.from_user.id
        user_input = update.message.text
        username = update.message.from_user.username or "Не указан"
        
        user_data = get_user_data(user_id)
        
        if user_input == "✅ Подтвердить заказ":
            # Проверяем, что все слои выбраны
            if len(user_data["layers"]) != 4:
                await update.message.reply_text(
                    "❌ Не все слои выбраны. Пожалуйста, завершите выбор всех 4 слоев.",
                    reply_markup=get_confirmation_keyboard()
                )
                return CONFIRM_ORDER
            
            try:
                total_price = calculate_total_price(user_id)
                
                # Сохраняем заказ в базу данных как завершенный
                order_number = save_order(user_id, username, total_price, status='completed')
                
                if not order_number:
                    await update.message.reply_text(
                        "❌ Произошла ошибка при сохранении заказа. Пожалуйста, попробуйте еще раз.",
                        reply_markup=get_confirmation_keyboard()
                    )
                    return CONFIRM_ORDER
                
                # Отправляем уведомление администратору
                await notify_admin(context, user_id, username, order_number)
                
                order_summary = await generate_order_summary(user_id)
                
                await update.message.reply_text(
                    f"🎉 *Заказ #{order_number} подтвержден!*\n\n"
                    f"{order_summary}\n\n"
                    f"💰 *Общая стоимость: {total_price} руб.*\n\n"
                    f"✅ Ваш заказ оформлен! Мы свяжемся с вами в ближайшее время для уточнения деталей.\n\n"
                    f"Что хотите сделать дальше?",
                    reply_markup=get_after_order_keyboard(),
                    parse_mode='Markdown'
                )
                
            except Exception as e:
                logger.error(f"❌ Ошибка при сохранении заказа: {e}")
                await update.message.reply_text(
                    "❌ Произошла ошибка при сохранении заказа. Пожалуйста, попробуйте еще раз.",
                    reply_markup=get_confirmation_keyboard()
                )
                return CONFIRM_ORDER
            
            # Очищаем данные пользователя только после успешного сохранения
            if user_id in user_choices:
                del user_choices[user_id]
            if user_id in user_editing:
                del user_editing[user_id]
            
            return MAIN_MENU
        
        elif user_input == "✏️ Изменить слой":
            await update.message.reply_text(
                "📝 *Какой слой вы хотите изменить?*\n\n"
                "Выберите номер слоя для редактирования:",
                reply_markup=get_edit_layers_keyboard()
            )
            return CONFIRM_ORDER
        
        elif user_input.startswith("✏️ Слой "):
            layer_num = int(user_input.split("✏️ Слой ")[1])
            # Сохраняем информацию о том, что пользователь редактирует слой
            user_editing[user_id] = layer_num
            return await choose_layer(update, context, layer_num)
        
        elif user_input == "🔄 Начать заново":
            # Очищаем текущий заказ и начинаем заново
            if user_id in user_choices:
                del user_choices[user_id]
            if user_id in user_editing:
                del user_editing[user_id]
            user_choices[user_id] = {"box_type": "", "layers": {}}
            
            # Удаляем из корзины
            try:
                conn = sqlite3.connect(DB_FILE, check_same_thread=False)
                cursor = conn.cursor()
                cursor.execute('DELETE FROM cart WHERE user_id = ?', (user_id,))
                conn.commit()
                conn.close()
            except:
                pass
            
            await update.message.reply_text(
                "🔄 Начинаем новый заказ:\n\n"
                "Выберите тип коробки:",
                reply_markup=get_box_types_keyboard()
            )
            return CHOOSING_BOX
        
        elif user_input == "⬅️ Назад к заказу":
            return await show_order_summary(update, context)
        
        elif user_input == "🏠 Главное меню":
            await update.message.reply_text(
                "Возвращаемся в главное меню:",
                reply_markup=get_main_menu_keyboard()
            )
            return MAIN_MENU
        
        else:
            await update.message.reply_text(
                "Пожалуйста, используйте кнопки для управления заказом:",
                reply_markup=get_confirmation_keyboard()
            )
            return CONFIRM_ORDER
            
    except Exception as e:
        logger.error(f"❌ Ошибка в process_order_summary: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def handle_after_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка действий после завершения заказа"""
    try:
        user_input = update.message.text
        user_id = update.message.from_user.id
        
        if user_input == "🎁 Новый заказ":
            # Очищаем предыдущий заказ
            if user_id in user_choices:
                del user_choices[user_id]
            if user_id in user_editing:
                del user_editing[user_id]
            user_choices[user_id] = {"box_type": "", "layers": {}}
            
            # Удаляем из корзины
            try:
                conn = sqlite3.connect(DB_FILE, check_same_thread=False)
                cursor = conn.cursor()
                cursor.execute('DELETE FROM cart WHERE user_id = ?', (user_id,))
                conn.commit()
                conn.close()
            except:
                pass
            
            await update.message.reply_text(
                "🎁 *Выберите тип подарочной коробки:*\n\n"
                "• 🍫 *Сладкие* - вкусные сладости\n"
                "• 🎉 *Праздничные* - для особых событий\n"
                "• 🍷 *Алкогольные* - элитные наборы",
                reply_markup=get_box_types_keyboard(),
                parse_mode='Markdown'
            )
            return CHOOSING_BOX
            
        elif user_input == "📋 Каталог":
            await catalog(update, context)
            return MAIN_MENU
            
        elif user_input == "📊 История заказов":
            await show_order_history(update, context)
            return MAIN_MENU
            
        elif user_input == "📞 Контакты":
            await contacts(update, context)
            return MAIN_MENU
            
        else:
            await update.message.reply_text(
                "Выберите действие из меню ниже:",
                reply_markup=get_after_order_keyboard()
            )
            return MAIN_MENU
            
    except Exception as e:
        logger.error(f"❌ Ошибка в handle_after_order: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def generate_order_summary(user_id: int) -> str:
    """Генерация сводки заказа."""
    try:
        user_data = get_user_data(user_id)
        
        if not user_data["box_type"]:
            return "Ошибка: данные заказа не найдены"
        
        summary = f"🎁 *{user_data['box_type']}*\n\n"
        
        base_price = BOX_TYPES[user_data["box_type"]]["base_price"]
        summary += f"Базовая стоимость: {base_price} руб.\n\n"
        
        for layer_num in sorted(user_data["layers"].keys(), key=int):
            layer_name = BOX_TYPES[user_data["box_type"]]["layers"][int(layer_num)]["name"]
            choice = user_data["layers"][layer_num]
            price = BOX_TYPES[user_data["box_type"]]["layers"][int(layer_num)]["options"][choice]
            summary += f"• *Слой {layer_num}* ({layer_name}): {choice} (+{price} руб.)\n"
        
        return summary
        
    except Exception as e:
        logger.error(f"❌ Ошибка в generate_order_summary: {e}")
        return "Ошибка при формировании сводки заказа"

async def catalog(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать каталог с ценами."""
    try:
        catalog_text = "🎁 *Наш ассортимент подарочных коробок:*\n\n"
        
        for box_type, box_data in BOX_TYPES.items():
            catalog_text += f"**{box_type}**\n"
            catalog_text += f"{box_data['description']}\n"
            catalog_text += f"💰 Базовая цена: {box_data['base_price']} руб.\n\n"
            
            for layer_num, layer_data in box_data["layers"].items():
                catalog_text += f"  *{layer_num}. {layer_data['name']}:*\n"
                for option, price in layer_data["options"].items():
                    catalog_text += f"    - {option}: +{price} руб.\n"
            
            max_price = box_data['base_price'] + sum(max(layer['options'].values()) for layer in box_data['layers'].values())
            catalog_text += f"💰 *Итого: от {box_data['base_price']} до {max_price} руб.*\n\n"
        
        catalog_text += "Для заказа выберите '🎁 Типы коробок' в главном меню"
        
        await update.message.reply_text(
            catalog_text,
            reply_markup=get_main_menu_keyboard(),
            parse_mode='Markdown'
        )
        
        return MAIN_MENU
        
    except Exception as e:
        logger.error(f"❌ Ошибка в catalog: {e}")
        await error_handler(update, context)
        return MAIN_MENU

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена заказа."""
    try:
        user_id = update.message.from_user.id
        
        # Сохраняем в корзину перед очисткой
        save_cart(user_id)
        
        # Удаляем только из памяти
        if user_id in user_choices:
            del user_choices[user_id]
        if user_id in user_editing:
            del user_editing[user_id]
        
        await update.message.reply_text(
            "Заказ отменен. Для нового заказа используйте главное меню:",
            reply_markup=get_main_menu_keyboard()
        )
        return MAIN_MENU
        
    except Exception as e:
        logger.error(f"❌ Ошибка в cancel: {e}")
        await error_handler(update, context)
        return MAIN_MENU

def main() -> None:
    """Запуск бота."""
    print("=" * 50)
    print("Gift box bot is starting")
    print("=" * 50)
    
    # Инициализация базы данных
    init_db()
    
    # Запускаем резервное копирование при старте
    create_backup()
    
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set. Configure BOT_TOKEN environment variable before start.")

    application = Application.builder().token(BOT_TOKEN).build()

    # Добавляем обработчик ошибок
    application.add_error_handler(error_handler)

    # Обработчик разговора
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            MAIN_MENU: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_main_menu)
            ],
            CHOOSING_BOX: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, box_chosen)
            ],
            CHOOSING_LAYER_1: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, layer_1_chosen)
            ],
            CHOOSING_LAYER_2: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, layer_2_chosen)
            ],
            CHOOSING_LAYER_3: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, layer_3_chosen)
            ],
            CHOOSING_LAYER_4: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, layer_4_chosen)
            ],
            CONFIRM_ORDER: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, process_order_summary)
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            CommandHandler("start", start),
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_after_order)
        ],
    )

    application.add_handler(conv_handler)
    application.add_handler(CommandHandler("catalog", catalog))
    application.add_handler(CommandHandler("help", help_command))

    # Запуск бота
    print("Database is ready")
    print("Bot started")
    print("Logging is enabled")
    print("Autosave is enabled")
    print("=" * 50)
    
    application.run_polling()

if __name__ == '__main__':
    main()


