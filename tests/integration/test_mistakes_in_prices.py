"""A price that Hachi can't use is named, and turns no cost cap off (BB-672, BB-673)."""

from __future__ import annotations

import json

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths, load_effective_config
from hachi.core.llm import ModelRegistry, find_model_mistakes
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

CAP = "[limits]\nmax_session_cost_usd = 5\n"


def _override(model: str, more: str) -> str:
    return f'[[routing.model_overrides]]\nid = "{model}"\n{more}'


def _price(rate: str, more: str = "") -> str:
    return f"input_per_mtok = {rate}\noutput_per_mtok = {rate}\n{more}"


def _run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


@pytest.mark.parametrize(
    ("lines", "key"),
    [
        (_price("-1"), "input_per_mtok"),
        (_price("nan"), "input_per_mtok"),
        (_price("inf"), "input_per_mtok"),
        (_price("1e308"), "input_per_mtok"),
        (_price('"$0.5"'), "input_per_mtok"),
        (_price("1", "cache_read_mult = -10\n"), "cache_read_mult"),
        (_price("1", "long_prompt_tokens = 10\nlong_prompt_mult = -1\n"), "long_prompt_mult"),
        (_price("1", "context_window = 0\n"), "context_window"),
        (_price("1", 'context_window = "128k"\n'), "context_window"),
        (_price("1", "max_output = -5\n"), "max_output"),
    ],
)
def test_an_entry_with_an_unusable_value_has_no_effect(
    chosen: ModelServer, lines: str, key: str
) -> None:
    """BB-672: a price of -1 made each call lower the total, so no cap was ever reached."""
    configure(chosen, "openai-compatible", "gpt-4o", _override("gpt-4o", lines))
    settings = load_effective_config()

    [mistake, *_] = find_model_mistakes(settings)

    assert "routing.model_overrides" in mistake
    assert "'gpt-4o'" in mistake
    assert key in mistake
    price = ModelRegistry.build(settings, None).pricing_for_model("gpt-4o")
    assert price is not None
    assert (price.input_per_mtok, price.output_per_mtok) == (2.5, 10.0)


def test_a_mistake_in_the_registry_file_leaves_the_known_price(chosen: ModelServer) -> None:
    """BB-672: the user's entry replaced Hachi's own before anyone had read it."""
    configure(chosen, "openai-compatible", "gpt-4o")
    path = get_hachi_paths().config_dir / "model-registry.json"
    path.write_text(json.dumps([{"id": "gpt-4o", "input_per_mtok": -1, "output_per_mtok": -1}]))
    settings = load_effective_config()

    [mistake] = find_model_mistakes(settings)

    assert str(path) in mistake
    price = ModelRegistry.build(settings, None).pricing_for_model("gpt-4o")
    assert price is not None
    assert price.input_per_mtok == 2.5


def test_a_misspelled_key_is_named(chosen: ModelServer) -> None:
    misspelled = "input_per_mtoken = 100\noutput_per_mtok = 200\n"
    configure(chosen, "openai-compatible", "own-model", _override("own-model", misspelled))

    mistakes = "\n".join(find_model_mistakes(load_effective_config()))

    assert "input_per_mtoken" in mistakes
    assert "both" in mistakes


def test_the_models_that_hachi_knows_have_no_mistakes(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "gpt-4o", _override("gpt-4o", _price("0")))

    assert find_model_mistakes(load_effective_config()) == ()


def test_run_names_the_mistake_and_the_cap_that_cannot_work(chosen: ModelServer) -> None:
    """BB-673: only the log and the web UI said it."""
    # An address outside of this computer, because a local model costs nothing. The request
    # goes to the model server, which stands in as the proxy.
    configure(chosen, "openai-compatible", "own-model", _override("own-model", _price("-1")) + CAP)
    settings = get_hachi_paths().global_config_toml
    address = settings.read_text().replace(chosen.url, "http://model.example.test")
    settings.write_text(address)

    with pytest.MonkeyPatch.context() as patch:
        for name in ("http_proxy", "HTTP_PROXY"):
            patch.setenv(name, chosen.url)
        result = _run("run", "Say hi")

    assert (result.exit_code, len(chosen.requests) > 0) == (0, True)
    assert "'own-model'" in result.stderr
    assert "input_per_mtok" in result.stderr
    assert "your cost cap can't stop it" in result.stderr
    assert "input_per_mtok" not in result.stdout


@pytest.mark.parametrize("command", [("config-validate", "--json"), ("doctor", "--json")])
def test_the_checks_name_the_mistake(chosen: ModelServer, command: tuple[str, ...]) -> None:
    """BB-673: both said that everything was fine."""
    configure(chosen, "openai-compatible", "own-model", _override("own-model", _price("-1")))

    result = _run(*command)

    report = json.loads(result.stdout)
    if command[0] == "doctor":
        [mistake] = report["model_mistakes"]
    else:
        assert result.exit_code == 1
        [mistake] = [check["detail"] for check in report["checks"] if not check["ok"]]
    assert "'own-model'" in mistake
    assert "input_per_mtok" in mistake


def test_doctor_shows_the_mistake_in_its_summary(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "400")
    configure(chosen, "openai-compatible", "own-model", _override("own-model", _price("-1")))

    summary = _run("doctor").stdout.split("Hachi Doctor")[0]

    assert "input_per_mtok" in summary
