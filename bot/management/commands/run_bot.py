"""
bot/management/commands/run_bot.py

Start the Telegram bot with:
    python manage.py run_bot

Architecture notes:
- Django ORM is fully set up before the bot starts (BaseCommand handles it).
- All DB calls use sync_to_async() because aiogram handlers are coroutines.
- Voice messages: file downloaded → transcribed by Gemini → parsed → saved.
- Text messages: parsed directly by Gemini → saved.
"""

import asyncio
import logging
import os

from django.core.management.base import BaseCommand
from asgiref.sync import sync_to_async

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message
from aiogram.filters import CommandStart
from aiogram.filters import Command as AiogramCommand
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties

from bot.ai_engine import parse_financial_message, transcribe_voice

logger = logging.getLogger(__name__)


# ─── DB helpers (sync, wrapped for async use) ────────────────────────────────

def _get_or_create_user(telegram_id: int, username: str | None, first_name: str | None):
    """Fetch existing TelegramUser or create a new one + Wallet."""
    from users.models import TelegramUser
    from finance.models import Wallet

    user, created = TelegramUser.objects.get_or_create(
        telegram_id=telegram_id,
        defaults={"username": username, "first_name": first_name},
    )
    # Always ensure a wallet exists
    Wallet.objects.get_or_create(user=user)
    return user, created


def _save_transaction(telegram_id: int, amount: float, tx_type: str,
                      category: str, comment: str) -> str:
    """
    Save a transaction and update the wallet balance atomically.
    Returns a formatted reply string.
    """
    from decimal import Decimal
    from django.db import transaction as db_tx
    from users.models import TelegramUser
    from finance.models import Wallet, Transaction

    with db_tx.atomic():
        user = TelegramUser.objects.get(telegram_id=telegram_id)
        wallet = Wallet.objects.select_for_update().get(user=user)

        amount_dec = Decimal(str(amount))
        if tx_type == "kirim":
            wallet.balance += amount_dec
        else:
            wallet.balance -= amount_dec
        wallet.save()

        Transaction.objects.create(
            user=user,
            amount=amount_dec,
            type=tx_type,
            category=category,
            comment=comment,
        )

    sign = "+" if tx_type == "kirim" else "-"
    emoji = "💰" if tx_type == "kirim" else "💸"
    balance_emoji = "🟢" if wallet.balance >= 0 else "🔴"

    return (
        f"{emoji} <b>Qabul qilindi!</b>\n\n"
        f"📂 Kategoriya: <b>{category}</b>\n"
        f"📝 Izoh: {comment or '—'}\n"
        f"💵 Summa: <b>{sign}{amount:,.0f} so'm</b>\n\n"
        f"{balance_emoji} Joriy balans: <b>{wallet.balance:,.0f} so'm</b>"
    )


def _get_balance(telegram_id: int) -> str:
    """Return a formatted balance string for /balance command."""
    from finance.models import Wallet
    from users.models import TelegramUser

    try:
        user = TelegramUser.objects.get(telegram_id=telegram_id)
        wallet = Wallet.objects.get(user=user)
        emoji = "🟢" if wallet.balance >= 0 else "🔴"
        return f"{emoji} Joriy balansingiz: <b>{wallet.balance:,.0f} so'm</b>"
    except Exception:
        return "❌ Hisob topilmadi. /start ni bosing."


def _get_history(telegram_id: int, limit: int = 5) -> str:
    """Return last N transactions as a formatted string."""
    from finance.models import Transaction
    from users.models import TelegramUser

    try:
        user = TelegramUser.objects.get(telegram_id=telegram_id)
        txs = Transaction.objects.filter(user=user).order_by("-created_at")[:limit]
        if not txs:
            return "📭 Hali hech qanday tranzaksiya yo'q."

        lines = ["📋 <b>So'nggi tranzaksiyalar:</b>\n"]
        for tx in txs:
            sign = "+" if tx.type == "kirim" else "-"
            emoji = "💰" if tx.type == "kirim" else "💸"
            lines.append(
                f"{emoji} {sign}{tx.amount:,.0f} so'm — {tx.category}"
                f"{' (' + tx.comment + ')' if tx.comment else ''}"
            )
        return "\n".join(lines)
    except Exception as exc:
        logger.error("History error: %s", exc)
        return "❌ Xatolik yuz berdi."


# ─── Async-wrapped DB helpers ─────────────────────────────────────────────────

get_or_create_user = sync_to_async(_get_or_create_user)
save_transaction    = sync_to_async(_save_transaction)
get_balance         = sync_to_async(_get_balance)
get_history         = sync_to_async(_get_history)


# ─── Bot & Dispatcher ─────────────────────────────────────────────────────────

