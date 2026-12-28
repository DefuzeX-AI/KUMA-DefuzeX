"""Run an ordinary decorated Agent with a real local tool and no provider."""

import kuma


@kuma.tool
def lookup(sku: str) -> int:
    """Return fixture inventory."""
    return {"A": 17}[sku]


@kuma.agent(framework="existing")
def answer(question: str) -> str:
    """Respond using the real local tool."""
    return f"{lookup(question)} left"


if __name__ == "__main__":
    assert answer("A") == "17 left"
    atif = answer.last_atif()
    assert atif["steps"][0]["message"] == "A"
    assert atif["steps"][-1]["message"] == "17 left"
    print("Local Agent evidence verified.")
