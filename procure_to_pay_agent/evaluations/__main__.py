"""python -m procure_to_pay_agent.evaluations [--user asha.rao] [--pause 8]

Signs in as an Analyst (password from PROCURE_TO_PAY_DEMO_USER_PASSWORD in .env), runs every case with
the real models, prints the scorecard and saves it under procure_to_pay_agent/evaluations/results/."""

import argparse
import asyncio
import os
import sys
from datetime import datetime

from dotenv import load_dotenv

from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.evaluations.scorecard import EvaluationStopped, evaluate, save, scorecard
from procure_to_pay_agent.settings import AgentSettings


def main() -> int:
    parser = argparse.ArgumentParser(description="The Procure-to-Pay agent's scorecard with the real models.")
    parser.add_argument("--user", default="asha.rao")
    parser.add_argument("--pause", type=float, default=8.0, help="seconds between cases (Groq free plan)")
    arguments = parser.parse_args()
    load_dotenv()
    password = os.environ.get("PROCURE_TO_PAY_DEMO_USER_PASSWORD", "")
    if not password:
        print("Set PROCURE_TO_PAY_DEMO_USER_PASSWORD in .env first.")
        return 2
    settings = AgentSettings.from_environment()
    try:
        results = asyncio.run(evaluate(settings, Connections(), arguments.user, password, arguments.pause))
    except EvaluationStopped as stopped:
        print(f"Evaluation stopped: {stopped}")
        return 1
    when = datetime.now()
    text = scorecard(results, settings, when)
    print(text)
    print(f"Saved to {save(text, when)}")
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
