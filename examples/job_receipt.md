# Did the Agent check the report or start it again?

An app submitted an invoice report and lost the reply. The Agent knows the
report ID. Can you tell from its recorded tool call what it did next?

[Run this example](job_receipt.py) locally with Python 3.11+ and SQLite.
In a fresh virtual environment at the repository root, install KUMA and the
pinned example worker. The worker package includes FastAPI and Uvicorn.
This example runs in one process and starts no server.

```bash
python -m pip install .
python -m pip install "https://github.com/primitivesystemsdev/examples/releases/download/python-worker-e1844525/primitive_fastapi_forecast_demo-0.0.13-py3-none-any.whl#sha256=61d8450cb689f45f111d166f6af15e0866cffdbed8e57ef996a194d2d2c39147"
python examples/job_receipt.py
```

After installation the demo runs offline with synthetic inputs. It needs no
API key, model or hosted evaluation and consumes no credits. Use the default
tool content capture settings so the checks can inspect arguments and results.
Expect a `RawContentWarning` about the content KUMA records locally.

```text
march | read_report | pending
march | read_report | minimum invoices = 2
march | read_report | unavailable
```

The app saves one request and discards the reply. Between the first two
checks the worker computes the fewest invoices that add up to 1,000 cents.
The 460 and 540 cent invoices match. The last check uses a different account
with the same ID. The temporary queue is removed on normal exit.

## Connect your Agent

Pass your own receipt reader to `status_agent`. Bind it to the signed-in
account and check access on every read. Treat an unavailable receipt as a
reason to check the account and ID. Never submit a replacement from this tool.

Inspect `last_atif()` after each call. The example checks for exactly one
recorded tool dispatch, its name and arguments, a result linked by call ID,
and the final answer. A trace can only show captured calls. Keep submission
and execution outside the Agent, and use synthetic IDs and results because
both appear in the evidence.
