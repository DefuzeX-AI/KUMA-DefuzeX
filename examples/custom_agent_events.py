"""Record a real local Python tool and conversation without any optional integration."""

import kuma


def lookup(sku):
    """A deterministic local tool; a real Agent can use its own existing dispatcher."""
    return {"A": 17, "B": 0}[sku]


def main():
    """Prepare a standard, checked ATIF artifact locally without network or upload."""
    trace = kuma.AgentTrace(agent_name="inventory-demo", agent_version="1")
    trace.user("How many A units are left?")
    call = trace.tool_call("lookup", {"sku": "A"})
    count = lookup("A")
    trace.tool_result(call, result=count, ok=True)
    trace.assistant(f"{count} units left.")
    document = trace.to_atif()
    assert document["steps"][1]["observation"]["results"][0]["content"] == "17"
    print("Prepared standard ATIF locally; no upload performed.")


if __name__ == "__main__":
    main()
