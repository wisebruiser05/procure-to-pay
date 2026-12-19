"""people.py - the company's people, and turning "X-Acting-As: EMP-104" into who is acting.

People log in on the agent page (sign_in.py); after that, and for MCP clients, a call names its person
in X-Acting-As and is trusted because it carries one of the two keys from .env (see api_authentication.py).
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import Channel, User
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import NotAllowed


def everyone(session: Session) -> list[dict]:
    """Everyone who works here, with their role (for look-ups and MCP clients)."""
    return [{"employee_code": user.employee_code, "full_name": user.full_name, "role": user.role,
             "job_title": user.job_title}
            for user in session.scalars(select(User).order_by(User.role, User.employee_code))]


def actor_for(session: Session, employee_code: str | None, channel: str = Channel.PAGE,
              agent_name: str | None = None, run_id: str | None = None) -> Actor:
    code = (employee_code or "").strip().upper()
    user = session.scalar(select(User).where(User.employee_code == code)) if code else None
    if user is None:
        raise NotAllowed("Say who you are acting as (X-Acting-As: an employee code such as EMP-102)."
                         if not code else f"There is no person with the employee code {code}.")
    return Actor.from_user(user, channel, agent_name, run_id)
