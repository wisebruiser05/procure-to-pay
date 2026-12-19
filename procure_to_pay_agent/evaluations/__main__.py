"""python -m procure_to_pay_agent.evaluations [--acting-as EMP-102] [--pause 8]

Acts as an Analyst (with the two keys from .env), runs every case with the real models, checks AC5 with
the Manager, prints the scorecard and saves it under procure_to_pay_agent/evaluations/results/."""

import argparse
import asyncio
import sys
from datetime import datetime

from dotenv import load_dotenv

from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.evaluations.scorecard import EvaluationStopped, evaluate, save, scorecard
from procure_to_pay_agent.settings import AgentSettings


def main() -> int:
    parser = argparse.ArgumentParser(description="The Procure-to-Pay agent's scorecard with the real models.")
    parser.add_argument("--acting-as", default="EMP-102", help="the Analyst the agent works for")
    parser.add_argument("--pause", type=float, default=8.0, help="seconds between cases (Groq free plan)")
    arguments = parser.parse_args()
    load_dotenv()
    settings = AgentSettings.from_environment()
    try:
        results = asyncio.run(evaluate(settings, Connections(), arguments.acting_as, arguments.pause))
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
