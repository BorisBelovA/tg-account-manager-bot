"""/create, /accounts, /threshold, /setbalance and their callback flows."""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ..currency import format_money, parse_amount, parse_threshold
from ..db import SessionLocal
from ..handlers.filters import is_switch_callback, not_command
from ..keyboards import (
    accounts_keyboard,
    confirm_account_keyboard,
    create_threshold_keyboard,
    currency_keyboard,
    main_menu,
    threshold_actions_keyboard,
)
from ..models import Account
from ..notifications import check_and_send_low_balance
from ..services.accounts import (
    create_account,
    ensure_user,
    get_active_account,
    is_member,
    is_owner,
    list_user_accounts,
    set_active_account,
)
from ..services.alerts import get_balance_alert, set_threshold
from ..services.balance import current_balance
from ..states import CreateAccount, SetBalance, SetThreshold
from ..utils import h

router = Router(name="account")


def _try_parse(text: str, currency: str) -> int | None:
    try:
        return parse_amount(text, currency)
    except ValueError:
        return None


def _try_parse_threshold(text: str, currency: str) -> int | None:
    try:
        return parse_threshold(text, currency)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# /create
# ---------------------------------------------------------------------------
@router.message(Command("create"))
async def cmd_create(message: Message, command: CommandObject, state: FSMContext) -> None:
    name = (command.args or "").strip()
    if len(name) > 120:
        await message.answer("That name is too long (max 120 characters).")
        return

    await state.clear()
    if not name:
        await state.set_state(CreateAccount.waiting_name)
        await message.answer("What should the account be called? Send a name.")
        return

    await state.update_data(account_name=name)
    await state.set_state(CreateAccount.waiting_currency)
    await message.answer(
        f"Creating <b>{h(name)}</b>.\n\nChoose the account currency:",
        reply_markup=currency_keyboard(),
    )


@router.message(CreateAccount.waiting_name, F.text, not_command)
async def on_account_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not name:
        await message.answer("Please send a non-empty name.")
        return
    if len(name) > 120:
        await message.answer("That name is too long (max 120 characters).")
        return
    await state.update_data(account_name=name)
    await state.set_state(CreateAccount.waiting_currency)
    await message.answer(
        f"Creating <b>{h(name)}</b>.\n\nChoose the account currency:",
        reply_markup=currency_keyboard(),
    )


async def _choose_currency(callback: CallbackQuery, state: FSMContext, code: str) -> None:
    await state.update_data(currency=code)
    await state.set_state(CreateAccount.waiting_initial_balance)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"Currency: <b>{code}</b>.\n\n"
            "What is the current balance of that bank account? "
            "Send an amount, e.g. <code>1250.00</code>."
        )


@router.callback_query(CreateAccount.waiting_currency, F.data == "ccy:EUR")
async def on_currency_eur(callback: CallbackQuery, state: FSMContext) -> None:
    await _choose_currency(callback, state, "EUR")


@router.callback_query(CreateAccount.waiting_currency, F.data == "ccy:USD")
async def on_currency_usd(callback: CallbackQuery, state: FSMContext) -> None:
    await _choose_currency(callback, state, "USD")


