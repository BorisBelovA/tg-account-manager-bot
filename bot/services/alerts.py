"""Service layer: low-balance alert configuration and edge detection."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Account, AccountMember, BalanceAlert, User
from .balance import current_balance


@dataclass
class LowBalanceAlert:
    """Everything needed to notify members about a crossed threshold."""

    account_id: int
    account_name: str
    currency: str
    balance: int
    threshold: int
    telegram_ids: list[int]


def get_balance_alert(session: Session, account_id: int) -> BalanceAlert | None:
    return session.get(BalanceAlert, account_id)


def set_threshold(
    session: Session,
    account_id: int,
    threshold: int | None,
) -> BalanceAlert | None:
    """Create/update the alert row.  ``None`` removes alerts for the account.

    An existing edge state (``alert_sent``) is preserved when the threshold is
    edited, so changing the number does not cause a duplicate notification.
    """
    row = session.get(BalanceAlert, account_id)
    if threshold is None:
        if row is not None:
            session.delete(row)
            session.commit()
        return None

    if row is None:
        row = BalanceAlert(
            account_id=account_id,
            threshold=int(threshold),
            alert_sent=False,
        )
        session.add(row)
    else:
        row.threshold = int(threshold)
    session.commit()
    return row


def member_telegram_ids(session: Session, account_id: int) -> list[int]:
    rows = session.execute(
        select(User.telegram_id)
        .join(AccountMember, AccountMember.user_id == User.id)
        .where(AccountMember.account_id == account_id)
        .order_by(User.id)
    ).scalars()
    return [int(telegram_id) for telegram_id in rows]


def evaluate_low_balance(session: Session, account: Account) -> LowBalanceAlert | None:
    """Return a notification payload when the balance crosses below the limit.

    The first call after a downward crossing returns the payload and marks the
    alert as sent.  While the balance stays below the threshold later calls are
    no-ops.  Once the balance reaches or exceeds the threshold the guard is
    reset, so a future drop can notify again.
    """
    row = session.get(BalanceAlert, account.id)
    if row is None:
        return None

    balance = current_balance(session, account)
    if balance >= row.threshold:
        if row.alert_sent:
            row.alert_sent = False
            session.commit()
        return None

    if row.alert_sent:
        return None

    row.alert_sent = True
    session.commit()
    return LowBalanceAlert(
        account_id=account.id,
        account_name=account.name,
        currency=account.currency,
        balance=balance,
        threshold=row.threshold,
        telegram_ids=member_telegram_ids(session, account.id),
    )