def build_bot_and_dispatcher() -> tuple[Bot, Dispatcher]:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    bot = Bot(
        token=token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    return bot, dp


# ─── Handlers ────────────────────────────────────────────────────────────────

async def cmd_start(message: Message):
    await get_or_create_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )
    name = message.from_user.first_name or "Do'stim"
    await message.answer(
        f"👋 Salom, <b>{name}</b>!\n\n"
        "Men sizning shaxsiy moliya yordamchingizman. 💼\n\n"
        "Menga xarajat yoki daromad haqida yozing yoki ovozli xabar yuboring.\n\n"
        "<b>Misol:</b>\n"
        "• <i>Tushlikka 45000 so'm ishlatdim</i>\n"
        "• <i>Oylik 3 million so'm oldim</i>\n\n"
        "📊 /balance — joriy balans\n"
        "📋 /history — so'nggi tranzaksiyalar"
    )


async def cmd_balance(message: Message):
    reply = await get_balance(message.from_user.id)
    await message.answer(reply)


async def cmd_history(message: Message):
    reply = await get_history(message.from_user.id)
    await message.answer(reply)


async def handle_text(message: Message):
    """Process a plain text message through the AI engine."""
    await get_or_create_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    thinking = await message.answer("🤔 Tahlil qilyapman...")

    # Run synchronous AI call in a thread pool so we don't block the event loop
    result = await asyncio.to_thread(parse_financial_message, message.text)

    await thinking.delete()

    if result.status == "SUCCESS":
        reply = await save_transaction(
            telegram_id=message.from_user.id,
            amount=result.amount,
            tx_type=result.type,
            category=result.category,
            comment=result.comment,
        )
        await message.answer(reply)
    elif result.status == "UNCLEAR":
        await message.answer(
            "🤷 Kechirasiz, xabarni to'liq tushunmadim.\n\n"
            "Iltimos, miqdor va xarajat turini aniqroq yozing.\n"
            "<i>Misol: Kechki ovqatga 60 000 so'm to'ladim</i>"
        )
    else:  # UNRELATED
        await message.answer(
            "ℹ️ Bu xabar moliyaviy tranzaksiyaga o'xshamaydi.\n"
            "Menga faqat daromad yoki xarajatlaringizni ayting. 😊"
        )


async def handle_voice(message: Message, bot: Bot):
    """Download voice note, transcribe via Gemini, then parse as text."""
    await get_or_create_user(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    thinking = await message.answer("🎤 Ovozli xabar tahlil qilyapman...")

    # Download the voice file from Telegram
    voice_file = await bot.get_file(message.voice.file_id)
    file_bytes = await bot.download_file(voice_file.file_path)
    audio_bytes = file_bytes.read()

    # Transcribe using Gemini (runs in thread pool)
    transcript = await asyncio.to_thread(transcribe_voice, audio_bytes, "audio/ogg")

    if not transcript:
        await thinking.delete()
        await message.answer("❌ Ovozni aniqlay olmadim. Iltimos, qayta urinib ko'ring.")
        return

    logger.info("Voice transcript for user %d: %s", message.from_user.id, transcript)

    # Parse the transcript exactly like a text message
    result = await asyncio.to_thread(parse_financial_message, transcript)

    await thinking.delete()

    if result.status == "SUCCESS":
        reply = await save_transaction(
            telegram_id=message.from_user.id,
            amount=result.amount,
            tx_type=result.type,
            category=result.category,
            comment=result.comment,
        )
        # Show transcript so user knows what was understood
        await message.answer(
            f"📝 <i>Eshitildi:</i> «{transcript}»\n\n{reply}"
        )
    elif result.status == "UNCLEAR":
        await message.answer(
            f"📝 <i>Eshitildi:</i> «{transcript}»\n\n"
            "🤷 Miqdorni yoki tranzaksiya turini aniq tushunmadim.\n"
            "Ovozda miqdorni aniqroq ayting."
        )
    else:
        await message.answer(
            f"📝 <i>Eshitildi:</i> «{transcript}»\n\n"
            "ℹ️ Bu moliyaviy tranzaksiyaga o'xshamaydi."
        )


# ─── Management Command ───────────────────────────────────────────────────────

class Command(BaseCommand):
    help = "Start the Telegram finance bot (aiogram polling)"

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS("🤖 Bot ishga tushmoqda..."))
        asyncio.run(self._run())

    async def _run(self):
        bot, dp = build_bot_and_dispatcher()

        # Register handlers
        dp.message.register(cmd_start,    CommandStart())
        dp.message.register(cmd_balance,  AiogramCommand(commands=["balance"]))
        dp.message.register(cmd_history,  AiogramCommand(commands=["history"]))
        dp.message.register(handle_voice, F.voice)
        dp.message.register(handle_text,  F.text)

        logger.info("Bot polling started.")
        try:
            await dp.start_polling(bot, allowed_updates=["message"])
        finally:
            await bot.session.close()
            logger.info("Bot stopped.")