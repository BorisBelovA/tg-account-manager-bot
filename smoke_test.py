"""Offline smoke test — no Telegram token or network needed.

Run from the project root:

    .venv\\Scripts\\python.exe smoke_test.py
"""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bot.currency import format_money, parse_amount, parse_threshold
from bot.models import AccountMember, Base, Transaction, User
from bot.services.accounts import (
    create_account,
    get_active_account,
    is_owner,
)
from bot.services.alerts import (
    evaluate_low_balance,
    get_balance_alert,
    set_threshold,
)
from bot.services.balance import current_balance, member_totals, total_expense, total_income
from bot.services.invites import accept_invite, create_invite


def check(condition: object, label: str) -> None:
    if not condition:
        raise AssertionError(f"FAILED: {label}")
    print(f"ok - {label}")


def test_currency() -> None:
    check(parse_amount("12.50", "EUR") == 1250, "parse 12.50 EUR")
    check(parse_amount("12,50", "EUR") == 1250, "parse comma decimal")
    check(parse_amount("1 234,56", "EUR") == 123456, "parse spaced thousands")
    check(parse_amount("12.505", "EUR") == 1251, "round half up")
    check(parse_amount("1250", "USD") == 125000, "parse whole USD")
    check(format_money(1250, "EUR") == "€12.50", "format EUR")
    check(format_money(-1250, "USD") == "-$12.50", "format negative USD")

    for bad in ("0", "-5", "abc", "", "1.2.3"):
        try:
            parse_amount(bad, "EUR")
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad!r}")
    print("ok - invalid amounts rejected")

    check(parse_threshold("0", "EUR") == 0, "threshold may be zero")
    check(parse_threshold("500", "EUR") == 50000, "parse threshold")
    for bad in ("-1", "abc"):
        try:
            parse_threshold(bad, "EUR")
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for threshold {bad!r}")
    print("ok - invalid thresholds rejected")


def test_database() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    with Session() as session:
        alice = User(telegram_id=1, username="alice", first_name="Alice")
        bob = User(telegram_id=2, username="bob", first_name="Bob")
        session.add_all([alice, bob])
        session.commit()

        account = create_account(session, alice, "Family", "EUR", 100000)  # 1000.00
        check(is_owner(session, account.id, alice.id), "alice is owner")
        check(get_active_account(session, alice).id == account.id, "active account set")

        invite = create_invite(session, account, alice)
        ok, joined, error = accept_invite(session, bob, invite.token)
        check(ok and joined is not None and error is None, "bob joined via invite")
        check(get_active_account(session, bob).id == account.id, "bob active account set")

        ok_again, _acc, _err = accept_invite(session, bob, invite.token)
        check(not ok_again, "invite is single-use")

        session.add_all(
            [
                Transaction(
                    account_id=account.id,
                    user_id=alice.id,
                    type="income",
                    amount=200000,
                    category="Salary",
                ),
                Transaction(
                    account_id=account.id,
                    user_id=alice.id,
                    type="expense",
                    amount=5000,
                    category="Groceries",
                ),
                Transaction(
                    account_id=account.id,
                    user_id=bob.id,
                    type="expense",
                    amount=2500,
                    category="Coffee",
                ),
            ]
        )
        session.commit()

        check(total_income(session, account.id) == 200000, "total income")
        check(total_expense(session, account.id) == 7500, "total expense")
        check(
            current_balance(session, account) == 100000 + 200000 - 7500,
            "balance math",
        )

        totals = {m.user_id: m for m in member_totals(session, account.id)}
        check(totals[alice.id].expense == 5000, "alice spend")
        check(totals[bob.id].expense == 2500, "bob spend")
        check(totals[bob.id].income == 0, "bob income empty")


