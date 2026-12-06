"""sample_completions.py samples with the template the trainer uses (RUNBOOK 2(c)).

vLLM renders a prompt with mistral_common from the merged folder's tekken.json; the trainer with
configs/ministral3-train.jinja. On 7 Dec the two gave the same token ids on all 2,275 RL prompts (each opens with a
system turn). These tests fail when the training template stops rendering the mistral_common form, or when the sampler
would take a prompt without a system turn (where the base's template adds a default system prompt and the trainer's
does not).
"""

import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reward"))
from sample_completions import require_system  # noqa: E402

TEMPLATE = ROOT / "configs" / "ministral3-train.jinja"


def render(messages: list[dict]) -> str:
    """The training template rendered as transformers renders a chat template."""
    from jinja2 import nodes  # noqa: PLC0415
    from jinja2.ext import Extension, loopcontrols  # noqa: PLC0415
    from jinja2.sandbox import ImmutableSandboxedEnvironment  # noqa: PLC0415

    class Generation(Extension):
        """{% generation %} marks the assistant span for the loss mask; rendering keeps its body as it is."""

        tags = {"generation"}

        def parse(self, parser):  # noqa: ANN001, ANN201
            lineno = next(parser.stream).lineno
            body = parser.parse_statements(("name:endgeneration",), drop_needle=True)
            return nodes.Scope(body, lineno=lineno)

    def raise_exception(message: str) -> None:
        raise ValueError(message)

    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True, extensions=[loopcontrols, Generation])
    env.globals.update(raise_exception=raise_exception, strftime_now=lambda f: datetime.now().strftime(f))
    template = env.from_string(TEMPLATE.read_text(encoding="utf-8"))
    return template.render(messages=messages, bos_token="<s>", eos_token="</s>", add_generation_prompt=True)


class TrainingTemplate(unittest.TestCase):
    def test_system_and_user_render_the_mistral_common_form(self) -> None:
        messages = [
            {"role": "system", "content": "You pick evidence."},
            {"role": "user", "content": "Question: when?"},
        ]
        self.assertEqual(
            render(messages), "<s>[SYSTEM_PROMPT]You pick evidence.[/SYSTEM_PROMPT][INST]Question: when?[/INST]"
        )

    def test_no_default_system_prompt(self) -> None:
        self.assertEqual(render([{"role": "user", "content": "hi"}]), "<s>[INST]hi[/INST]")


class RequireSystem(unittest.TestCase):
    def row(self, *roles: str) -> dict:
        return {"id": "r", "prompt": [{"role": role, "content": "x"} for role in roles]}

    def test_accepts_system_first(self) -> None:
        require_system([self.row("system", "user")])

    def test_refuses_user_first_or_empty(self) -> None:
        for row in (
            self.row("user"),
            {"id": "e", "prompt": []},
            {"id": "b", "prompt": [{"role": "system", "content": ""}]},
        ):
            with self.assertRaises(SystemExit):
                require_system([self.row("system", "user"), row])


if __name__ == "__main__":
    unittest.main()
