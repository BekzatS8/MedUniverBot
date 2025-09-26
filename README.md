# OnboardingBot

Телеграм-бот для адаптации сотрудников.  
С функциями: выбор языка, информация о компании, документы, файлы, уведомления в отдел кадров.

---

## 📦 Требования

- Python 3.9+ (рекомендуется 3.10–3.12)  
- Установленные зависимости из `requirements.txt`  
- Аккаунт Telegram + созданный Bot через [BotFather](https://t.me/BotFather)  

---

## ⚙️ Установка и запуск

# 1) Клонируем и переходим в папку проекта
git clone https://github.com/username/OnboardingBot.git
cd OnboardingBot

# 2) Создаём виртуальное окружение и активируем его
python -m venv venv
# если у вас PowerShell может потребоваться политика выполнения: Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\venv\Scripts\Activate

# 3) Устанавливаем зависимости
pip install -r requirements.txt

# 4) Создаём .env файл (замените значение BOT_TOKEN на ваш токен)
@"
BOT_TOKEN=1234567890:ABCdef_your_token_here
ADMIN_ID=123456789
"@ > .env

# 5) Запускаем бота (остановка Ctrl+C)
python bot.py