def test_handlers_importable() -> None:
    """Importing every handler catches syntax/import/API mistakes early."""
    import bot.handlers.account  # noqa: F401
    import bot.handlers.balance  # noqa: F401
    import bot.handlers.common  # noqa: F401
    import bot.handlers.invite  # noqa: F401
    import bot.handlers.start  # noqa: F401
    import bot.handlers.transactions  # noqa: F401
    import bot.main  # noqa: F401
    import bot.menu  # noqa: F401
    import bot.notifications  # noqa: F401
    import bot.services.alerts  # noqa: F401

    from bot.handlers.transactions import normalize_category, recent_categories

    check(normalize_category("  groceries ") == "Groceries", "normalize category")

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        user = User(telegram_id=9, first_name="X")
        session.add(user)
        session.commit()
        account = create_account(session, user, "Cat", "EUR", 0)
        session.add_all(
            [
                Transaction(
                    account_id=account.id, user_id=user.id, type="expense", amount=100, category="Food"
                ),
                Transaction(
                    account_id=account.id, user_id=user.id, type="expense", amount=100, category="Travel"
                ),
                Transaction(
                    account_id=account.id, user_id=user.id, type="expense", amount=100, category="food"
                ),
            ]
        )
        session.commit()
        cats = recent_categories(session, account.id, 8)
        check("Food" in cats and "Travel" in cats, "recent categories")


def test_balance_alerts() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    with Session() as session:
        alice = User(telegram_id=1, username="alice", first_name="Alice")
        bob = User(telegram_id=2, username="bob", first_name="Bob")
        session.add_all([alice, bob])
        session.commit()

        account = create_account(session, alice, "Family", "EUR", 100000)
        session.add(
            AccountMember(account_id=account.id, user_id=bob.id, role="member")
        )
        session.commit()

        # A new account with a threshold below the starting balance is armed.
        row = set_threshold(session, account.id, 50000)
        check(row is not None and row.threshold == 50000, "alert threshold stored")
        check(row.alert_sent is False, "alert armed above threshold")
        check(evaluate_low_balance(session, account) is None, "no alert above threshold")

        # Spending below the threshold produces one payload for all members.
        session.add(
            Transaction(
                account_id=account.id,
                user_id=alice.id,
                type="expense",
                amount=60000,
                category="Rent",
            )
        )
        session.commit()
        crossed = evaluate_low_balance(session, account)
        check(crossed is not None and crossed.balance == 40000, "alert on downward crossing")
        check(
            set(crossed.telegram_ids) == {alice.telegram_id, bob.telegram_id},
            "alert targets every member",
        )
        check(evaluate_low_balance(session, account) is None, "no duplicate alert")

        # Climbing back above the threshold re-arms the alert.
        session.add(
            Transaction(
                account_id=account.id,
                user_id=alice.id,
                type="income",
                amount=20000,
                category="Refund",
            )
        )
        session.commit()
        check(evaluate_low_balance(session, account) is None, "recovery sends no alert")
        rearmed = get_balance_alert(session, account.id)
        check(rearmed is not None and rearmed.alert_sent is False, "alert re-armed")

        # Another crossing alerts again.
        session.add(
            Transaction(
                account_id=account.id,
                user_id=alice.id,
                type="expense",
                amount=20000,
                category="Food",
            )
        )
        session.commit()
        check(evaluate_low_balance(session, account) is not None, "second crossing alerts")

        # Disabling removes the configuration entirely.
        set_threshold(session, account.id, None)
        check(get_balance_alert(session, account.id) is None, "alerts can be disabled")


def test_menu_catalog() -> None:
    """The persistent menu button must list every account operation."""
    import re

    from bot.menu import BOT_COMMANDS

    names = [command.command for command in BOT_COMMANDS]
    check(len(names) == len(set(names)), "menu: command names are unique")
    check(
        {"menu", "accounts", "create", "invite", "setbalance", "threshold"} <= set(names),
        "menu: account operations listed",
    )
    check(
        {"spend", "income", "balance", "history"} <= set(names),
        "menu: money operations listed",
    )
    check(
        all(re.fullmatch(r"[a-z0-9_]{1,32}", name) for name in names),
        "menu: command names are valid for Telegram",
    )
    check(
        all(command.description for command in BOT_COMMANDS),
        "menu: every command has a description",
    )


def main() -> None:
    test_currency()
    test_database()
    test_handlers_importable()
    test_balance_alerts()
    test_menu_catalog()
    print("\nAll smoke tests passed")


if __name__ == "__main__":
    main()
