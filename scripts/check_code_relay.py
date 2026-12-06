"""Check the Indeed code relay (scripts/indeed_code_relay/) end to end.

Reads INDEED_CODE_RELAY_URL and INDEED_CODE_RELAY_SECRET from .env and asks the
relay for a code received in the last N minutes (default 15, the relay's own
limit). Prints only whether a code was found, when it arrived and how long the
relay took: never the URL, the secret or the code. Also checks that a wrong
secret gets nothing.

    .venv/bin/python scripts/check_code_relay.py [minutes]
"""
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from dotenv import dotenv_values

env = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
URL = env.get("INDEED_CODE_RELAY_URL")
SECRET = env.get("INDEED_CODE_RELAY_SECRET")


def ask(secret: str, since_ms: int) -> tuple[dict, float]:
    started = time.time()
    resp = requests.post(URL, json={"secret": secret, "since": since_ms}, timeout=30)
    resp.raise_for_status()
    return resp.json(), time.time() - started


def main():
    if not URL or not SECRET:
        sys.exit("Set INDEED_CODE_RELAY_URL and INDEED_CODE_RELAY_SECRET in .env first.")
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 15
    answer, seconds = ask(SECRET, int((time.time() - minutes * 60) * 1000))
    if not answer.get("ok"):
        print(f"Relay refused the request ({seconds:.1f}s): wrong secret or not deployed as a web app.")
    elif answer.get("code"):
        received = datetime.fromtimestamp(answer["received"] / 1000)
        valid = isinstance(answer["code"], str) and len(answer["code"]) == 6 and answer["code"].isdigit()
        print(f"Code found ({'6 digits' if valid else 'UNEXPECTED SHAPE'}), received "
              f"{received:%H:%M:%S} ({time.time() - received.timestamp():.0f}s ago); relay took {seconds:.1f}s.")
    else:
        print(f"No Indeed code in the last {minutes:g} min; relay took {seconds:.1f}s.")
    wrong, _ = ask("x" * 64, 0)
    print("Wrong secret refused: " + ("yes" if not wrong.get("ok") and not wrong.get("code") else "NO, CHECK THE SCRIPT"))


if __name__ == "__main__":
    main()
