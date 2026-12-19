"""python -m procure_to_pay_agent - serves the agent page on http://localhost:8200."""

import os

import uvicorn

from procure_to_pay_agent.agent_app import create_agent_app

if __name__ == "__main__":
    uvicorn.run(create_agent_app(), host=os.environ.get("AGENT_HOST", "0.0.0.0"), port=8200)
