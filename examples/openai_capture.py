"""Offline OpenAI convenience capture: real parser, local JSON, no provider call."""

import tempfile
from pathlib import Path

import httpx

from kuma import capture_to_atif
from kuma.openai import OpenAI


def main():
    """Capture one synthetic response and derive ATIF without uploading it."""

    def reply(request):
        """Replace only external model HTTP with a deterministic completion."""
        return httpx.Response(
            200,
            json={
                "id": "chat_fixture",
                "object": "chat.completion",
                "created": 1,
                "model": "fixture",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Hello"},
                    }
                ],
            },
        )

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        repo, saved = root / "repo", root / "saved"
        repo.mkdir()
        saved.mkdir()
        with OpenAI(
            api_key="synthetic-not-a-provider-key",
            base_url="https://fixture.invalid/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(reply)),
        ) as client:
            with client.capture(
                "Say hello", repo_path=repo, storage_path=saved, auto_upload=False
            ) as session:
                client.chat.completions.create(
                    model="fixture", messages=[{"role": "user", "content": "Hello"}]
                )
            atif = capture_to_atif(
                session.export(), agent_name="Offline demo", agent_version="1"
            )
            assert session.persistence_status == "saved" and len(atif["steps"]) == 1
            print("Local capture and ATIF: PASS; no upload or Judge")


if __name__ == "__main__":
    main()
