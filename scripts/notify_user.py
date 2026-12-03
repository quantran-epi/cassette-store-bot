"""Send a Telegram message to a chat id, used to tell a user an incident is fixed.

Usage:
    .venv/bin/python scripts/notify_user.py --chat-id 12345 --text "Đã sửa xong, bác thử lại giúp em!"
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telegram import Bot  # noqa: E402

from src.config import Settings  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat-id", type=int, required=True)
    parser.add_argument("--text", required=True)
    args = parser.parse_args()

    settings = Settings()
    bot = Bot(settings.telegram_bot_token.get_secret_value())
    await bot.send_message(chat_id=args.chat_id, text=args.text, parse_mode="HTML")
    print(f"sent to {args.chat_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
