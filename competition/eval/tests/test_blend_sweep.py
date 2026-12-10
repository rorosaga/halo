"""blend_sweep.py: plans are checked, readings keep the Modal runner's rows and sampling, a point builds in a child."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
import blend_sweep  # noqa: E402

PLAN = {
    "s": "/mnt/halo/checkpoints/s",
    "adapters": ["/mnt/halo/a1", "/mnt/halo/a2"],
    "models": [{"tag": "rec", "coefs": [0, 0]}, {"tag": "p1", "coefs": [0.2, 1.5]}],
    "inputs": {"dev200": "/x/d", "synth": "/x/s", "val": "/x/v"},
}


def test_check_plan():
    assert blend_sweep.check_plan(PLAN) is None
    bad = [
        {**PLAN, "models": [{"tag": "p1", "coefs": [0.2]}]},
        {**PLAN, "models": [{"tag": "p1", "coefs": [0.2, float("nan")]}]},
        {**PLAN, "models": [{"tag": "P 1", "coefs": [0, 0]}]},
        {**PLAN, "models": [{"tag": "p1", "coefs": [0, 0]}, {"tag": "p1", "coefs": [1, 0]}]},
        {**PLAN, "inputs": {"dev200": "/x/d"}},
    ]
    for plan in bad:
        assert blend_sweep.check_plan(plan)


def test_readings_match_the_modal_runner(tmp_path, monkeypatch):
    sent = []

    def fake_chat(messages, samp, json_mode=False):
        sent.append((messages, samp, json_mode))
        return {"content": "{}", "usage": {}, "finish": "stop", "seconds": 0.1}

    monkeypatch.setattr(blend_sweep, "chat", fake_chat)
    dev = tmp_path / "dev.jsonl"
    dev.write_text(json.dumps({"system": "SYS"}) + "\n" + json.dumps({"qid": "q1", "unit": "u", "user": "U"}) + "\n")
    rows = blend_sweep.read("dev200", str(dev), "m")
    assert rows == [
        {"qid": "q1", "unit": "u", "reading": "arm", "model": "m", "json_mode": True, "content": "{}", "usage": {}}
        | {"finish": "stop", "seconds": 0.1}
    ]
    assert sent[0] == (
        [{"role": "system", "content": "SYS"}, {"role": "user", "content": "U"}],
        {"temperature": 0, "max_tokens": 2048},
        True,
    )
    syn = tmp_path / "syn.jsonl"
    prompt = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "Q"},
        {"role": "assistant", "content": "G"},
    ]
    syn.write_text(json.dumps({"id": "r1", "prompt": prompt}) + "\n\n")
    rows = blend_sweep.read("synth", str(syn), "m")
    assert rows[0]["id"] == "r1" and rows[0]["seed"] == 0
    assert sent[1] == (prompt[:-1], {"temperature": 0.05, "top_p": 1.0, "max_tokens": 2048, "seed": 0}, False)


def test_build_in_a_child(tmp_path):
    torch = pytest.importorskip("torch")
    st = pytest.importorskip("safetensors.torch")
    load_file, save_file = st.load_file, st.save_file

    s, a, out = tmp_path / "s", tmp_path / "a", tmp_path / "out"
    s.mkdir()
    a.mkdir()
    q = "language_model.model.layers.0.self_attn.q_proj.weight"
    save_file({q: torch.ones(2, 2, dtype=torch.bfloat16)}, s / "model.safetensors")
    (s / "config.json").write_text("{}")
    lora = "base_model.model.model.language_model.layers.0.self_attn.q_proj"
    bf = torch.bfloat16
    save_file(
        {
            f"{lora}.lora_A.weight": torch.tensor([[1.0, 2.0]], dtype=bf),
            f"{lora}.lora_B.weight": torch.ones(2, 1, dtype=bf),
        },
        a / "adapter_model.safetensors",
    )
    (a / "adapter_config.json").write_text(json.dumps({"r": 1, "lora_alpha": 2, "base_model_name_or_path": "/x/s"}))
    env_train = str(EVAL.parent / "train")
    code = (
        f"import sys; sys.path.insert(0, {str(EVAL)!r}); import blend_sweep; blend_sweep.TRAIN = {env_train!r}; "
        f"sys.exit(blend_sweep.main(['build', {str(s)!r}, {str(out)!r}, {str(a)!r}, '0.5']))"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
    assert load_file(out / "model.safetensors")[q].tolist() == [[2.0, 3.0], [2.0, 3.0]]  # 1 + 0.5 * 2 * [[1, 2]]
    info = json.loads((out / "BUILD.json").read_text())
    assert info["tensors"] == 1 and set(info["sha256"]) == {"model.safetensors"}
