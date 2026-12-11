import asyncio
import uvicorn
from config import PORT, BOT_TOKEN
from db import init_db_defaults, log_error
import web_app
from bot_app import bot, notify_admins
from scanner import daily_scheduler_loop, console_log


async def run_all():
    await init_db_defaults()
    web_app.BOT_NOTIFY_FN = notify_admins
    console_log("Database initialized & defaults verified.")

    # Start Pyrogram Bot if token is configured
    bot_started = False
    if BOT_TOKEN and "your_bot_token" not in BOT_TOKEN:
        try:
            await bot.start()
            bot_started = True
            console_log("Telegram Bot connected successfully.")
        except Exception as e:
            await log_error("BOT", f"Bot startup failed: {e}")
            console_log(f"Bot startup warning: {e}")

    # Start Daily Scheduler & Checkpoint Auto-Resumer
    asyncio.create_task(daily_scheduler_loop(notify_admins if bot_started else None))

    # Start FastAPI Web Admin Panel
    config = uvicorn.Config(web_app.app, host="0.0.0.0", port=PORT, log_level="info")
    server = uvicorn.Server(config)
    try:
        await server.serve()
    finally:
        if bot_started:
            await bot.stop()


if __name__ == "__main__":
    asyncio.run(run_all())
