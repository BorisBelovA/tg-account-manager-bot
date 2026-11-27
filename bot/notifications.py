"""Telegram notifications that are not tied to a single handler."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError

from .currency import format_money
from .db import SessionLocal
from .models import Account
from .services.alerts import LowBalanceAlert, evaluate_low_balance
from .utils import h

logger = logging.getLogger(__name__)


def low_balance_text(alert: LowBalanceAlert) -> str:
    return (
        "⚠️ <b>Low balance alert</b>\n\n"
        f"Account: <b>{h(alert.account_name)}</b>\n"
        f"Remaining balance: <b>{format_money(alert.balance, alert.currency)}</b>\n"
        f"Threshold: <b>{format_money(alert.threshold, alert.currency)}</b>\n\n"
        "Use /balance for details or /threshold to change the limit."
    )


async def send_low_balance_alert(bot: Bot, alert: LowBalanceAlert) -> None:
    """Send the alert to every member, skipping members who blocked the bot."""
    text = low_balance_text(alert)
    for telegram_id in alert.telegram_ids:
        try:
            await bot.send_message(
                telegram_id, text, parse_mode=ParseMode.HTML
            )
        except TelegramAPIError as exc:
            logger.warning(
                "Could not send low-balance alert to %s: %s", telegram_id, exc
            )


async def check_and_send_low_balance(bot: Bot, account_id: int) -> None:
    """Evaluate one account and notify its members if a threshold was crossed.

    Called after every balance change (transaction, setbalance, threshold edit)
    so the alert is edge-triggered rather than repeated on every expense.
    """
    with SessionLocal() as session:
        account = session.get(Account, account_id)
        if account is None:
            return
        alert = evaluate_low_balance(session, account)

    if alert is not None:
        await send_low_balance_alert(bot, alert)
