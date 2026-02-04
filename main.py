import asyncio
import sys
import time
import logging
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import ChatMemberUpdatedFilter, MEMBER
from aiogram.types import ChatPermissions, InlineKeyboardMarkup, InlineKeyboardButton, ChatMemberUpdated
from aiogram.enums import ParseMode

# --- КОНФІГУРАЦІЯ ---
import os 
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    sys.exit("Будь ласка, встановіть змінну оточення BOT_TOKEN з токеном вашого бота.")
     
# Список КОРЕНІВ матюків та спам-слів (всі літери маленькі).
BAD_WORD_ROOTS = {
    'лох', 'дурак', 'тупой'

}

SPAM_INTERVAL = 2  # Секунд між повідомленнями (анти-спам)
MAX_WARNINGS = 3   # Кількість попереджень перед БАНОМ (викиданням)

# --- ЗБЕРІГАННЯ ДАНИХ (У пам'яті) ---
user_spam_cache = {}    # {user_id: timestamp}
user_warnings = {}      # {user_id: count}

# --- МЕХАНІЗМ БЛОКУВАННЯ ВХОДУ ---
# ID користувача, який зараз проходить Captcha. Якщо None, система відкрита.
current_captcha_user_id = None 

logging.basicConfig(level=logging.INFO)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# --- 1. CAPTCHA З БЛОКУВАННЯМ ВХОДУ ---

@dp.chat_member(ChatMemberUpdatedFilter(member_status_changed=MEMBER))
async def on_user_join(event: ChatMemberUpdated):
    """Обробляє вхід нового учасника, вмикає блокування та запускає Captcha."""
    global current_captcha_user_id
    
    # Ігноруємо ботів
    if event.new_chat_member.user.is_bot:
        return

    user_id = event.new_chat_member.user.id
    chat_id = event.chat.id
    name = event.new_chat_member.user.first_name

    # Права для "мовчазного" режиму (заборона писати)
    restrict_permissions = ChatPermissions(
        can_send_messages=False,
        can_send_media_messages=False,
        can_send_other_messages=False,
        can_add_web_page_previews=False
    )

    try:
        # Крок 1: Завжди обмежуємо користувача при вході
        await bot.restrict_chat_member(chat_id, user_id, permissions=restrict_permissions)

        # Крок 2: Перевіряємо, чи вже йде Captcha
        if current_captcha_user_id is not None:
            # Система заблокована. Новий користувач просто чекає в муті.
            await bot.send_message(
                chat_id, 
                f"🤫 {name}, вхід тимчасово обмежений. Будь ласка, зачекайте, поки завершиться перевірка попереднього учасника.", 
                disable_notification=True # Щоб не спамити
            )
            return

        # Крок 3: Якщо система вільна, ми запускаємо Captcha і встановлюємо блокування
        current_captcha_user_id = user_id
        
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Я не робот (Підтвердити)", callback_data=f"captcha_{user_id}")]
        ])

        await bot.send_message(
            chat_id,
            f"🚨 **БЛОКУВАННЯ ВХОДУ АКТИВОВАНО** 🚨\n\nВітаємо, {name}! Щоб писати в чат і розблокувати вхід для інших, натисніть кнопку.",
            reply_markup=keyboard,
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception as e:
        logging.error(f"Помилка при обмеженні нового користувача: {e}")

@dp.callback_query(F.data.startswith("captcha_"))
async def solve_captcha(callback: types.CallbackQuery):
    """Обробляє натискання кнопки Captcha і знімає блокування."""
    global current_captcha_user_id
    
    user_id_from_button = int(callback.data.split("_")[1])
    
    # Перевірка: чи натиснув кнопку той, хто має це зробити
    if callback.from_user.id != user_id_from_button:
        await callback.answer("Ця кнопка не для вас!", show_alert=True)
        return

    # Перевірка: чи цей користувач дійсно був у стані очікування
    if user_id_from_button != current_captcha_user_id:
        await callback.answer("Ваша перевірка вже застаріла або не активна.", show_alert=True)
        return


    chat_id = callback.message.chat.id
    
    # Права для розблокованого користувача
    unrestrict_permissions = ChatPermissions(
        can_send_messages=True,
        can_send_media_messages=True,
        can_send_other_messages=True,
        can_send_polls=True,
        can_add_web_page_previews=True,
        can_invite_users=True
    )

    try:
        # 1. Повертаємо права
        await bot.restrict_chat_member(chat_id, user_id_from_button, permissions=unrestrict_permissions)
        
        # 2. Знімаємо блокування входу
        current_captcha_user_id = None
        
        # 3. Видаляємо повідомлення з капчею
        await callback.message.delete()
        
        # 4. Повідомляємо про успіх
        temp_msg = await callback.message.answer(f"✅ **ДОСТУП ВІДКРИТО!** {callback.from_user.first_name}, ви пройшли перевірку. Блокування знято.")
        await asyncio.sleep(5)
        await temp_msg.delete()
        
    except Exception as e:
        logging.error(f"Помилка при розблокуванні: {e}")
        await callback.answer("Виникла помилка під час розблокування.")

# --- 2. ФІЛЬТР МАТЮКІВ + БАН + АНТИ-СПАМ ---

@dp.message(F.text)
async def filter_messages(message: types.Message):
    """Перевіряє повідомлення на спам та заборонені слова."""
    
    # Ігноруємо адмінів групи
    user_member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if user_member.status in ['administrator', 'creator']:
        return

    user_id = message.from_user.id
    chat_id = message.chat.id
    text = message.text.lower()
    current_time = time.time()
    user_name = message.from_user.first_name

    # --- АНТИ-СПАМ ЛОГІКА ---
    last_time = user_spam_cache.get(user_id, 0)
    if current_time - last_time < SPAM_INTERVAL:
        try:
            await message.delete()
            return
        except Exception:
            pass
    user_spam_cache[user_id] = current_time

    # --- ФІЛЬТР МАТЮКІВ ---
    found_bad_word = False
    
    for root in BAD_WORD_ROOTS:
        if root in text:
            found_bad_word = True
            break
    
    if found_bad_word:
        try:
            # 1. Видаляємо повідомлення
            await message.delete()
            
            # 2. Додаємо попередження
            current_warnings = user_warnings.get(user_id, 0) + 1
            user_warnings[user_id] = current_warnings

            if current_warnings >= MAX_WARNINGS:
                # --- ВИКИДАННЯ З ГРУПИ (БАН) ---
                await bot.ban_chat_member(chat_id, user_id)
                
                await message.answer(
                    f"⛔ Користувач {user_name} був **ВИКИНУТИЙ З ГРУПИ**.\n"
                    f"Причина: {MAX_WARNINGS} попереджень за порушення правил.",
                    parse_mode=ParseMode.MARKDOWN
                )
                
                user_warnings[user_id] = 0
            else:
                # --- ПОПЕРЕДЖЕННЯ ---
                warn_msg = await message.answer(
                    f"⚠️ {user_name}, такі слова заборонені!\n"
                    f"Попередження: {current_warnings}/{MAX_WARNINGS}. Наступне порушення — бан!"
                )
                await asyncio.sleep(7)
                await warn_msg.delete()

        except Exception as e:
            logging.error(f"Помилка. Перевірте, чи має бот права адміна: {e}")

# --- ЗАПУСК ---
async def main():
    print("Anti-Raid/Anti-Spam Bot запущено з функцією 'Блокування Входу'...")
    await bot.delete_webhook(drop_pending_updates=True) 
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())