"""reset_demo_passwords.py - give every person the demo password from .env again.

Use it after changing PROCURE_TO_PAY_DEMO_PASSWORD in .env (the data is loaded only once, so a new
password is not picked up by itself). Only hashes are stored; the password is never printed.

Run:  docker compose exec procure-to-pay python -m procure_to_pay.seed_data.reset_demo_passwords
"""

from procure_to_pay.database.connection import database_session
from procure_to_pay.services.sign_in import demo_password, set_demo_passwords


def main() -> None:
    with database_session() as session:
        changed = set_demo_passwords(session)
    print(f"Demo password set for {changed} people." if demo_password() else
          "PROCURE_TO_PAY_DEMO_PASSWORD is empty, so nobody can sign in. Set it in .env and run this again.")


if __name__ == "__main__":
    main()
