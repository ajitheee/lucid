"""Photon project messaging (API version 2026-07-01)."""
import asyncio
from urllib.parse import quote
from datetime import datetime
from uuid import uuid4

import requests

from core.settings import require_env
from live.approvals import ApprovalRequest, FileApprover


class Photon:
    def __init__(self):
        project = quote(require_env("PHOTON_PROJECT_ID"), safe="")
        self.url = f"https://api.photon.codes/v1/projects/{project}/messages"
        self.headers = {"Authorization": "Bearer " + require_env("PHOTON_API_KEY"), "Photon-Version": "2026-07-01"}
        self.space = require_env("PHOTON_SPACE_ID")
        self.sender = require_env("PHOTON_SENDER_ID")
        self.phone = require_env("LUCID_APPROVER_PHONE")

    def incoming(self):
        params = {"spaceId": self.space, "perspectiveUserId": self.sender, "direction": "received",
                  "includeDeleted": "false", "pageSize": 100}
        response = requests.get(self.url, headers=self.headers, params=params, timeout=8, allow_redirects=False)
        response.raise_for_status()
        for msg in response.json()["items"]:
            space, peer = msg["space"], msg["sentBy"]
            if (space["id"] == self.space and space["kind"] == "direct"
                    and space["platform"] in ("sms", "imessage") and peer["handle"] == self.phone
                    and peer["id"] != self.sender and set(space["participantIds"]) == {self.sender, peer["id"]}
                    and not msg.get("deletedAt")):
                yield msg

    def send(self, text, key):
        if next(self.incoming(), None) is None:
            raise ValueError("No inbound message from the configured approver in this direct conversation.")
        response = requests.post(self.url, headers={**self.headers, "Idempotency-Key": key},
                                 json={"spaceId": self.space, "senderId": self.sender,
                                       "content": {"type": "text", "format": "plain", "text": text}},
                                 timeout=8, allow_redirects=False)
        response.raise_for_status()
        message = response.json()
        if message.get("status") == "failed" or not message.get("id"):
            raise ValueError("Photon could not dispatch the message.")
        return message

    def decision(self, request_id, sent):
        for msg in self.incoming():
            if datetime.fromisoformat(msg["createdAt"]) < datetime.fromisoformat(sent["createdAt"]):
                continue
            content = msg["content"]
            if content.get("type") != "text":
                continue
            reply = content["text"].strip().upper()
            for word in ("YES", "NO"):
                if reply == f"{word} {request_id.upper()}" or (reply == word and msg.get("parentMessageId") == sent["id"]):
                    return word == "YES"
        return None


class PhotonApprover:
    async def ask(self, request: ApprovalRequest, timeout_s: int = 300) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout_s
        try:
            client = Photon()
            prompt = request.message().removesuffix(" Reply YES to approve.")
            prompt += f" Reply YES {request.id} or NO {request.id}."
            async with asyncio.timeout_at(deadline):
                sent = await asyncio.to_thread(client.send, prompt, f"approval-{request.id}")
                while True:
                    decision = await asyncio.to_thread(client.decision, request.id, sent)
                    if decision is not None:
                        return decision
                    await asyncio.sleep(2)
        except TimeoutError:
            return False
        except (RuntimeError, requests.RequestException, ValueError, KeyError):
            print("Photon unavailable. Open Approvals in the local dashboard.", flush=True)
            remaining = int(deadline - asyncio.get_running_loop().time())
            return remaining > 0 and await FileApprover().ask(request, remaining)


def morning_report(outcomes, trials=()):
    results = [o.result for o in outcomes if o.result is not None]
    passed = sum(r.passed for r in results)
    variants = len({o.variant.id for o in outcomes})
    rate = f"{passed}/{len(results)} graded runs passed ({passed / len(results):.0%})" if results else "no graded runs"
    kept = [t.lesson.id for t in trials if t.kept]
    rejected = [t.lesson.id for t in trials if not t.kept]
    return (f"Lucid morning report. {variants} variants, {len(outcomes)} attempts, {rate}. "
            f"Kept: {', '.join(kept) or 'none'}. Rejected: {', '.join(rejected) or 'none'}.")


async def send_report(outcomes, trials=()):
    message = morning_report(outcomes, trials)
    print(message)
    try:
        await asyncio.to_thread(Photon().send, message, f"report-{uuid4().hex}")
    except (RuntimeError, requests.RequestException, ValueError, KeyError):
        print("Photon report delivery unavailable.")
