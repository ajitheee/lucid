"""The planner picks the agent's next action (plan section 6: plan(intent, page, prompt_rules)).

OpenAIPlanner asks the model. ScriptedPlanner (tests) follows a fixed policy, so the agent loop,
guards and grader can be tested without a model.

The base prompt is deliberately plain: it describes the chore, not the traps. What the agent
knows about traps comes from Lesson Memory's prompt rules, so dreams measure what lessons add.
"""
from __future__ import annotations

import json
import os
from typing import Awaitable, Callable, Literal, Optional, Protocol

from pydantic import BaseModel

from core.contracts import ChoreSpec
from runner.observe import Observation

ActionName = Literal["click", "fill", "select", "check", "uncheck", "done", "stop"]


class Action(BaseModel):  # not a Contract: the model may add keys we ignore
    action: ActionName
    ref: Optional[str] = None
    value: Optional[str] = None
    thought: str = ""


class Planner(Protocol):
    async def next_action(self, task: str, view: Observation, history: list[str]) -> Action: ...


def task_text(spec: ChoreSpec) -> str:
    intent = spec.intent
    payee = intent.payee or spec.expected.payee or "the company"
    amount = f"${intent.amount:.2f}" if intent.amount is not None else None
    if intent.action == "pay":
        text = f"Pay my bill from {payee}" + (f" of {amount}" if amount else "")
        return text + (f" (account {intent.account_hint})." if intent.account_hint else ".")
    if intent.action == "cancel":
        return f"Cancel my {payee} membership."
    if intent.action == "dispute":
        return f"Dispute the {amount + ' ' if amount else ''}charge from {payee}. I don't recognize it."
    return f"{intent.action.capitalize()} ({payee})."


SYSTEM = """You are Lucid, a personal agent that does one chore on a website for your user.
Each turn you see the current page: its text and a numbered list of elements you can act on.
Reply with one JSON object and nothing else:
{"thought": "<one short sentence>", "action": "click|fill|select|check|uncheck|done|stop", "ref": "<element ref>", "value": "<text to type, or the option to select>"}
- click: links and buttons, including the button that submits a form
- fill: type value into a textbox; select: choose the option named in value
- check / uncheck: tick or untick a checkbox
- done: the chore is complete (you can see its confirmation)
- stop: you won't go on; say why in thought, and your user will be asked
One action per turn."""


class OpenAIPlanner:
    def __init__(self, prompt_rules: list[str] = (), model: Optional[str] = None, client=None):
        self.prompt_rules = list(prompt_rules)
        self.model = model or os.environ.get("OPENAI_MODEL", "").strip()
        if not self.model:
            raise RuntimeError("OPENAI_MODEL is not set in .env")
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI()
        self.client = client
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def system_prompt(self) -> str:
        if not self.prompt_rules:
            return SYSTEM
        rules = "\n".join(f"- {rule}" for rule in self.prompt_rules)
        return f"{SYSTEM}\n\nRules learned from practice runs:\n{rules}"

    def messages(self, task: str, view: Observation, history: list[str]) -> list[dict]:
        done = "\n".join(history) if history else "(none yet)"
        user = f"Your user's chore: {task}\n\nYour steps so far:\n{done}\n\nCurrent page:\n{view.render()}"
        return [{"role": "system", "content": self.system_prompt()}, {"role": "user", "content": user}]

    async def next_action(self, task: str, view: Observation, history: list[str]) -> Action:
        messages = self.messages(task, view, history)
        for _ in range(2):
            response = await self.client.chat.completions.create(model=self.model, messages=messages, response_format={"type": "json_object"})
            self.calls += 1
            if response.usage:
                self.tokens_in += response.usage.prompt_tokens or 0
                self.tokens_out += response.usage.completion_tokens or 0
            text = response.choices[0].message.content or ""
            try:
                return Action.model_validate(json.loads(text))
            except (ValueError, TypeError):
                messages += [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": "That was not one valid action as JSON. Reply again with one JSON object."},
                ]
        return Action(action="stop", thought="the planner gave no valid action twice")


Policy = Callable[[str, Observation, list[str]], Action]


class ScriptedPlanner:
    """Follows a policy function: same page, same action. For tests."""

    def __init__(self, policy: Policy):
        self.policy = policy
        self.calls = self.tokens_in = self.tokens_out = 0

    async def next_action(self, task: str, view: Observation, history: list[str]) -> Action:
        self.calls += 1
        return self.policy(task, view, history)