@router.message(CreateAccount.waiting_initial_balance, F.text, not_command)
async def on_initial_balance(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    currency = data.get("currency") or "EUR"
    amount = _try_parse(message.text or "", currency)
    if amount is None:
        await message.answer("⚠️ Send a valid amount, e.g. <code>1250.00</code>.")
        return

    await state.update_data(initial_balance=amount)
    await state.set_state(CreateAccount.waiting_threshold)
    await message.answer(
        f"Starting balance: <b>{format_money(amount, currency)}</b>.\n\n"
        "Set a low-balance threshold: at what remaining balance should I alert "
        f"all members? Send an amount in <b>{currency}</b>, e.g. <code>500</code>. "
        "Press Skip to keep low-balance alerts off.",
        reply_markup=create_threshold_keyboard(),
    )


async def _show_create_confirm(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    name = data.get("account_name") or "Account"
    currency = data.get("currency") or "EUR"
    initial_balance = data.get("initial_balance")
    threshold = data.get("threshold")
    if initial_balance is None:
        await state.clear()
        await message.answer("Something went wrong — please start again.")
        return

    lines = [
        "Please confirm:",
        "",
        f"<b>{h(name)}</b>",
        f"Currency: <b>{currency}</b>",
        f"Starting balance: <b>{format_money(int(initial_balance), currency)}</b>",
    ]
    if threshold is None:
        lines.append("Low-balance alerts: <b>off</b>")
    else:
        lines.append(
            f"Alert threshold: <b>{format_money(int(threshold), currency)}</b>"
        )
        if int(initial_balance) < int(threshold):
            lines.append("⚠️ The starting balance is already below the threshold.")

    await state.set_state(CreateAccount.waiting_confirm)
    await message.answer("\n".join(lines), reply_markup=confirm_account_keyboard())


@router.message(CreateAccount.waiting_threshold, F.text, not_command)
async def on_create_threshold(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    currency = data.get("currency") or "EUR"
    raw = (message.text or "").strip()
    if raw.lower() in {"skip", "off", "none", "disable"}:
        await state.update_data(threshold=None)
        await _show_create_confirm(message, state)
        return

    amount = _try_parse_threshold(raw, currency)
    if amount is None:
        await message.answer(
            "⚠️ Send a valid threshold, e.g. <code>500</code>, or press Skip."
        )
        return

    await state.update_data(threshold=amount)
    await _show_create_confirm(message, state)


@router.message(CreateAccount.waiting_threshold, Command("skip"))
async def on_create_threshold_skip_command(
    message: Message, state: FSMContext
) -> None:
    await state.update_data(threshold=None)
    await _show_create_confirm(message, state)


@router.callback_query(CreateAccount.waiting_threshold, F.data == "thr:skip")
async def on_create_threshold_skip(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(threshold=None)
    await callback.answer()
    if callback.message:
        await _show_create_confirm(callback.message, state)


@router.callback_query(CreateAccount.waiting_confirm, F.data == "acct:create")
async def on_create_confirm(
    callback: CallbackQuery, state: FSMContext, bot: Bot
) -> None:
    data = await state.get_data()
    name = (data.get("account_name") or "").strip()
    currency = data.get("currency")
    initial_balance = data.get("initial_balance")
    threshold = data.get("threshold")
    if not name or not currency or initial_balance is None:
        await callback.answer("Something went wrong — please start again.", show_alert=True)
        await state.clear()
        return

    starting = int(initial_balance)
    threshold_value = int(threshold) if threshold is not None else None

    with SessionLocal() as session:
        user = ensure_user(session, callback.from_user)
        account = create_account(session, user, name, currency, starting)
        if threshold_value is not None:
            set_threshold(session, account.id, threshold_value)
        account_id = account.id
        account_name = account.name
        account_currency = account.currency
        starting = account.initial_balance

    await state.clear()
    await callback.answer("Account created ✅")
    if callback.message:
        if threshold_value is None:
            alert_line = "Low-balance alerts: <b>off</b>"
        else:
            alert_line = (
                "Alert threshold: "
                f"<b>{format_money(threshold_value, account_currency)}</b>"
            )
        warning = ""
        if threshold_value is not None and starting < threshold_value:
            warning = "\n⚠️ The starting balance is already below the threshold."
        await callback.message.answer(
            f"✅ Account <b>{h(account_name)}</b> created.\n"
            f"Starting balance: <b>{format_money(starting, account_currency)}</b>\n"
            f"{alert_line}"
            f"{warning}\n\n"
            "Invite another member with /invite.",
            reply_markup=main_menu(),
        )

    # Alerts may fire immediately if the starting balance is below the threshold.
    if threshold_value is not None:
        await check_and_send_low_balance(bot, account_id)


# ---------------------------------------------------------------------------
# /accounts
# ---------------------------------------------------------------------------
async def _send_accounts(message: Message, tg_user) -> None:
    with SessionLocal() as session:
        user = ensure_user(session, tg_user)
        items = list_user_accounts(session, user.id)
        active = get_active_account(session, user)
        active_id = active.id if active else None
        rows = [
            (acc.id, acc.name, acc.currency, acc.id == active_id)
            for acc, _role in items
        ]

    if not rows:
        await message.answer("You don't have any accounts yet. Create one with /create.")
        return
    await message.answer("Your accounts (tap one to switch):", reply_markup=accounts_keyboard(rows))


@router.message(Command("accounts"))
async def cmd_accounts(message: Message) -> None:
    await _send_accounts(message, message.from_user)


@router.callback_query(F.data == "menu:accounts")
async def cb_accounts(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await _send_accounts(callback.message, callback.from_user)


@router.callback_query(is_switch_callback)
async def on_switch_account(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        account_id = int((callback.data or "")[len("switch:") :])
    except ValueError:
        await callback.answer("Bad account id.", show_alert=True)
        return

    with SessionLocal() as session:
        user = ensure_user(session, callback.from_user)
        if not is_member(session, account_id, user.id):
            await callback.answer("You are not a member of that account.", show_alert=True)
            return
        account = session.get(Account, account_id)
        if account is None:
            await callback.answer("Account not found.", show_alert=True)
            return
        set_active_account(session, user, account.id)
        name = account.name
        currency = account.currency

    await state.clear()
    await callback.answer(f"Switched to {name}")
    if callback.message:
        await callback.message.answer(f"✅ Active account: <b>{h(name)}</b> ({currency})")


# ---------------------------------------------------------------------------
# /threshold — low-balance alerts
# ---------------------------------------------------------------------------
def _threshold_context(tg_user) -> tuple[int, str, str, int | None] | None:
    with SessionLocal() as session:
        user = ensure_user(session, tg_user)
        account = get_active_account(session, user)
        if account is None:
            return None
        alert = get_balance_alert(session, account.id)
        threshold = alert.threshold if alert is not None else None
        return account.id, account.name, account.currency, threshold


async def _prompt_threshold(
    message: Message, tg_user, state: FSMContext
) -> None:
    context = _threshold_context(tg_user)
    if context is None:
        await message.answer(
            "You don't have an account yet. Create one with /create."
        )
        return
    account_id, _name, currency, threshold = context

    await state.clear()
    await state.set_state(SetThreshold.waiting_amount)
    await state.update_data(
        threshold_account_id=account_id, threshold_currency=currency
    )

    if threshold is None:
        current = "Low-balance alerts are currently <b>off</b>."
    else:
        current = (
            "Current low-balance threshold: "
            f"<b>{format_money(threshold, currency)}</b>."
        )
    await message.answer(
        f"{current}\n\n"
        f"Send the new threshold in <b>{currency}</b>, e.g. <code>500</code>. "
        "When the balance drops below it, every member gets a notification. "
        "Use /threshold off to disable alerts.",
        reply_markup=threshold_actions_keyboard(threshold is not None),
    )


async def _disable_threshold(message: Message, account_id: int) -> None:
    with SessionLocal() as session:
        account = session.get(Account, account_id)
        if account is None:
            await message.answer("Account not found.")
            return
        set_threshold(session, account.id, None)
        name = account.name

    await message.answer(
        f"🔕 Low-balance alerts disabled for <b>{h(name)}</b>."
    )


async def _apply_threshold(
    message: Message, bot: Bot, account_id: int, amount: int
) -> None:
    with SessionLocal() as session:
        account = session.get(Account, account_id)
        if account is None:
            await message.answer("Account not found.")
            return
        set_threshold(session, account.id, amount)
        balance = current_balance(session, account)
        name = account.name
        currency = account.currency

    text = (
        f"✅ Low-balance alert for <b>{h(name)}</b> set to "
        f"<b>{format_money(amount, currency)}</b>.\n"
        f"Current balance: <b>{format_money(balance, currency)}</b>"
    )
    if balance < amount:
        text += "\n⚠️ The balance is already below this threshold."
    await message.answer(text)
    await check_and_send_low_balance(bot, account_id)


@router.message(Command("threshold"))
async def cmd_threshold(
    message: Message, command: CommandObject, state: FSMContext, bot: Bot
) -> None:
    raw = (command.args or "").strip()
    if not raw:
        await _prompt_threshold(message, message.from_user, state)
        return

    context = _threshold_context(message.from_user)
    if context is None:
        await message.answer(
            "You don't have an account yet. Create one with /create."
        )
        return
    account_id, _name, currency, _threshold = context
    await state.clear()

    if raw.lower() in {"off", "none", "disable"}:
        await _disable_threshold(message, account_id)
        return

    amount = _try_parse_threshold(raw, currency)
    if amount is None:
        await message.answer(
            "⚠️ Send a valid threshold, e.g. <code>500</code>, "
            "or use /threshold off to disable alerts."
        )
        return
    await _apply_threshold(message, bot, account_id, amount)


@router.callback_query(F.data == "menu:threshold")
async def cb_threshold(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await _prompt_threshold(callback.message, callback.from_user, state)


@router.message(SetThreshold.waiting_amount, F.text, not_command)
async def on_threshold_amount(
    message: Message, state: FSMContext, bot: Bot
) -> None:
    data = await state.get_data()
    account_id = data.get("threshold_account_id")
    currency = data.get("threshold_currency") or "EUR"
    if account_id is None:
        await state.clear()
        await message.answer("Something went wrong. Try /threshold again.")
        return

    raw = (message.text or "").strip()
    if raw.lower() in {"off", "none", "disable"}:
        await state.clear()
        await _disable_threshold(message, int(account_id))
        return

    amount = _try_parse_threshold(raw, currency)
    if amount is None:
        await message.answer(
            "⚠️ Send a valid threshold, e.g. <code>500</code>, "
            "or use /threshold off to disable alerts."
        )
        return

    await state.clear()
    await _apply_threshold(message, bot, int(account_id), amount)


@router.callback_query(SetThreshold.waiting_amount, F.data == "thr:disable")
async def on_threshold_disable(
    callback: CallbackQuery, state: FSMContext
) -> None:
    data = await state.get_data()
    account_id = data.get("threshold_account_id")
    await state.clear()
    if account_id is None:
        await callback.answer("Something went wrong", show_alert=True)
        if callback.message:
            await callback.message.answer(
                "Something went wrong. Try /threshold again."
            )
        return

    await callback.answer("Alerts disabled")
    if callback.message:
        await _disable_threshold(callback.message, int(account_id))


# ---------------------------------------------------------------------------
# /setbalance
# ---------------------------------------------------------------------------
async def _apply_new_balance(
    message: Message, account_id: int, currency: str, amount: int, bot: Bot
) -> None:
    with SessionLocal() as session:
        account = session.get(Account, account_id)
        if account is None:
            await message.answer("Account not found.")
            return
        account.initial_balance = amount
        session.commit()
        balance = current_balance(session, account)
        name = account.name
        actual_currency = account.currency

    await message.answer(
        f"✅ Starting balance for <b>{h(name)}</b> set to "
        f"<b>{format_money(amount, actual_currency)}</b>.\n"
        f"💰 Remaining: <b>{format_money(balance, actual_currency)}</b>"
    )
    await check_and_send_low_balance(bot, account_id)


@router.message(Command("setbalance"))
async def cmd_setbalance(
    message: Message, command: CommandObject, state: FSMContext, bot: Bot
) -> None:
    with SessionLocal() as session:
        user = ensure_user(session, message.from_user)
        account = get_active_account(session, user)
        if account is None:
            await message.answer("You don't have an account yet. Create one with /create.")
            return
        if not is_owner(session, account.id, user.id):
            await message.answer("Only the account owner can change the starting balance.")
            return
        account_id = account.id
        currency = account.currency

    raw = (command.args or "").strip()
    if not raw:
        await state.set_state(SetBalance.waiting_amount)
        await state.update_data(
            setbalance_account_id=account_id, setbalance_currency=currency
        )
        await message.answer(
            f"Send the new starting balance in <b>{currency}</b>, e.g. <code>1250.00</code>:"
        )
        return

    amount = _try_parse(raw, currency)
    if amount is None:
        await message.answer("⚠️ Send a valid amount, e.g. <code>1250.00</code>.")
        return
    await _apply_new_balance(message, account_id, currency, amount, bot)


@router.message(SetBalance.waiting_amount, F.text, not_command)
async def on_setbalance_amount(
    message: Message, state: FSMContext, bot: Bot
) -> None:
    data = await state.get_data()
    account_id = data.get("setbalance_account_id")
    currency = data.get("setbalance_currency") or "EUR"
    if account_id is None:
        await state.clear()
        await message.answer("Something went wrong. Try /setbalance again.")
        return

    amount = _try_parse(message.text or "", currency)
    if amount is None:
        await message.answer("⚠️ Send a valid amount, e.g. <code>1250.00</code>.")
        return

    await state.clear()
    await _apply_new_balance(message, int(account_id), currency, amount, bot)


# ---------------------------------------------------------------------------
# Cancel buttons
# ---------------------------------------------------------------------------
async def _cancel_flow(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Cancelled")
    if callback.message:
        await callback.message.answer("Cancelled. ✅")


@router.callback_query(F.data == "flow:cancel")
async def on_flow_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await _cancel_flow(callback, state)


@router.callback_query(F.data == "acct:cancel")
async def on_acct_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await _cancel_flow(callback, state)
