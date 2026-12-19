"""reset_demo_passwords.py - give the six demo people a known password again.

Use it when the demo password is lost (for example the start-up log that printed it was cleared):

    docker compose exec procure-to-pay python -m procure_to_pay.seed_data.reset_demo_passwords

It uses PROCURE_TO_PAY_DEMO_USER_PASSWORD from .env, or makes a random one and prints it once.
Only the six demo accounts are touched; people the Admin added keep their own passwords.
"""

from sqlalchemy import select

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import User
from procure_to_pay.seed_data import company_data
from procure_to_pay.seed_data.load_seed_data import demo_password
from procure_to_pay.services.users_and_api_keys import hash_password


def reset_demo_passwords() -> list[str]:
    usernames = [person["username"] for person in company_data.USERS]
    password_hash = hash_password(demo_password())
    with database_session() as session:
        people = list(session.scalars(select(User).where(User.username.in_(usernames))))
        for person in people:
            person.password_hash = password_hash
        audit_log.record(session, None, "account", "reset demo passwords", channel="screen",
                         details={"accounts": len(people), "by": "command line"})
    return [person.username for person in people]


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print("Demo passwords reset for:", ", ".join(reset_demo_passwords()))
